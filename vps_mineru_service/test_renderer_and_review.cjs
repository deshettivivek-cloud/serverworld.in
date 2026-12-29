const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const rendererCode = fs.readFileSync(path.join(__dirname, '..', 'assets', 'sw_question_renderer.js'), 'utf8');
const sandbox = { window: {}, globalThis: {} };
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.runInNewContext(rendererCode, sandbox);
const SWRenderer = sandbox.SWRenderer;
assert(SWRenderer, 'SWRenderer should attach to global');

// 1. Readable text first + inline diagram + View source disclosure (admin only)
const qWithCrop = {
  num: 15,
  q: 'The perpendicular distance of the line from P(2, -10, 1) is',
  image: 'data:image/png;base64,DIAGRAM15',
  originalStemCrop: 'data:image/png;base64,STEMCROP15',
  sourcePages: [2],
  opts: ['', '', '', ''],
  optionImages: [
    'data:image/png;base64,OPT1',
    'data:image/png;base64,OPT2',
    'data:image/png;base64,OPT3',
    'data:image/png;base64,OPT4',
  ],
};

const adminHtml = SWRenderer.renderQuestion(qWithCrop, { isAdmin: true });
assert(adminHtml.indexOf('The perpendicular distance') !== -1, 'Readable text must be rendered');
assert(adminHtml.indexOf('DIAGRAM15') !== -1, 'Inline diagram must be rendered');
assert(adminHtml.indexOf('<details class="sw-source-crop-disclosure"') !== -1, 'Admin view should include View source disclosure');
assert(adminHtml.indexOf('View source (Page 2)') !== -1, 'View source label should include page number');
assert(adminHtml.indexOf('The perpendicular distance') < adminHtml.indexOf('View source (Page 2)'), 'Readable text must appear before View source');

const studentHtml = SWRenderer.renderQuestion(qWithCrop, { isAdmin: false });
assert(studentHtml.indexOf('View source') === -1, 'Student view must not expose admin View source disclosure');

// 2. No "Option 1" placeholders for image-only or missing options
const optImgHtml = SWRenderer.renderOption(qWithCrop, 0, '', { isAdmin: true });
assert(optImgHtml.indexOf('OPT1') !== -1, 'Option image must be rendered');
assert(!/Option\s+1/i.test(optImgHtml), 'Must never render Option 1 placeholder');

const missingOptQ = { num: 99, q: 'Test', opts: ['', 'B', 'C', 'D'] };
const missingAdminHtml = SWRenderer.renderOption(missingOptQ, 0, '', { isAdmin: true });
assert(!/Option\s+1/i.test(missingAdminHtml), 'Missing option must never render Option 1');
assert(missingAdminHtml.indexOf('Missing option') !== -1, 'Admin view should show missing option review indicator');

const missingStudentHtml = SWRenderer.renderOption(missingOptQ, 0, '', { isAdmin: false });
assert(!/Option\s+1/i.test(missingStudentHtml), 'Student view must never render Option 1');

// 3. Diagnostic JSON fields & UNEXPECTED_NEIGHBORING_QUESTION validation from admin.html
const adminCode = fs.readFileSync(path.join(__dirname, '..', 'admin.html'), 'utf8').replace(/\r\n/g, '\n');
const vmAdmin = {
  window: {
    katex: require('../assets/katex/katex.min.js'),
    lastExtractionJobMeta: {
      requestedEngine: 'mineru',
      actualEngine: 'geometry',
      fallbackReason: 'none',
      extractionVersion: '2.1.0-hybrid-page-aware',
    },
  },
};
vm.createContext(vmAdmin);
for (const fn of ['validateKatexString', 'evaluateQuestionUncertainty', 'evaluateExtractionUncertainty', 'generateExtractionDiagnosticReport']) {
  const m = adminCode.match(new RegExp('^(?:async )?function ' + fn + '\\([^]*?^}', 'm'));
  assert(m, fn + ' should exist in admin.html');
  vm.runInContext(m[0], vmAdmin);
}

const leakQ = {
  num: 46,
  q: 'How many substituents are present?\n53. Let A = {2, 3} be a set',
  opts: ['', '', '', ''],
  optionImages: ['data:image/png;base64,A', '', 'data:image/png;base64,C', ''],
  sourcePages: [9],
  column: 'single',
  confidence: { overall: 0.62, level: 'MEDIUM' },
};
const diagRows = vmAdmin.generateExtractionDiagnosticReport([leakQ], []);
assert.strictEqual(diagRows.length, 1);
assert.strictEqual(diagRows[0].requestedEngine, 'mineru');
assert.strictEqual(diagRows[0].actualEngine, 'geometry');
assert.strictEqual(diagRows[0].fallbackReason, 'none');
assert.strictEqual(diagRows[0].extractionVersion, '2.1.0-hybrid-page-aware');
assert.strictEqual(diagRows[0].column, 'single');
assert.deepStrictEqual(Array.from(diagRows[0].optionImageSlots), ['A', 'C']);
assert.strictEqual(diagRows[0].confidence, 0.62);
assert.ok(diagRows[0].uncertaintySignals.includes('UNEXPECTED_NEIGHBORING_QUESTION'), 'Must flag neighboring Q53 inside Q46');
assert.ok(diagRows[0].reviewReason.includes('Q53'), 'Review reason must explain Q53 leak');

console.log('SWRenderer & review UI tests passed');
