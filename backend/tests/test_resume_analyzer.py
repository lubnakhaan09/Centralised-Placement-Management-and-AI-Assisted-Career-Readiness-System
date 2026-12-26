from datetime import datetime, timezone
import json
import os
import re
from uuid import UUID, uuid4

import pymupdf
import pytest
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db
from app.extraction import PDFProcessingError, extract_pdf
from app.main import app
from app import ai
from app.models import Base, Branch, JobRole, Resume, ResumeExtraction, StudentProfile, User
from tests.auth_fakes import clear_test_tokens, register_test_token


def make_pdf(text: str) -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    y = 60
    for line in text.splitlines():
        page.insert_text((60, y), line)
        y += 18
    payload = document.tobytes()
    document.close()
    return payload


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("RESUME_STORAGE_DIR", str(tmp_path / "resumes"))
    monkeypatch.setenv("STUDENT_TOKEN_VALIDATOR", "tests.auth_fakes:validate_test_token")
    monkeypatch.delenv("AI_BASE_URL", raising=False)
    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.delenv("AI_MODEL", raising=False)
    test_database_url = os.getenv("RESUME_ANALYZER_TEST_DATABASE_URL")
    is_postgres = bool(test_database_url)
    if is_postgres:
        parsed_url = make_url(test_database_url)
        disposable_suffix = os.getenv("RESUME_ANALYZER_POSTGRES_DISPOSABLE")
        if (
            parsed_url.drivername != "postgresql+psycopg"
            or parsed_url.host not in {"127.0.0.1", "localhost"}
            or parsed_url.username != "resume_analyzer_test"
            or not re.fullmatch(r"resume_analyzer_test_[0-9a-f]{12}", parsed_url.database or "")
            or not re.fullmatch(r"[0-9a-f]{12}", disposable_suffix or "")
            or parsed_url.database != f"resume_analyzer_test_{disposable_suffix}"
        ):
            raise RuntimeError("Refusing PostgreSQL tests unless the Compose runner provides a matching disposable marker and URL for a localhost test database/user.")
        engine = create_engine(test_database_url, pool_pre_ping=True)
        with engine.connect() as connection:
            actual_db = connection.scalar(text("SELECT current_database()"))
            actual_user = connection.scalar(text("SELECT current_user"))
            tables = set(inspect(connection).get_table_names())
        if actual_db != parsed_url.database or actual_user != "resume_analyzer_test":
            engine.dispose()
            raise RuntimeError("Connected PostgreSQL identity does not match the disposable Resume Analyzer test URL.")
        required_tables = {
            "branches", "users", "student_profiles", "job_roles", "resumes", "resume_analysis",
            "resume_extractions", "resume_analysis_details",
        }
        missing = required_tables - tables
        if missing:
            engine.dispose()
            raise RuntimeError(f"PostgreSQL test database is missing canonical schema/migration tables: {', '.join(sorted(missing))}")
    else:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    client_student_id, client_user_id = uuid4(), uuid4()
    other_student_id, other_user_id = uuid4(), uuid4()
    test_token, other_test_token = "test-student-token", "test-other-student-token"
    clear_test_tokens()
    register_test_token(test_token, client_user_id)
    register_test_token(other_test_token, other_user_id)
    with factory() as session:
        for index, (student_id, user_id) in enumerate([
            (client_student_id, client_user_id), (other_student_id, other_user_id),
        ], start=1):
            branch_id = uuid4()
            created_at = datetime.now(timezone.utc).replace(tzinfo=None)
            suffix = uuid4().hex
            session.add_all([
                Branch(
                    branch_id=branch_id, branch_code=f"T{suffix[:10]}",
                    branch_name=f"Test Branch {index}", department="Test Department", created_at=created_at,
                ),
                User(
                    user_id=user_id, first_name=f"Test{index}", last_name="Student",
                    email=f"resume-analyzer-{suffix}@example.invalid",
                    password_hash="test-only-not-a-real-password-hash",
                    created_at=created_at, updated_at=created_at,
                ),
            ])
            session.flush()
            session.add(StudentProfile(
                student_id=student_id, user_id=user_id, branch_id=branch_id,
                enrollment_no=f"TEST{suffix[:12]}", created_at=created_at, updated_at=created_at,
            ))
        session.commit()

    def override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    with TestClient(app, headers={"Authorization": f"Bearer {test_token}"}) as test_client:
        yield test_client, factory, client_student_id, other_student_id, other_test_token, tmp_path / "resumes"
    app.dependency_overrides.clear()
    clear_test_tokens()
    engine.dispose()


RESUME_TEXT = """Avery Student
avery@example.com
EDUCATION
BSc Computer Science, 2025
SKILLS
Python, SQL, React, Git
PROJECTS
Campus portal built with React and Python
EXPERIENCE
Developed REST APIs with Python and SQL for services
CERTIFICATIONS
AWS Cloud Practitioner
"""


def upload(client: TestClient, name="resume.pdf", content_type="application/pdf", payload=None):
    return client.post("/api/v1/me/resumes", files={"file": (name, payload if payload is not None else make_pdf(RESUME_TEXT), content_type)})


def test_upload_extracts_structured_resume_and_persists(api):
    client, factory, student_id, *_ = api
    response = upload(client)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "ready"
    assert body["extracted_resume"]["email"] == "avery@example.com"
    assert {"Python", "SQL", "React"} <= set(body["extracted_resume"]["skills"])
    assert body["extracted_resume"]["education"]
    assert body["extracted_resume"]["projects"]
    assert body["extracted_resume"]["experience"]
    assert body["extracted_resume"]["certifications"]
    with factory() as session:
        resume = session.get(Resume, UUID(body["resume_id"]))
        extraction = session.get(ResumeExtraction, UUID(body["resume_id"]))
        assert resume.student_id == student_id
        assert extraction.extracted_text.startswith("Avery Student")


def test_upload_rejects_wrong_type_and_oversized_files(api, monkeypatch):
    client, *_ = api
    wrong_type = upload(client, "resume.txt", "text/plain", b"not pdf")
    assert wrong_type.status_code == 415
    assert wrong_type.json()["detail"]["code"] == "unsupported_file_type"

    malformed = upload(client, payload=b"%PDF-this-is-not-a-valid-pdf")
    assert malformed.status_code == 422
    assert malformed.json()["detail"]["code"] == "invalid_pdf"

    monkeypatch.setenv("MAX_RESUME_BYTES", "10")
    oversized = upload(client, payload=b"%PDF-" + b"x" * 20)
    assert oversized.status_code == 413
    assert oversized.json()["detail"]["code"] == "file_too_large"


def test_extraction_rejects_malformed_and_scanned_pdf():
    with pytest.raises(PDFProcessingError, match="not a valid PDF"):
        extract_pdf(b"not a pdf", max_pages=10)

    image_pdf = pymupdf.open()
    image_pdf.new_page()
    scanned_payload = image_pdf.tobytes()
    image_pdf.close()
    with pytest.raises(PDFProcessingError, match="No selectable text"):
        extract_pdf(scanned_payload, max_pages=10)


def test_authentication_fails_closed_when_host_validator_is_absent(monkeypatch):
    monkeypatch.delenv("STUDENT_TOKEN_VALIDATOR", raising=False)
    with TestClient(app) as client:
        no_token = client.get("/api/v1/me/resumes")
        assert no_token.status_code == 401
        bearer = client.get("/api/v1/me/resumes", headers={"Authorization": "Bearer unverified-token"})
        assert bearer.status_code == 503
        assert bearer.json()["detail"]["code"] == "auth_integration_not_configured"


def test_resume_ownership_hides_other_students_data(api):
    client, factory, _, other_student_id, other_token, _ = api
    resume_id = uuid4()
    with factory() as session:
        session.add(Resume(
            resume_id=resume_id, student_id=other_student_id, resume_file_name="private.pdf",
            resume_storage_path="unused", mime_type="application/pdf", file_size_kb=1,
            version=1, is_default=False, uploaded_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        session.add(ResumeExtraction(
            resume_id=resume_id, extracted_text=RESUME_TEXT,
            structured_data={"skills": ["Python"]}, extraction_version="test-v1",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        session.commit()
    response = client.get(f"/api/v1/me/resumes/{resume_id}")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "resume_not_found"
    owner_response = client.get(f"/api/v1/me/resumes/{resume_id}", headers={"Authorization": f"Bearer {other_token}"})
    assert owner_response.status_code == 200


def test_analysis_returns_transparent_heuristic_and_retrievable_results(api):
    client, *_ = api
    resume_response = upload(client)
    resume_id = resume_response.json()["resume_id"]
    response = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={
        "job_description": "We seek Python React SQL Docker engineers to build reliable software systems.",
    })
    assert response.status_code == 201
    body = response.json()
    assert body["score_method"] == "section_and_keyword_heuristic_v1"
    assert body["ats_score"] == 100
    assert body["skill_match_percentage"] < 100
    assert "Docker" in body["missing_keywords"]
    assert isinstance(body["strengths"], list)
    assert isinstance(body["weaknesses"], list)
    assert isinstance(body["recommendations"], list)

    retrieved = client.get(f"/api/v1/me/resume-analyses/{body['analysis_id']}")
    assert retrieved.status_code == 200
    assert retrieved.json()["analysis_id"] == body["analysis_id"]


def test_analysis_accepts_existing_job_role_reference(api):
    client, factory, *_ = api
    resume_id = upload(client).json()["resume_id"]
    role_id = uuid4()
    with factory() as session:
        session.add(JobRole(job_role_id=role_id, role_title="Python Engineer", category="Software", description="Build Python services with SQL and Docker."))
        session.commit()
    response = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={"job_role_id": str(role_id)})
    assert response.status_code == 201
    assert response.json()["status"] == "completed"
    assert "Docker" in response.json()["missing_keywords"]


def test_question_and_interview_endpoints_report_unconfigured_provider(api):
    client, *_ = api
    resume_response = upload(client)
    resume_id = resume_response.json()["resume_id"]
    question = client.post(f"/api/v1/me/resumes/{resume_id}/questions", json={"question": "Which programming skills are in my resume?"})
    assert question.status_code == 503
    assert question.json()["detail"]["code"] == "ai_provider_not_configured"

    analysis = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={
        "job_description": "A Python engineer will design reliable software services and systems.",
    }).json()
    interview = client.post(f"/api/v1/me/resume-analyses/{analysis['analysis_id']}/interview-questions", json={})
    assert interview.status_code == 503
    assert interview.json()["detail"]["code"] == "ai_provider_not_configured"


def test_complete_authenticated_workflow_with_deterministic_ai(api, monkeypatch):
    from app.routes import resumes as resume_routes

    client, _, _, _, _, _ = api
    target = "Build Python and SQL services with React for reliable products."
    uploaded = upload(client)
    assert uploaded.status_code == 201
    resume_id = uploaded.json()["resume_id"]

    analyzed = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={"job_description": target})
    assert analyzed.status_code == 201
    analysis = analyzed.json()
    assert analysis["resume_id"] == resume_id

    retrieved = client.get(f"/api/v1/me/resume-analyses/{analysis['analysis_id']}")
    assert retrieved.status_code == 200
    assert retrieved.json()["analysis_id"] == analysis["analysis_id"]

    monkeypatch.setattr(resume_routes.ai, "answer_resume_question", lambda text, question, job_description=None: {
        "answer": "The resume lists a campus portal project.", "evidence": ["Campus portal built with React and Python"],
    })
    qna = client.post(f"/api/v1/me/resumes/{resume_id}/questions", json={"question": "Which project is listed?"})
    assert qna.status_code == 200
    assert qna.json()["answer"] == "The resume lists a campus portal project."
    assert qna.json()["evidence"]

    captured = {}
    def fake_generate(_text, categories, count, difficulty, job_description=None):
        captured["target"] = job_description
        return [{"category": categories[0], "question": "How did you build the campus portal?", "rationale": "Project evidence"}]
    monkeypatch.setattr(resume_routes.ai, "generate_interview_questions", fake_generate)
    questions = client.post(
        f"/api/v1/me/resume-analyses/{analysis['analysis_id']}/interview-questions",
        json={"categories": ["project"], "count_per_category": 2, "difficulty": "entry"},
    )
    assert questions.status_code == 200
    assert questions.json()["questions"][0]["category"] == "project"
    assert captured["target"] == target


def test_missing_and_invalid_authentication_are_rejected(api):
    client, *_ = api
    missing = client.get("/api/v1/me/resumes", headers={"Authorization": ""})
    invalid = client.get("/api/v1/me/resumes", headers={"Authorization": "Bearer not-registered"})
    assert missing.status_code == 401
    assert invalid.status_code == 401


def test_analysis_requires_exactly_one_valid_target(api):
    client, *_ = api
    resume_id = upload(client).json()["resume_id"]
    neither = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={})
    both = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={
        "job_role_id": str(uuid4()), "job_description": "A sufficiently long role description for validating targets.",
    })
    short = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={"job_description": "Too short"})
    assert [neither.status_code, both.status_code, short.status_code] == [422, 422, 422]

    unknown_role = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={"job_role_id": str(uuid4())})
    assert unknown_role.status_code == 404
    assert unknown_role.json()["detail"]["code"] == "job_role_not_found"


def test_failed_resume_persistence_removes_saved_pdf(api, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session

    client, _, _, _, _, storage_dir = api
    def fail_commit(_session):
        raise SQLAlchemyError("simulated commit failure")
    monkeypatch.setattr(Session, "commit", fail_commit)
    response = upload(client)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "resume_persistence_failed"
    assert not list(storage_dir.glob("*.pdf"))


def test_ai_provider_uses_configured_endpoint_and_timeout(monkeypatch):
    monkeypatch.setenv("AI_BASE_URL", "https://approved.example/v1/")
    monkeypatch.setenv("AI_API_KEY", "test-only-key")
    monkeypatch.setenv("AI_MODEL", "test-model")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "7.5")
    observed = {}

    class FakeResponse:
        def raise_for_status(self):
            return None
        def json(self):
            return {"choices": [{"message": {"content": "{\"ok\":true}"}}]}

    def fake_post(url, **kwargs):
        observed["url"] = url
        observed.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    assert ai._complete("system", "user") == '{"ok":true}'
    assert observed["url"] == "https://approved.example/v1/chat/completions"
    assert observed["timeout"] == 7.5
    assert observed["headers"]["Authorization"] == "Bearer test-only-key"


def test_ai_provider_timeout_maps_to_clear_provider_error(monkeypatch):
    monkeypatch.setenv("AI_BASE_URL", "https://approved.example/v1")
    monkeypatch.setenv("AI_API_KEY", "test-only-key")
    monkeypatch.setenv("AI_MODEL", "test-model")
    monkeypatch.setattr(ai.httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(httpx.ReadTimeout("timed out")))
    with pytest.raises(ai.AIProviderError) as error:
        ai._complete("system", "user")
    assert error.value.status_code == 502
    assert error.value.code == "ai_provider_error"


def test_resume_qna_returns_only_evidence_present_in_source(monkeypatch):
    monkeypatch.setattr(ai, "_complete", lambda *_args: '{"answer":"Example response","evidence":["Python, SQL, React, Git","This text is not in the resume."]}')

    result = ai.answer_resume_question("Skills\nPython, SQL, React, Git", "Which skills?")

    assert result["evidence"] == ["Python, SQL, React, Git"]


def test_interview_generation_honors_requested_per_category_count(monkeypatch):
    payload = {
        "questions": [
            {"category": "project", "question": "How did you build it?", "rationale": "Project evidence"},
            {"category": "project", "question": "What tradeoffs did you make?", "rationale": "Project evidence"},
            {"category": "technical", "question": "How do you test it?", "rationale": "Technical evidence"},
        ]
    }
    monkeypatch.setattr(ai, "_complete", lambda *_args: json.dumps(payload))

    result = ai.generate_interview_questions("resume text", ["technical", "project"], 1, "entry")

    assert [(item["category"], item["question"]) for item in result] == [
        ("technical", "How do you test it?"),
        ("project", "How did you build it?"),
    ]


def test_interview_generation_rejects_incomplete_provider_results(monkeypatch):
    monkeypatch.setattr(ai, "_complete", lambda *_args: '{"questions":[{"category":"project","question":"How did you build it?"}]}')

    with pytest.raises(ai.AIProviderError) as error:
        ai.generate_interview_questions("resume text", ["project", "technical"], 1, "entry")

    assert error.value.code == "ai_provider_invalid_output"


def test_interview_request_rejects_duplicate_categories(api):
    client, *_ = api
    resume_id = upload(client).json()["resume_id"]
    analysis = client.post(f"/api/v1/me/resumes/{resume_id}/analyses", json={
        "job_description": "A Python engineer will build reliable software systems and APIs.",
    }).json()

    response = client.post(
        f"/api/v1/me/resume-analyses/{analysis['analysis_id']}/interview-questions",
        json={"categories": ["project", "project"], "count_per_category": 1},
    )

    assert response.status_code == 422


def test_ai_provider_rejects_blank_answers_and_questions(monkeypatch):
    monkeypatch.setattr(ai, "_complete", lambda *_args: '{"answer":"   ","evidence":[]}')
    with pytest.raises(ai.AIProviderError) as answer_error:
        ai.answer_resume_question("resume text", "Ask something")
    assert answer_error.value.code == "ai_provider_invalid_output"

    monkeypatch.setattr(ai, "_complete", lambda *_args: '{"questions":[{"category":"project","question":"   "}]}')
    with pytest.raises(ai.AIProviderError) as question_error:
        ai.generate_interview_questions("resume text", ["project"], 1, "entry")
    assert question_error.value.code == "ai_provider_invalid_output"
