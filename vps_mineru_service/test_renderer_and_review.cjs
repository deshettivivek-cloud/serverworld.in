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

console.log('SWRenderer & review UI tests passed');
