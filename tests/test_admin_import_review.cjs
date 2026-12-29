'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

require(path.resolve(__dirname, '../assets/sw_question_renderer.js'));

const adminHtml = fs.readFileSync(path.resolve(__dirname, '../admin.html'), 'utf8');
const startIdx = adminHtml.indexOf('function resolveCropMetadata(');
const endIdx = adminHtml.indexOf('function mapAiQuestionToServerWorld(');
assert(startIdx !== -1 && endIdx !== -1 && startIdx < endIdx, 'Could not locate import review functions in admin.html');
const src = adminHtml.slice(startIdx, endIdx);

const barEl = { style: {}, innerHTML: '' };
const sandbox = {
  Number,
  String,
  Array,
  Object,
  Math,
  parseInt,
  escapeHtml: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  window: {
    SWRenderer: globalThis.SWRenderer,
    lastDiagnosticReport: [{ q: 1, level: 'WARNING' }],
    tempCeQuestions: null,
    tempCeImages: null,
  },
  document: {
    getElementById: (id) => (id === 'ceExtractedImagesBar' ? barEl : null),
  },
};
sandbox.window.renderMathCalls = 0;
const origRenderMath = globalThis.SWRenderer.renderMath;
sandbox.window.SWRenderer = {
  ...globalThis.SWRenderer,
  renderMath: (el) => { sandbox.window.renderMathCalls++; return origRenderMath(el); },
};

vm.createContext(sandbox);
vm.runInContext(src, sandbox);

const q1Diag = 'data:image/png;base64,Q1DIAGRAM';
const q1StemCrop = 'data:image/png;base64,Q1STEMCROP';
const q2OptA = 'data:image/png;base64,Q2OPTA';
const q2OptB = 'data:image/png;base64,Q2OPTB';
const q2OptC = 'data:image/png;base64,Q2OPTC';
const q2OptD = 'data:image/png;base64,Q2OPTD';
const q3StemCrop = 'data:image/png;base64,Q3STEMCROP';

const questions = [
  {
    num: 1,
    q: 'A block slides down a smooth inclined plane.',
    opts: ['g sin θ', 'g cos θ', 'g tan θ', 'g'],
    image: q1Diag,
    visualFallbackStem: q1StemCrop,
    content_blocks: [
      { type: 'IMAGE', value: q1StemCrop },
      { type: 'IMAGE', ref: 'image' },
    ],
    review_status: 'needs_review',
    uncertainty: { signals: [{ severity: 'WARNING', code: 'CHECK_DIAG', message: 'Verify diagram alignment' }] },
  },
  {
    num: 2,
    q: 'Which structure represents cytosine?',
    opts: ['', '', '', ''],
    optionImages: [q2OptA, q2OptB, q2OptC, q2OptD],
    visualFallbackStem: 'data:image/png;base64,Q2STEMCROP',
    review_status: 'needs_review',
    uncertainty: { signals: [] },
  },
  {
    num: 3,
    q: '',
    opts: ['1', '2', '3', '4'],
    image: q3StemCrop,
    visualFallbackStem: q3StemCrop,
    review_status: 'needs_review',
    uncertainty: { signals: [] },
  },
];

// Provide crops intentionally in reverse/mixed order with explicit metadata
// to prove we use metadata rather than array index!
const images = [
  { dataUrl: q2OptC, role: 'option', questionIndex: 1, questionNum: 2, optionIndex: 2, label: 'Q2 Option C', page: 2 },
  { dataUrl: q1Diag, role: 'diagram', questionIndex: 0, questionNum: 1, label: 'Q1 Diagram', page: 1 },
  { dataUrl: q1StemCrop, role: 'stem_crop', questionIndex: 0, questionNum: 1, label: 'Q1 Stem crop', page: 1 },
  { dataUrl: q2OptA, role: 'option', questionIndex: 1, questionNum: 2, optionIndex: 0, label: 'Q2 Option A', page: 2 },
  { dataUrl: q2OptB, role: 'option', questionIndex: 1, questionNum: 2, optionIndex: 1, label: 'Q2 Option B', page: 2 },
  { dataUrl: q2OptD, role: 'option', questionIndex: 1, questionNum: 2, optionIndex: 3, label: 'Q2 Option D', page: 2 },
];

sandbox.window.tempCeQuestions = questions;
sandbox.window.tempCeImages = images;
sandbox.renderExtractedImagesPreview(images, barEl, questions, 'ce');

const html = barEl.innerHTML;

// 1. Primary view is question-by-question
assert(html.includes('sw-import-q-review-list'), 'Should render question-by-question review list');
assert(html.includes('A block slides down a smooth inclined plane.'), 'Q1 text should be main content');
assert(html.includes('Which structure represents cytosine?'), 'Q2 text should be main content');
assert(html.includes('Needs Review'), 'Should preserve review warning badge');
assert(html.includes('Verify diagram alignment'), 'Should preserve uncertainty signals');

// 2. Diagram appears ONLY inside Q1 card, and Q1 stem crop is ONLY in collapsed "View source crop" disclosure
const q1Start = html.indexOf('Q1.');
const q2Start = html.indexOf('Q2.');
const q3Start = html.indexOf('Q3.');
const diagSectionStart = html.indexOf('<details class="sw-extraction-diagnostics"');
assert(q1Start < q2Start && q2Start < q3Start && q3Start < diagSectionStart, 'Questions should appear before collapsed diagnostics');

const q1CardHtml = html.slice(q1Start, q2Start);
const q2CardHtml = html.slice(q2Start, q3Start);
const q3CardHtml = html.slice(q3Start, diagSectionStart);

assert(q1CardHtml.includes(q1Diag), 'Q1 card should contain Q1 diagram');
assert(!q1CardHtml.includes(q2OptA), 'Q1 card must not contain Q2 option images');
assert(!q2CardHtml.includes(q1Diag), 'Q2 card must not contain Q1 diagram');

const q1BeforeCropDisclosure = q1CardHtml.split('<details class="sw-source-crop-disclosure"')[0];
assert(!q1BeforeCropDisclosure.includes(q1StemCrop), 'Q1 main question must NOT render full-stem crop image');
assert(q1CardHtml.includes('<details class="sw-source-crop-disclosure"'), 'Q1 should have collapsed View source crop disclosure');
assert(!/<details class="sw-source-crop-disclosure"[^>]*\bopen\b/i.test(q1CardHtml), 'View source crop disclosure must be collapsed');
assert(q1CardHtml.includes('View source crop') && q1CardHtml.includes(q1StemCrop), 'Q1 View source crop disclosure should contain stem crop');

// 3. Unusable/empty stem text shows "Text extraction needs review" and keeps crop in View source crop disclosure
assert(q3CardHtml.includes('Text extraction needs review'), 'Q3 with empty stem text must show review notice');
const q3BeforeCropDisclosure = q3CardHtml.split('<details class="sw-source-crop-disclosure"')[0];
assert(!q3BeforeCropDisclosure.includes(q3StemCrop), 'Q3 must not show stem_crop as main question');
assert(q3CardHtml.includes('View source crop') && q3CardHtml.includes(q3StemCrop), 'Q3 must keep source crop available in disclosure');

const idxA = q2CardHtml.indexOf(q2OptA);
const idxB = q2CardHtml.indexOf(q2OptB);
const idxC = q2CardHtml.indexOf(q2OptC);
const idxD = q2CardHtml.indexOf(q2OptD);
assert(idxA !== -1 && idxB !== -1 && idxC !== -1 && idxD !== -1, 'All 4 option images A-D must be in Q2 card');
assert(idxA < idxB && idxB < idxC && idxC < idxD, 'Option images must appear in A-D order');

// 4. Global crop gallery is hidden behind collapsed <details> disclosure
assert(html.includes('<details class="sw-extraction-diagnostics"'), 'Diagnostics disclosure must be a <details> element');
assert(!/<details class="sw-extraction-diagnostics"[^>]*\bopen\b/i.test(html), 'Diagnostics <details> must be collapsed by default');
assert(html.includes('Extraction diagnostics / source crops (6 source crops)'), 'Summary must label diagnostics/source crops');

// 5. Role labels & dropdowns use metadata, never mislabeling option crops as "PDF stem crop"
assert(!html.includes('PDF stem crop'), 'Must not mislabel crops/options as PDF stem crop');
assert(html.includes('Role: Option C'), 'Must label option C crop using metadata');
assert(html.includes('Role: Diagram'), 'Must label diagram crop using metadata');
assert(html.includes('Role: Stem crop'), 'Must label stem crop using metadata');

// 6. Reassigning an option crop updates optionImages[optionIndex], not q.image
sandbox.reassignExtractedImage('ce', 0, '0');
assert.strictEqual(questions[0].optionImages[2], q2OptC, 'Reassigning option C crop should assign to target question optionImages[2]');
assert.strictEqual(questions[0].image, q1Diag, 'Reassigning option crop must not overwrite target question stem diagram');

console.log('ALL_ADMIN_IMPORT_REVIEW_TESTS_PASSED');
