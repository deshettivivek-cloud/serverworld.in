'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const adminHtml = fs.readFileSync(path.resolve(__dirname, '../admin.html'), 'utf8');

// Extract requestAiStructurePdf and processPdfWithSelectedEngine from admin.html
const reqStart = adminHtml.indexOf('async function requestAiStructurePdf(');
const procStart = adminHtml.indexOf('async function processPdfWithSelectedEngine(');
const nextStart = adminHtml.indexOf('function formatAiEngineStatusNote(');
assert(reqStart !== -1 && procStart !== -1 && nextStart !== -1 && reqStart < procStart && procStart < nextStart, 'Could not locate functions in admin.html');
const extractedSrc = adminHtml.slice(reqStart, nextStart);

function makeSandbox(extras = {}) {
  const sandbox = {
    Uint8Array,
    String,
    Array,
    Object,
    JSON,
    Date,
    Error,
    btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
    window: { location: { hostname: 'exam.serverworld.in', pathname: '/admin.php' } },
    sessionStorage: { getItem: () => null },
    mapAiQuestionToServerWorld: (q, i) => ({ ...q, num: q.num || i + 1 }),
    swGetCsrfToken: async () => 'test-csrf-token',
    parsePdfDocument: async () => ({ questions: [{ num: 1, q: 'Standard OCR Q1' }], images: [], ocrSummary: { engine: 'standard' } }),
    generateExtractionDiagnosticReport: () => [],
    ...extras,
  };
  vm.createContext(sandbox);
  vm.runInContext(extractedSrc, sandbox);
  return sandbox;
}

(async () => {
  const pdfBuf = Buffer.from('%PDF-1.4\n%%EOF\n').buffer;

  // 1. MinerU proxy success via admin.php?api=1
  {
    let capturedBody = null;
    const sb = makeSandbox({
      fetch: async (url, init) => {
        assert.strictEqual(url, 'admin.php?api=1');
        capturedBody = JSON.parse(init.body);
        return {
          ok: true,
          status: 200,
          headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'application/json' : '') },
          json: async () => ({
            success: true,
            parser: 'mineru',
            questions: [{ num: 1, q: 'MinerU Q1', opts: ['A', 'B', 'C', 'D'], ans: 0 }],
          }),
        };
      },
    });
    const res = await sb.processPdfWithSelectedEngine(pdfBuf, 'paper.pdf', {
      engine: 'mineru',
      pages: '1-5',
      useGemini: false,
    });
    assert.strictEqual(capturedBody.parser, 'mineru');
    assert.strictEqual(capturedBody.pages, '1-5');
    assert.strictEqual(res.questions.length, 1);
    assert.strictEqual(res.aiSummary.parser, 'mineru');
  }

  // 2. Unreachable VPS (503 JSON) surfaces helpful VPS error, NOT Vercel/Docling message
  {
    const sb = makeSandbox({
      fetch: async () => ({
        ok: false,
        status: 503,
        headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'application/json' : '') },
        json: async () => ({
          success: false,
          worker_available: false,
          error_code: 'MINERU_VPS_UNREACHABLE',
          error: 'Cloud MinerU VPS is unreachable (Connection refused).',
        }),
      }),
    });
    const res = await sb.requestAiStructurePdf(pdfBuf, { parser: 'mineru' });
    assert.strictEqual(res.ok, false);
    assert.strictEqual(res.unavailable, true);
    assert.strictEqual(res.errorCode, 'MINERU_VPS_UNREACHABLE');
    assert(!res.error.includes('Vercel/static hosting'), 'Must not show Vercel/Docling error on PHP 503 JSON');
  }

  // 3. Non-JSON HTML response on static host differentiates MinerU vs Docling
  {
    const sb = makeSandbox({
      fetch: async () => ({
        ok: false,
        status: 405,
        headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'text/html' : '') },
      }),
    });
    const mineruRes = await sb.requestAiStructurePdf(pdfBuf, { parser: 'mineru' });
    assert.strictEqual(mineruRes.errorCode, 'MINERU_PROXY_UNAVAILABLE');
    assert(!mineruRes.error.includes('local Python/Docling'));

    const doclingRes = await sb.requestAiStructurePdf(pdfBuf, { parser: 'docling' });
    assert.strictEqual(doclingRes.errorCode, 'LOCAL_AI_UNAVAILABLE');
    assert(doclingRes.error.includes('local Python/Docling'));
  }

  // 4. Standard PDF.js + PaddleOCR fallback preserved
  {
    let fetchCalled = false;
    const sb = makeSandbox({
      fetch: async () => { fetchCalled = true; },
    });
    const res = await sb.processPdfWithSelectedEngine(pdfBuf, 'paper.pdf', { engine: 'standard' });
    assert.strictEqual(fetchCalled, false, 'Standard engine should not call AI proxy');
    assert.strictEqual(res.questions[0].q, 'Standard OCR Q1');
  }

  console.log('ALL_ADMIN_MINERU_ROUTING_TESTS_PASSED');
})();
