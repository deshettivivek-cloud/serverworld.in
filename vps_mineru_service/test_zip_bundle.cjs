const fs = require('node:fs');
const vm = require('node:vm');
const zlib = require('node:zlib');
const assert = require('node:assert/strict');
const path = require('node:path');

const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8').replace(/\r\n/g, '\n');
const admin = read('admin.html');
const els = {};
const element = id => (els[id] ||= { value: '', style: {}, innerHTML: '', innerText: '' });
const noop = () => {};
const saved = [];

const env = {
  require,
  btoa: s => Buffer.from(s, 'binary').toString('base64'),
  TextDecoder,
  Blob: globalThis.Blob,
  Response: globalThis.Response,
  DecompressionStream: undefined, // exercise Node zlib fallback cleanly
  window: { katex: require('../assets/katex/katex.min.js') },
  document: { getElementById: element },
  exams: [],
  SW_ADMIN_TOKEN_KEY: 'stub',
  escapeHtml: String,
  saveAllState: noop,
  showFlash: noop,
  renderAll: noop,
  updateEqImagePreview: noop,
  renderEqOriginalPdfPreview: noop,
  openQuestionManagerModal: noop,
  alert: noop,
  swInvokeEdge: async (route, body) => {
    assert.equal(route, 'admin-save-exam');
    saved.push(JSON.parse(JSON.stringify(body.exam)));
    return { success: true };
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
  'readZipEntries', 'uint8ToDataUri', 'parseCsvRows', 'parseBundleFile',
  'mapAiQuestionToServerWorld', 'validateKatexString', 'evaluateQuestionUncertainty',
  'evaluateExtractionUncertainty', 'validateExamForPublication', 'generateExtractionDiagnosticReport',
  'buildStructuredQuestion', 'formatQuestionsAsPipeText', 'resolveCropMetadata', 'renderExtractedImagesPreview',
  'handleCeFilePick', 'handleCreateExam', 'getExtractionEngineOptions'
]) load(name);

function buildStoredZip(filesMap) {
  const chunks = [];
  const cd = [];
  let offset = 0;
  for (const [name, buf] of Object.entries(filesMap)) {
    const nameBuf = Buffer.from(name, 'utf8');
    const dataBuf = Buffer.isBuffer(buf) ? buf : Buffer.from(buf, 'utf8');
    const lh = Buffer.alloc(30 + nameBuf.length);
    lh.writeUInt32LE(0x04034b50, 0);
    lh.writeUInt16LE(20, 4);
    lh.writeUInt16LE(0, 8);
    lh.writeUInt32LE(dataBuf.length, 18);
    lh.writeUInt32LE(dataBuf.length, 22);
    lh.writeUInt16LE(nameBuf.length, 26);
    nameBuf.copy(lh, 30);
    chunks.push(lh, dataBuf);

    const ch = Buffer.alloc(46 + nameBuf.length);
    ch.writeUInt32LE(0x02014b50, 0);
    ch.writeUInt16LE(20, 4);
    ch.writeUInt16LE(20, 6);
    ch.writeUInt16LE(0, 10);
    ch.writeUInt32LE(dataBuf.length, 20);
    ch.writeUInt32LE(dataBuf.length, 24);
    ch.writeUInt16LE(nameBuf.length, 28);
    ch.writeUInt32LE(offset, 42);
    nameBuf.copy(ch, 46);
    cd.push(ch);
    offset += lh.length + dataBuf.length;
  }
  const cdBuf = Buffer.concat(cd);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(cd.length, 8);
  eocd.writeUInt16LE(cd.length, 10);
  eocd.writeUInt32LE(cdBuf.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...chunks, cdBuf, eocd]);
}

async function run() {
  // 1. Test real 75-question sample ZIP bundle (DEFLATE compressed)
  const zipPath = path.join(__dirname, '..', 'uploads', 'sr_mpc_ready', 'sr_mpc_13_12_2026_bundle.zip');
  const zipBuf = fs.readFileSync(zipPath);
  const fileObj = {
    name: 'sr_mpc_13_12_2026_bundle.zip',
    arrayBuffer: async () => zipBuf.buffer.slice(zipBuf.byteOffset, zipBuf.byteOffset + zipBuf.byteLength)
  };
  await env.handleCeFilePick({ files: [fileObj] });
  assert.match(element('ceFileStatus').innerText, /Loaded 75 question\(s\) & 121 image\(s\)/);
  assert.equal(env.window.tempCeQuestions.length, 75);
  const q45 = env.window.tempCeQuestions[44];
  assert.ok(!q45.stem_image);
  assert.ok(q45.image.startsWith('data:image/png;base64,'));
  assert.deepEqual(Array.from(q45.content_blocks.map(b => b.type)), ['TEXT', 'IMAGE']);
  const q60 = env.window.tempCeQuestions[59];
  assert.equal(q60.optionImages.filter(Boolean).length, 4);

  element('ceTitle').value = 'ZIP Bundle Test';
  await env.handleCreateExam({ preventDefault: noop });
  assert.equal(saved.length, 1);
  assert.equal(saved[0].questions.length, 75);

  // 2. Test CSV + images ZIP bundle
  const tinyPng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
  const csvZip = buildStoredZip({
    'questions.csv': 'num,section,q,opt1,opt2,opt3,opt4,answer,image\n1,Physics,"See figure for $F=ma$",1 N,2 N,3 N,4 N,2,images/q1.png\n',
    'images/q1.png': tinyPng
  });
  const csvRes = await env.parseBundleFile({
    name: 'csv_bundle.zip',
    arrayBuffer: async () => csvZip.buffer.slice(csvZip.byteOffset, csvZip.byteOffset + csvZip.byteLength)
  });
  assert.equal(csvRes.questions.length, 1);
  assert.equal(csvRes.questions[0].ans, 1);
  assert.ok(csvRes.questions[0].image.startsWith('data:image/png;base64,'));

  // 3. Test standalone JSON file
  const jsonRes = await env.parseBundleFile({
    name: 'sample.json',
    text: async () => JSON.stringify([{ num: 1, q: 'Plain $x^2$', opts: ['1', '2', '3', '4'], ans: 0 }])
  });
  assert.equal(jsonRes.questions.length, 1);
  assert.equal(jsonRes.questions[0].q, 'Plain $x^2$');
  // 4. Test verified CSV + diagrams-only ZIP bundle (all 75 questions as text, only diagram questions have images, 0 errors)
  const verPath = path.join(__dirname, '..', 'uploads', 'sr_mpc_ready', 'sr_mpc_13_12_2026_verified_bundle.zip');
  const verBuf = fs.readFileSync(verPath);
  const verRes = await env.parseBundleFile({
    name: 'sr_mpc_13_12_2026_verified_bundle.zip',
    arrayBuffer: async () => verBuf.buffer.slice(verBuf.byteOffset, verBuf.byteOffset + verBuf.byteLength)
  });
  assert.equal(verRes.questions.length, 75);
  assert.equal(verRes.images.length, 12);
  const diagNums = verRes.questions.filter(q => q.image).map(q => q.num);
  assert.deepEqual(Array.from(diagNums), [28, 33, 34, 37, 43, 45, 48, 50]);
  const optImgNums = verRes.questions.filter(q => q.optionImages && q.optionImages.some(Boolean)).map(q => q.num);
  assert.deepEqual(Array.from(optImgNums), [60]);
  assert.equal(verRes.questions.filter(q => q.review_status !== 'verified').length, 0);
  assert.equal(env.validateExamForPublication(verRes.questions).canPublish, true);
  assert.ok(env.window.SWRenderer.renderQuestion(verRes.questions[27]).includes('data:image/png;base64,'));
  assert.ok(!env.window.SWRenderer.renderQuestion(verRes.questions[0]).includes('<img'));

  // 5. Test structured TABLE block + unresolvedImages + suspicious_ocr validation in admin pipeline
  const mappedTableQ = env.mapAiQuestionToServerWorld({
    num: 51,
    q: 'Match the following:',
    opts: ['A', 'B', 'C', 'D'],
    ans: 0,
    tableBlock: { type: 'TABLE', value: [['Col1', 'Col2'], ['A) Sucrose', 'i) Glucose']] }
  }, 0);
  assert.ok(mappedTableQ.content_blocks.some(b => b.type === 'TABLE'));
  assert.ok(env.window.SWRenderer.renderQuestion(mappedTableQ).includes('<table'));

  const brokenMappedQ = env.mapAiQuestionToServerWorld({
    num: 60,
    questionType: 'MCQ',
    q: 'Which statement about staιcmcmts is wrong?',
    opts: [],
    unresolvedImages: [{ locator: 'doc:1/page:7/block:16', page: 7, questionNumber: 60, role: 'option', optionIndex: 0 }]
  }, 0);
  env.evaluateQuestionUncertainty(brokenMappedQ);
  const brokenCodes = new Set(brokenMappedQ.uncertainty.signals.map(s => s.code));
  assert.ok(brokenCodes.has('unresolved_image'));
  assert.ok(brokenCodes.has('missing_options'));
  assert.ok(brokenCodes.has('suspicious_ocr'));
  assert.equal(env.validateExamForPublication([brokenMappedQ]).canPublish, false);

  console.log('ZIP & JSON bundle tests passed:', saved[0].questions.length, 'questions,', csvRes.images.length, 'CSV image, verified:', verRes.questions.length);
}

run().catch(e => { console.error(e); process.exitCode = 1; });
