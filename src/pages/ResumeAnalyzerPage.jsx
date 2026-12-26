import { useState } from 'react';
import '../resume-analyzer.css';
import { LoadingState, Metric, PageTitle, Ring, SectionHead, Tag } from '../components/ui';
import {
  analyzeResume, askResumeQuestion, generateInterviewQuestions, isResumeAnalyzerAuthenticated,
  ResumeAnalyzerAuthUnavailableError, uploadResume
} from '../api/resumeAnalyzer';

const asPercent = value => `${Math.round(Number(value) || 0)}%`;

export default function ResumeAnalyzerPage() {
  const [resume, setResume] = useState(null);
  const [analysis, setAnalysis] = useState(null);
  const [fileName, setFileName] = useState('');
  const [targetType, setTargetType] = useState('description');
  const [jobDescription, setJobDescription] = useState('');
  const [jobRoleId, setJobRoleId] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState('');
  const [interviewQuestions, setInterviewQuestions] = useState([]);

  const authenticated = isResumeAnalyzerAuthenticated();

  async function onFileSelected(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    setError(''); setAnalysis(null); setAnswer(''); setInterviewQuestions([]); setResume(null);
    setFileName(file.name);
    if (!file.name.toLowerCase().endsWith('.pdf') || file.type && file.type !== 'application/pdf') {
      setError('Choose a PDF file.'); return;
    }
    if (file.size > 10 * 1024 * 1024) { setError('The PDF exceeds the 10 MiB upload limit.'); return; }
    setBusy('upload');
    try {
      const uploaded = await uploadResume(file);
      setResume(uploaded);
    } catch (err) {
      setError(err instanceof ResumeAnalyzerAuthUnavailableError ? err.message : err.message || 'Resume upload failed.');
    } finally { setBusy(''); event.target.value = ''; }
  }

  async function onAnalyze() {
    setError(''); setAnalysis(null); setInterviewQuestions([]); setAnswer('');
    if (!resume?.resume_id) { setError('Upload a resume successfully before analyzing it.'); return; }
    const target = targetType === 'description'
      ? { job_description: jobDescription.trim() }
      : { job_role_id: jobRoleId.trim() };
    if (targetType === 'description' && target.job_description.length < 30) {
      setError('Enter a job description with at least 30 characters.'); return;
    }
    if (targetType === 'role' && !target.job_role_id) { setError('Enter the existing job-role UUID.'); return; }
    setBusy('analysis');
    try { setAnalysis(await analyzeResume(resume.resume_id, target)); }
    catch (err) { setError(err.message || 'Analysis failed.'); }
    finally { setBusy(''); }
  }

  async function onAsk() {
    setError(''); setAnswer('');
    if (!resume?.resume_id) { setError('Upload a resume before asking a question.'); return; }
    if (question.trim().length < 3) { setError('Enter a question with at least 3 characters.'); return; }
    setBusy('question');
    try { const result = await askResumeQuestion(resume.resume_id, question.trim()); setAnswer(result.answer || 'No answer was returned.'); }
    catch (err) { setError(err.message || 'Resume Q&A failed.'); }
    finally { setBusy(''); }
  }

  async function onGenerateQuestions() {
    setError(''); setInterviewQuestions([]);
    if (!analysis?.analysis_id) { setError('Complete an analysis before generating interview questions.'); return; }
    setBusy('interview');
    try { const result = await generateInterviewQuestions(analysis.analysis_id); setInterviewQuestions(result.questions || []); }
    catch (err) { setError(err.message || 'Interview-question generation failed.'); }
    finally { setBusy(''); }
  }

  const extracted = resume?.extracted_resume;
  return <>
    <PageTitle eyebrow="AI CAREER INTELLIGENCE" title="Resume Analyzer" text="Turn your resume into clear, actionable career insights." />
    {!authenticated && <div className="ra-alert" role="status">Authentication is not connected. Integrate the existing CampusConnect token source with <code>setResumeAnalyzerTokenProvider</code> in <code>src/api/resumeAnalyzer.js</code>. No credentials are stored by this page.</div>}
    {error && <div className="ra-alert error" role="alert">{error}</div>}

    <section className="upload card ai-card">
      <div className="ai-label">✦ AI RESUME ANALYSIS</div>
      <div className="upload-inner">
        <div className="upload-icon">↑</div>
        <h3>{fileName || 'Choose your resume'}</h3>
        <p>{resume ? `Uploaded and processed · ${resume.extracted_resume?.skills?.length || 0} skills detected` : 'Upload a PDF to extract resume details and enable analysis.'}</p>
        <div className="upload-actions">
          <label className="button secondary">{busy === 'upload' ? 'Uploading…' : 'Browse PDF'}<input type="file" accept="application/pdf,.pdf" onChange={onFileSelected} disabled={Boolean(busy)} hidden /></label>
        </div>
        <small>PDF only · Maximum 10 MiB. Scanned image-only PDFs may not contain extractable text.</small>
      </div>
    </section>

    {resume && <section className="card ra-panel">
      <SectionHead title="Analyze for a target role" subtitle="Choose an existing role ID or provide a job description." />
      <div className="ra-tabs"><button className={targetType === 'description' ? 'active' : ''} onClick={() => setTargetType('description')}>Job description</button><button className={targetType === 'role' ? 'active' : ''} onClick={() => setTargetType('role')}>Existing role ID</button></div>
      {targetType === 'description' ? <textarea aria-label="Job description" value={jobDescription} onChange={e => setJobDescription(e.target.value)} placeholder="Paste the job description here (at least 30 characters)…" /> : <input aria-label="Job role UUID" value={jobRoleId} onChange={e => setJobRoleId(e.target.value)} placeholder="Existing job_role_id UUID" />}
      <button className="button" onClick={onAnalyze} disabled={Boolean(busy)}>{busy === 'analysis' ? 'Analyzing…' : '✦ Analyze Resume'}</button>
    </section>}

    {busy === 'analysis' && <LoadingState text="Analyzing your resume against the target…" />}

    {analysis && <>
      <section className="score-summary card"><div><div className="section-kicker">ANALYSIS RESULTS · HEURISTIC</div><h2>Resume and role analysis</h2><p>Scores are transparent rule-based indicators, not a validated prediction of a commercial ATS outcome.</p></div><Ring value={analysis.ats_score} label="ATS Score" sublabel={analysis.score_method || 'Heuristic'} large /></section>
      <section className="metrics-grid">
        <Metric icon="⌘" label="Keyword Match" value={asPercent(analysis.keyword_match_percentage)} note="Target terms found in resume" />
        <Metric icon="◈" label="Skill Match" value={asPercent(analysis.skill_match_percentage)} note="Recognized skill overlap" tone="green" />
        <Metric icon="▤" label="Experience Match" value={asPercent(analysis.experience_match_percentage)} note="Target evidence in experience" tone="purple" />
        <Metric icon="◌" label="Overall Job Match" value={asPercent(analysis.job_match_percentage)} note={`Formatting heuristic ${asPercent(analysis.formatting_score)}`} tone="amber" />
      </section>
      <section className="content-grid">
        <article className="card ra-panel"><SectionHead title="Strengths" /><ListOrEmpty items={analysis.strengths} empty="No strengths were returned." /></article>
        <article className="card ra-panel"><SectionHead title="Weaknesses" /><ListOrEmpty items={analysis.weaknesses} empty="No weaknesses were returned." /></article>
        <article className="card ra-panel"><SectionHead title="Missing keywords" /><div className="tags">{analysis.missing_keywords?.length ? analysis.missing_keywords.map(word => <Tag key={word} kind="warning">{word}</Tag>) : <p>No missing keywords were returned.</p>}</div></article>
        <article className="card ra-panel"><SectionHead title="Recommendations" /><ListOrEmpty items={analysis.recommendations} empty="No recommendations were returned." /></article>
      </section>
      <section className="card ra-panel">
        <SectionHead title="Interview question practice" subtitle="Generate role- and resume-informed questions with the configured AI provider." />
        <button className="button" onClick={onGenerateQuestions} disabled={Boolean(busy)}>{busy === 'interview' ? 'Generating…' : 'Generate interview questions'}</button>
        {interviewQuestions.length > 0 && <ol className="ra-list">{interviewQuestions.map((item, index) => <li key={`${item.category}-${index}`}><b>{item.category}</b> — {item.question}{item.rationale && <small>{item.rationale}</small>}</li>)}</ol>}
        {analysis && interviewQuestions.length === 0 && busy !== 'interview' && <p className="ra-muted">No interview questions have been generated yet.</p>}
      </section>
    </>}

    {resume && <section className="card ra-panel">
      <SectionHead title="Ask your resume" subtitle="Answers require the backend AI provider and should be grounded in your uploaded resume." />
      <textarea aria-label="Question about resume" value={question} onChange={e => setQuestion(e.target.value)} placeholder="Ask a question about your resume…" />
      <button className="button" onClick={onAsk} disabled={Boolean(busy)}>{busy === 'question' ? 'Getting answer…' : 'Ask question'}</button>
      {answer && <div className="ra-answer"><b>Answer</b><p>{answer}</p></div>}
    </section>}

    {resume && extracted && <section className="card ra-panel"><SectionHead title="Extracted resume details" subtitle="Heuristically extracted from the uploaded PDF." />
      {['skills', 'education', 'projects', 'experience', 'certifications'].map(key => <div className="ra-extracted" key={key}><b>{key[0].toUpperCase() + key.slice(1)}</b><div className="tags">{extracted[key]?.length ? extracted[key].map((item, index) => <Tag key={`${key}-${index}`}>{item}</Tag>) : <span className="ra-muted">No {key} detected.</span>}</div></div>)}
    </section>}
  </>;
}

function ListOrEmpty({ items = [], empty }) {
  return items.length ? <ul className="ra-list">{items.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}</ul> : <p className="ra-muted">{empty}</p>;
}
