<?php
declare(strict_types=1);

require_once __DIR__ . '/../mineru_proxy.php';

function assertTrue(bool $cond, string $msg): void {
  if (!$cond) {
    fwrite(STDERR, "ASSERTION FAILED: {$msg}\n");
    exit(1);
  }
}

$samplePdfB64 = 'data:application/pdf;base64,' . base64_encode("%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n");
$testSecret = 'test_super_secret_token_do_not_leak_999';
$testEnv = [
  'MINERU_CLOUD_URL' => 'https://ai.example.test/structure',
  'MINERU_CLOUD_SECRET' => $testSecret,
];

// 1. Missing MINERU_CLOUD_URL returns 503 MINERU_NOT_CONFIGURED
{
  $res = swProxyMineruPdf($samplePdfB64, [
    'env' => ['MINERU_CLOUD_URL' => '', 'MINERU_CLOUD_SECRET' => ''],
    'config_file' => __DIR__ . '/nonexistent_mineru_config.php',
  ]);
  assertTrue($res['httpStatus'] === 503, 'Missing config should return 503');
  assertTrue(($res['body']['error_code'] ?? '') === 'MINERU_NOT_CONFIGURED', 'Should return MINERU_NOT_CONFIGURED');
  assertTrue(($res['body']['worker_available'] ?? true) === false, 'worker_available should be false');
}

// 2. Geometry-first success sends Bearer auth and normalizes questions
{
  $calls = [];
  $res = swProxyMineruPdf($samplePdfB64, [
    'env' => $testEnv,
    'use_gemini' => false,
    'http_post_fn' => static function (string $url, array $headers, string $body, int $timeout) use (&$calls, $testSecret): array {
      $calls[] = ['url' => $url, 'headers' => $headers, 'body' => $body];
      assertTrue(in_array('Authorization: Bearer ' . $testSecret, $headers, true), 'Must send Bearer auth header');
      assertTrue($url === 'https://ai.example.test/parse-geometry', 'Must call /parse-geometry first');
      return [
        'ok' => true,
        'status' => 200,
        'errno' => 0,
        'error' => '',
        'body' => json_encode([
          'success' => true,
          'summary' => [
            'question_count' => 2,
            'answers_parsed' => 2,
            'answer_key' => 'present',
            'missing_numbers' => [],
            'flagged_question_numbers' => [],
          ],
          'questions' => [
            ['num' => 1, 'q' => 'Q1', 'opts' => ['A', 'B', 'C', 'D'], 'ans' => 0],
            ['num' => 2, 'q' => 'Q2', 'opts' => ['A', 'B', 'C', 'D'], 'ans' => 1],
          ],
        ]),
      ];
    },
  ]);
  assertTrue(count($calls) === 1, 'Should stop after valid geometry response');
  assertTrue($res['httpStatus'] === 200, 'Should return 200');
  assertTrue(($res['body']['parser'] ?? '') === 'geometry', 'Should set parser=geometry');
  assertTrue(($res['body']['questions'][0]['review_status'] ?? '') === 'needs_review', 'Should mark needs_review');
}

// 3. Geometry 422 falls back to /structure with Bearer auth
{
  $calls = [];
  $res = swProxyMineruPdf($samplePdfB64, [
    'env' => $testEnv,
    'pages' => '1-3',
    'use_gemini' => true,
    'http_post_fn' => static function (string $url, array $headers, string $body, int $timeout) use (&$calls, $testSecret): array {
      $calls[] = $url;
      assertTrue(in_array('Authorization: Bearer ' . $testSecret, $headers, true), 'Must send Bearer auth to fallback');
      if (str_ends_with($url, '/parse-geometry')) {
        return ['ok' => true, 'status' => 422, 'errno' => 0, 'error' => '', 'body' => '{"detail":"no text layer"}'];
      }
      assertTrue($url === 'https://ai.example.test/structure', 'Fallback must hit /structure');
      $decoded = json_decode($body, true);
      assertTrue(($decoded['parser'] ?? '') === 'mineru', 'Fallback payload must specify parser=mineru');
      assertTrue(($decoded['pages'] ?? '') === '1-3', 'Fallback payload must forward pages');
      return [
        'ok' => true,
        'status' => 200,
        'errno' => 0,
        'error' => '',
        'body' => json_encode([
          'success' => true,
          'parser' => 'mineru',
          'questions' => [['num' => 1, 'q' => 'Scanned Q1', 'opts' => ['A', 'B', 'C', 'D'], 'ans' => 0]],
        ]),
      ];
    },
  ]);
  assertTrue(count($calls) === 2, 'Should try /parse-geometry then /structure');
  assertTrue($res['httpStatus'] === 200, 'Fallback should succeed with 200');
  assertTrue(($res['body']['geometry_rejected_reason'] ?? '') === 'no_text_layer', 'Should record rejection reason');
}

// 4. Unreachable VPS returns 503 MINERU_VPS_UNREACHABLE and never leaks secret
{
  $res = swProxyMineruPdf($samplePdfB64, [
    'env' => $testEnv,
    'http_post_fn' => static function (string $url, array $headers, string $body, int $timeout): array {
      return [
        'ok' => false,
        'status' => 0,
        'errno' => 7,
        'error' => 'Failed to connect to ai.example.test port 443: Connection refused',
        'body' => '',
      ];
    },
  ]);
  assertTrue($res['httpStatus'] === 503, 'Unreachable VPS must return 503');
  assertTrue(($res['body']['error_code'] ?? '') === 'MINERU_VPS_UNREACHABLE', 'Must return MINERU_VPS_UNREACHABLE');
  assertTrue(($res['body']['worker_available'] ?? true) === false, 'worker_available must be false');
  assertTrue(!str_contains(json_encode($res), $testSecret), 'Response must NEVER contain bearer secret');
}

// 5. VPS timeout returns 504 MINERU_TIMEOUT
{
  $res = swProxyMineruPdf($samplePdfB64, [
    'env' => $testEnv,
    'skip_geometry' => true,
    'http_post_fn' => static function (string $url, array $headers, string $body, int $timeout): array {
      return [
        'ok' => false,
        'status' => 0,
        'errno' => 28,
        'error' => 'Operation timed out',
        'body' => '',
      ];
    },
  ]);
  assertTrue($res['httpStatus'] === 504, 'Timeout must return 504');
  assertTrue(($res['body']['error_code'] ?? '') === 'MINERU_TIMEOUT', 'Must return MINERU_TIMEOUT');
  assertTrue(!empty($res['body']['timed_out']), 'timed_out flag must be true');
}

// 6. Test admin.php route dispatch: mineru allowed from non-local host, docling restricted to local
ob_start();
require_once __DIR__ . '/../admin.php';
ob_end_clean();
{
  $mineruRemote = swDispatchAiStructurePdf([
    'pdf_base64' => $samplePdfB64,
    'parser' => 'mineru',
    'pages' => '1-2',
    'use_gemini' => false,
  ], [
    'is_local' => false,
    'env' => $testEnv,
    'skip_geometry' => true,
    'http_post_fn' => static function (string $url, array $headers, string $body, int $timeout): array {
      return ['ok' => true, 'status' => 200, 'errno' => 0, 'error' => '', 'body' => '{"success":true,"parser":"mineru","questions":[]}'];
    },
  ]);
  assertTrue($mineruRemote['httpStatus'] === 200, 'MinerU via admin.php must work for authenticated non-local requests');

  $doclingRemote = swDispatchAiStructurePdf([
    'pdf_base64' => $samplePdfB64,
    'parser' => 'docling',
  ], [
    'is_local' => false,
  ]);
  assertTrue($doclingRemote['httpStatus'] === 403, 'Docling must remain local-only (403)');
}

echo "ALL_MINERU_PROXY_PHP_TESTS_PASSED\n";
