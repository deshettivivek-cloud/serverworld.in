// Exercise the admin's actual handlers with a local geometry response on stdin.
// Stub persistence at the edge boundary. The VM has no network implementation.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8').replace(/\r\n/g, '\n');
const admin = read('admin.html');
const questions = JSON.parse(fs.readFileSync(0, 'utf8'));
const els = {};
function element(id) {
  return els[id] ||= {value: '', style: {}, innerHTML: ''};
}
const noop = () => {};
const saved = [];
const alerts = [];
// Execute the actual TypeScript request handler offline. Capture the JSON at
// the database boundary, without loading the external security dependencies.
const edge = read('supabase/functions/admin-save-exam/index.ts');
let handleSave, dbRow;
vm.runInNewContext(require('node:module').stripTypeScriptTypes(edge.slice(edge.indexOf('Deno.serve('))), {
  Deno: {serve: handler => { handleSave = handler; }},
  handleCorsPreflight: () => null, requireRole: async () => ({}),
  jsonResponse: (_, status, body) => Response.json(body, {status}),
  getAdminSupabaseClient: () => ({
    from(table) {
      assert.equal(table, 'exams');
      return {upsert(row) {
        dbRow = JSON.parse(JSON.stringify(row));
        return {select: () => ({single: async () => ({data: dbRow, error: null})})};
      }};
    }
  })
});
const submit = exam => handleSave(new Request('http://localhost/admin-save-exam', {
  method: 'POST', body: JSON.stringify({exam})
}));
const env = {
  btoa, window: {katex: require('../assets/katex/katex.min.js')},
  document: {getElementById: element}, exams: [], SW_ADMIN_TOKEN_KEY: 'stub',
  escapeHtml: String, saveAllState: noop, showFlash: noop, renderAll: noop,
  updateEqImagePreview: noop, renderEqOriginalPdfPreview: noop, openQuestionManagerModal: noop,
  alert: msg => alerts.push(msg),
  swInvokeEdge: async (route, body) => {
    assert.equal(route, 'admin-save-exam');
    saved.push(JSON.parse(JSON.stringify(body.exam)));
    return {success: true};
  }
};
vm.createContext(env);
vm.runInContext(read('assets/sw_question_renderer.js'), env);
function load(name, source = admin) {
  const match = source.match(new RegExp('^(?:async )?function ' + name + '\\([^]*?^}', 'm'));
  assert.ok(match, name);
  vm.runInContext(match[0], env);
}
load('dbSaveExam', read('supabase_client.js'));
for (const name of [
  'requestAiStructurePdf', 'mapAiQuestionToServerWorld', 'processPdfWithSelectedEngine',
  'formatAiEngineStatusNote', 'validateKatexString', 'evaluateQuestionUncertainty',
  'evaluateExtractionUncertainty', 'validateExamForPublication', 'generateExtractionDiagnosticReport',
  'buildStructuredQuestion', 'formatQuestionsAsPipeText', 'resolveCropMetadata', 'renderExtractedImagesPreview',
  'handleCreateExam', 'renderQmQuestionsList', 'openEditQModal', 'toggleEqTypeFields',
  'updateEqLivePreview', 'handleSaveEditQuestion', 'closeEditQModal'
]) load(name);
async function run() {
  assert.equal((await submit({title: 'Invalid', questions: null})).status, 400);
  element('ceTitle').value = 'Geometry regression';
  const source = questions[0];
  assert.ok(source.rawStemText.includes('\uf024'));
  const response = await env.processPdfWithSelectedEngine(new ArrayBuffer(1), 'sample.pdf', {
    engine: 'mineru', useGemini: false,
    aiFetcher: async (_, req) => {
      assert.equal(JSON.parse(req.body).use_gemini, false);
      return {ok: true, headers: {get: () => 'application/json'},
        json: async () => ({success: true, parser: 'geometry', questions})};
    }
  });
  assert.match(env.formatAiEngineStatusNote(response.aiSummary), /geometry/i);
  assert.doesNotMatch(env.formatAiEngineStatusNote(response.aiSummary), /gemini/i);
  const rows = response.diagnosticReport;
  for (const [i, row] of rows.entries()) {
    const src = questions[i];
    if (src.rawStemText) {
      assert.equal(row.rawStemText, src.rawStemText);
      assert.equal(row.uncertaintyLevel, 'CRITICAL');
      assert.match(row.uncertaintySignals, [28, 50].includes(src.num) ? /verify_figure/ : /unmapped_pua_glyph/);
    } else {
      assert.equal(row.questionText, src.q);
      assert.ok(row.questionText.trim());
    }
  }
  assert.match(rows[55].uncertaintySignals, /CRITICAL:verify_charge_position/);
  assert.ok(rows[63].questionText.includes('Ca$(OH)_{2}$'));
  assert.doesNotMatch(rows[63].uncertaintySignals, /unmatched_math_brackets/);
  assert.equal(rows[45].uncertaintyLevel, 'CRITICAL');
  assert.match(rows[45].uncertaintySignals, /WARNING:BOUNDARY_FALLBACK/);
  assert.match(rows[45].uncertaintySignals, /CRITICAL:unmapped_pua_glyph/);
  assert.equal(rows[0].missingContent, 'NONE');
  assert.equal(rows[0].uncertaintySignals, 'CRITICAL:unmapped_pua_glyph');
  assert.equal(rows[0].rawStemText, source.rawStemText);
  assert.equal(response.questions[26].q, questions[26].q);
  assert.ok(response.images.some(x => /^Q1\s+stem crop$/i.test(x.label)));
  assert.ok(!response.images.some(x => x.label.startsWith('Q27 ')));
  env.window.tempCeQuestions = response.questions;
  env.window.lastDiagnosticReport = rows;
  const bar = element('bar');
  env.renderExtractedImagesPreview(response.images.slice(0, 1), bar, response.questions);
  assert.ok(bar.innerHTML.includes('Q1.') && bar.innerHTML.includes('View source'));
  assert.ok(!bar.innerHTML.includes('\uf024'));
  element('ceQuestionsText').value = env.formatQuestionsAsPipeText(response.questions);
  const event = {preventDefault: noop};
  await env.handleCreateExam(event);
  assert.equal(saved[0].status, 'DRAFT');
  assert.equal(saved[0].questions.length, 75);
  const exam = env.exams[0] = structuredClone(saved[0]);
  env.renderQmQuestionsList(exam);
  assert.ok(element('qmQuestionsList').innerHTML.includes(source.stem_image));
  env.openEditQModal(exam.id, 0);
  assert.equal(element('eqText').value, '');
  assert.equal(element('eqRawStemText').textContent, source.rawStemText);
  assert.ok(element('eqLiveStudentPreview').innerHTML.includes(source.stem_image));
  assert.ok(!element('eqLiveStudentPreview').innerHTML.includes('\uf024'));
  element('eqReviewStatus').value = 'verified';
  env.handleSaveEditQuestion(event);
  assert.equal(saved.length, 2, alerts.join(' '));
  const portal = read('candidate_portal.html');
  load('parseEmbeddedQuestionOptions', portal);
  load('formatQuestionStatement', portal);
  function once(html, q) {
    assert.equal(html.split(q.image).length, 2);
    if (q.q) {
      assert.equal(html.split(q.q).length, 2);
      assert.ok(html.indexOf(q.q) < html.indexOf(q.image));
    } else assert.ok(!html.includes(q.rawStemText));
  }
  env.openEditQModal(exam.id, 44);
  assert.equal(element('eqText').value, questions[44].q);
  once(element('eqLiveStudentPreview').innerHTML, questions[44]);
  env.handleSaveEditQuestion(event);
  assert.equal(saved.length, 3);
  for (const draft of saved) {
    const result = await submit(draft);
    assert.equal(result.status, 200);
    assert.equal(dbRow.status, 'DRAFT');
    assert.equal(dbRow.questions.length, 75);
    for (const i of [27, 42, 44, 45, 47, 49]) {
      const item = dbRow.questions[i];
      assert.equal(item.image, questions[i].image);
      assert.equal(item.q, questions[i].q);
      once(env.formatQuestionStatement(item), item);
      if (i === 44) assert.deepEqual(item.content_blocks.map(b => b.type), ['TEXT', 'IMAGE']);
    }
    assert.equal(dbRow.questions[0].q, '');
    assert.deepEqual(dbRow.questions[0], draft.questions[0]);
    assert.deepEqual((await result.json()).exam.questions[0], draft.questions[0]);
    const q = draft.questions[0];
    assert.equal(q.image, source.stem_image);
    assert.equal(q.rawStemText, source.rawStemText);
    assert.equal(q.uncertainty.level, 'CRITICAL');
    assert.equal(q.content_blocks.length, 1);
    assert.ok(env.window.SWRenderer.renderQuestion(q).includes(source.stem_image));
  }
  assert.equal(env.validateExamForPublication(exam.questions).canPublish, false);
  const legacy = env.mapAiQuestionToServerWorld({num: 1, q: source.rawStemText,
    stem_image: source.stem_image, opts: source.opts}, 0);
  assert.equal(legacy.q, '');
  assert.equal(legacy.rawStemText, source.rawStemText);
  assert.equal(env.evaluateQuestionUncertainty(legacy).level, 'CRITICAL');
  assert.ok(env.window.SWRenderer.renderQuestion(legacy).includes(source.stem_image));
  const mixed = env.mapAiQuestionToServerWorld({...questions[4], opts: ['10', '', '14', ''],
    optionImages: ['', questions[4].optionImages[1], '', questions[4].optionImages[3]]}, 4);
  assert.deepEqual(Array.from(mixed.opts), ['10', '', '14', '']);
  assert.equal(mixed.ans, 2);
  for (const i of [1, 3]) assert.ok(env.window.SWRenderer.renderOption(mixed, i).includes(mixed.optionImages[i]));
  const missing = env.mapAiQuestionToServerWorld({num: 1, q: source.rawStemText, opts: source.opts}, 0);
  assert.equal(missing.q, source.rawStemText);
  assert.equal(env.evaluateQuestionUncertainty(missing).level, 'CRITICAL');
  const blank = env.mapAiQuestionToServerWorld({num: 1, q: '', opts: source.opts}, 0);
  assert.ok(env.evaluateQuestionUncertainty(blank).signals.some(s => s.code === 'missing_question_text'));
  console.log('Local diagnostics:', rows.length, rows.filter(x => x.uncertaintyLevel === 'CRITICAL').length,
    rows.filter(x => x.uncertaintyLevel === 'WARNING').length, response.images.length);
}
run().catch(e => { console.error(e); process.exitCode = 1; });
