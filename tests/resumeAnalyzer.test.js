import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import {
  analyzeResume,
  askResumeQuestion,
  ResumeAnalyzerAuthUnavailableError,
  setResumeAnalyzerTokenProvider,
} from '../src/api/resumeAnalyzer.js';

const originalFetch = globalThis.fetch;
let fetchCalls = [];

function mockSuccessfulFetch() {
  fetchCalls = [];
  globalThis.fetch = async (url, options) => {
    fetchCalls.push({ url, options });
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };
}

afterEach(() => {
  setResumeAnalyzerTokenProvider(null);
  globalThis.fetch = originalFetch;
  fetchCalls = [];
});

test('awaits the async token getter and sends its result as a bearer token', async () => {
  mockSuccessfulFetch();
  let releaseToken;
  let getterCalls = 0;
  setResumeAnalyzerTokenProvider(() => {
    getterCalls += 1;
    return new Promise(resolve => { releaseToken = resolve; });
  });

  const pendingRequest = askResumeQuestion('resume-123', 'Which projects use Python?');
  assert.equal(getterCalls, 1);
  assert.equal(fetchCalls.length, 0, 'network request waits for the async token getter');

  releaseToken('synthetic-test-access-token');
  await pendingRequest;

  assert.equal(fetchCalls.length, 1);
  assert.equal(fetchCalls[0].options.headers.Authorization, 'Bearer synthetic-test-access-token');
  assert.equal(fetchCalls[0].url, 'http://127.0.0.1:8000/api/v1/me/resumes/resume-123/questions');
});

test('calls the token getter once for every API request', async () => {
  mockSuccessfulFetch();
  let getterCalls = 0;
  setResumeAnalyzerTokenProvider(async () => `synthetic-token-${++getterCalls}`);

  await analyzeResume('resume-1', { job_description: 'Example role' });
  await analyzeResume('resume-2', { job_description: 'Another example role' });

  assert.equal(getterCalls, 2);
  assert.equal(fetchCalls.length, 2);
  assert.equal(fetchCalls[0].options.headers.Authorization, 'Bearer synthetic-token-1');
  assert.equal(fetchCalls[1].options.headers.Authorization, 'Bearer synthetic-token-2');
});

test('missing provider fails without making a network request', async () => {
  mockSuccessfulFetch();

  await assert.rejects(askResumeQuestion('resume-1', 'Question'), ResumeAnalyzerAuthUnavailableError);
  assert.equal(fetchCalls.length, 0);
});

test('empty token fails without making a network request', async () => {
  mockSuccessfulFetch();
  setResumeAnalyzerTokenProvider(async () => '   ');

  await assert.rejects(askResumeQuestion('resume-1', 'Question'), ResumeAnalyzerAuthUnavailableError);
  assert.equal(fetchCalls.length, 0);
});

test('token getter errors fail without making an unauthenticated request', async () => {
  mockSuccessfulFetch();
  const providerFailure = new Error('synthetic token provider failure');
  setResumeAnalyzerTokenProvider(async () => { throw providerFailure; });

  await assert.rejects(askResumeQuestion('resume-1', 'Question'), error => error === providerFailure);
  assert.equal(fetchCalls.length, 0);
});
