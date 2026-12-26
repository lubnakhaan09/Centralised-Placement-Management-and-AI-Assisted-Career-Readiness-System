const API_BASE_URL = (import.meta.env?.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');

// The host application should register its existing session/token provider at startup.
// This module deliberately does not read tokens from browser storage or invent a token.
let tokenProvider = null;

export function setResumeAnalyzerTokenProvider(provider) {
  if (provider !== null && typeof provider !== 'function') {
    throw new TypeError('Resume Analyzer token provider must be a function or null.');
  }
  tokenProvider = provider;
}

export class ResumeAnalyzerAuthUnavailableError extends Error {
  constructor() {
    super('Student authentication is not connected. Integrate the CampusConnect token provider to use Resume Analyzer.');
    this.name = 'ResumeAnalyzerAuthUnavailableError';
  }
}

async function request(path, { body, isForm = false } = {}) {
  if (!tokenProvider) throw new ResumeAnalyzerAuthUnavailableError();
  const token = await tokenProvider();
  if (typeof token !== 'string' || !token.trim()) throw new ResumeAnalyzerAuthUnavailableError();

  const headers = { Authorization: `Bearer ${token}` };
  if (!isForm) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/v1/me${path}`, {
      method: 'POST', headers, body: isForm ? body : JSON.stringify(body)
    });
  } catch {
    throw new Error('Could not reach the Resume Analyzer API. Check the API URL and that the backend is running.');
  }

  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try {
      const payload = await response.json();
      const detail = payload?.detail;
      message = typeof detail === 'string' ? detail : detail?.message || detail?.code || message;
      if (detail?.code === 'auth_integration_not_configured') {
        message = 'The backend student-token validator is not configured. Ask the backend team to connect the trusted validator.';
      } else if (detail?.code === 'ai_provider_not_configured') {
        message = 'The backend AI provider is not configured. Q&A and interview generation are unavailable until it is configured.';
      }
    } catch { /* Keep the HTTP status message when the response is not JSON. */ }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

export function uploadResume(file) {
  const form = new FormData();
  form.append('file', file);
  return request('/resumes', { body: form, isForm: true });
}

export function analyzeResume(resumeId, target) {
  return request(`/resumes/${encodeURIComponent(resumeId)}/analyses`, { body: target });
}

export function askResumeQuestion(resumeId, question) {
  return request(`/resumes/${encodeURIComponent(resumeId)}/questions`, { body: { question } });
}

export function generateInterviewQuestions(analysisId) {
  return request(`/resume-analyses/${encodeURIComponent(analysisId)}/interview-questions`, {
    body: { categories: ['technical', 'behavioral', 'project', 'role_specific'], count_per_category: 2, difficulty: 'mixed' }
  });
}

export function isResumeAnalyzerAuthenticated() {
  return Boolean(tokenProvider);
}
