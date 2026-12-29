// End-to-end staging test: PDF -> /extract -> admin.html -> DRAFT guard -> Review -> Explicit LIVE -> Student visibility
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');

const root = path.resolve(__dirname, '..');
const read = f => fs.readFileSync(path.join(root, f), 'utf8').replace(/\r\n/g, '\n');
const admin = read('admin.html');

// Call local Python /extract on 2 real PDFs (digital 15-Q with answers, and 3-page scanned)
function runExtract(pdfRelPath) {
  const py = `
import base64, json, sys
from pathlib import Path
sys.path.insert(0, r"${path.join(root, 'vps_mineru_service')}")
from fastapi.testclient import TestClient
import app as mineru_app
c = TestClient(mineru_app.app)
b64 = base64.b64encode(Path(r"${path.join(root, pdfRelPath)}").read_bytes()).decode("ascii")
r = c.post("/extract", json={"pdf_base64": b64})
print(json.dumps(r.json()))
`;
  const out = execFileSync('python', ['-c', py], { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 });
  const jsonLine = out.trim().split('\n').filter(l => l.startsWith('{')).pop();
  return JSON.parse(jsonLine);
}

const policeExtract = runExtract('uploads/1794038883_police_exam_15_questions_with_answers.pdf');
const scannedExtract = runExtract('uploads/1793883745_PDFGallery_20261105_182651.pdf');
assert.equal(policeExtract.success, true);
assert.equal(policeExtract.questions.length, 15);
assert.equal(scannedExtract.success, true);
assert.equal(scannedExtract.questions.length, 3);

// Load real admin.html functions into VM with offline DB stand-in
const els = {};
const el = id => (els[id] ||= { value: '', style: {}, innerHTML: '', innerText: '', files: [] });
const alerts = [];
const dbSaved = [];
const env = {
  require,
  btoa: s => Buffer.from(s, 'binary').toString('base64'),
  TextDecoder,
  URL: { createObjectURL: () => 'blob:stub' },
  window: { katex: require('../assets/katex/katex.min.js'), location: { hostname: 'localhost', pathname: '/admin.html' } },
  document: { getElementById: el },
  sessionStorage: { getItem: () => null },
  exams: [],
  courses: [],
  SW_ADMIN_TOKEN_KEY: 'stub',
  escapeHtml: String,
  saveAllState: () => {},
  showFlash: () => {},
  renderAll: () => {},
  openQuestionManagerModal: () => {},
  renderQmQuestionsList: () => {},
  confirm: () => true,
  alert: m => alerts.push(m),
  dbSaveExam: async ex => { dbSaved.push(JSON.parse(JSON.stringify(ex))); return { success: true }; },
  fetch: async () => ({
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => env.__nextFetchPayload
  })
};
vm.createContext(env);
vm.runInContext(read('assets/sw_question_renderer.js'), env);
for (const fn of [
  'validateKatexString', 'evaluateQuestionUncertainty', 'evaluateExtractionUncertainty',
  'validateExamForPublication', 'generateExtractionDiagnosticReport', 'buildStructuredQuestion',
  'formatQuestionsAsPipeText', 'resolveCropMetadata', 'renderExtractedImagesPreview', 'mapAiQuestionToServerWorld',
  'getExtractionEngineOptions', 'requestAiStructurePdf', 'processPdfWithSelectedEngine',
  'formatAiEngineStatusNote', 'handleCeFilePick', 'handleCreateExam', 'verifyNonCriticalQmQuestions'
]) {
  const m = admin.match(new RegExp('^(?:async )?function ' + fn + '\\([^]*?^}', 'm'));
  assert.ok(m, fn);
  vm.runInContext(m[0], env);
}

async function run() {
  // 1. Failed extraction must not create exam or leave stale questions
  env.__nextFetchPayload = { success: false, error: 'Corrupt PDF' };
  el('ceExtractEngine').value = 'mineru';
  el('ceTitle').value = 'Should Fail';
  const fakePdf = { name: 'bad.pdf', arrayBuffer: async () => new Uint8Array([37, 80, 68, 70]).buffer };
  await env.handleCeFilePick({ files: [fakePdf] });
  assert.match(el('ceFileStatus').innerText, /Failed to process file/);
  assert.equal(env.window.tempCeQuestions, null);

  // 2. Digital 15-Q PDF upload -> saved as DRAFT (never auto-published)
  env.__nextFetchPayload = policeExtract;
  await env.handleCeFilePick({ files: [{ name: 'police.pdf', arrayBuffer: async () => new Uint8Array([37, 80, 68, 70]).buffer }] });
  assert.equal(env.window.tempCeQuestions.length, 15);
  el('ceTitle').value = 'Police Staging Draft';
  el('ceTestType').value = 'mock';
  await env.handleCreateExam({ preventDefault: () => {} });
  assert.equal(env.exams.length, 1);
  assert.equal(env.exams[0].status, 'DRAFT');
  assert.equal(env.exams[0].extractionMeta.job_id, policeExtract.job_id);

  // 3. Duplicate retry of same job_id is blocked
  await env.handleCreateExam({ preventDefault: () => {} });
  assert.equal(env.exams.length, 1);
  assert.ok(alerts.some(a => a.includes('already saved')));

  // 4. Student portal visibility rule: DRAFT is hidden; only LIVE is visible
  const visibleToStudent = list => list.filter(e => String(e.status || '').toUpperCase() === 'LIVE');
  assert.equal(visibleToStudent(env.exams).length, 0);

  // 5. Scanned PDF cannot be auto-verified or published without manual review
  env.__nextFetchPayload = scannedExtract;
  await env.handleCeFilePick({ files: [{ name: 'scanned.pdf', arrayBuffer: async () => new Uint8Array([37, 80, 68, 70]).buffer }] });
  el('ceTitle').value = 'Scanned Staging Draft';
  await env.handleCreateExam({ preventDefault: () => {} });
  assert.equal(env.exams.length, 2);
  assert.equal(env.exams[1].status, 'DRAFT');
  env.verifyNonCriticalQmQuestions(env.exams[1].id);
  assert.equal(env.validateExamForPublication(env.exams[1].questions).canPublish, false);

  // 6. Explicit verification & publish on clean 15-Q exam makes it visible to student portal
  env.exams[0].questions.forEach(q => { q.review_status = 'verified'; });
  assert.equal(env.validateExamForPublication(env.exams[0].questions).canPublish, true);
  env.exams[0].status = 'LIVE';
  assert.equal(visibleToStudent(env.exams).map(e => e.title).join(','), 'Police Staging Draft');

  console.log('E2E PDF staging flow passed: 2 drafts, duplicate blocked, scanned blocked, explicit LIVE visible');
}

run().catch(e => { console.error(e); process.exitCode = 1; });
