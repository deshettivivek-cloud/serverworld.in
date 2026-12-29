<?php
/**
 * ServerWorld — Server-Side Authenticated Proxy for Cloud MinerU VPS Service
 *
 * Keeps MINERU_CLOUD_SECRET strictly on the server (via environment variables
 * or an untracked local mineru_config.php) and never exposes bearer tokens to
 * browser code or error/log responses.
 */

function swGetMineruConfig(?array $envOverride = null, ?string $configFileOverride = null): array {
  $readEnv = static function (string $key) use ($envOverride): string {
    if ($envOverride !== null && array_key_exists($key, $envOverride)) {
      return trim((string)$envOverride[$key]);
    }
    $val = getenv($key);
    if (is_string($val) && trim($val) !== '') {
      return trim($val);
    }
    if (isset($_ENV[$key]) && is_string($_ENV[$key]) && trim($_ENV[$key]) !== '') {
      return trim($_ENV[$key]);
    }
    if (isset($_SERVER[$key]) && is_string($_SERVER[$key]) && trim($_SERVER[$key]) !== '') {
      return trim($_SERVER[$key]);
    }
    return '';
  };

  $cloudUrl = $readEnv('MINERU_CLOUD_URL');
  $cloudSecret = $readEnv('MINERU_CLOUD_SECRET');
  $geomTimeout = intval($readEnv('MINERU_GEOMETRY_TIMEOUT_SEC') ?: '60');
  $structTimeout = intval($readEnv('MINERU_STRUCTURE_TIMEOUT_SEC') ?: '140');

  $cfgFile = $configFileOverride ?? (__DIR__ . DIRECTORY_SEPARATOR . 'mineru_config.php');
  if (($cloudUrl === '' || $cloudSecret === '') && is_string($cfgFile) && is_file($cfgFile)) {
    $cfg = @include $cfgFile;
    if (is_array($cfg)) {
      if ($cloudUrl === '' && !empty($cfg['cloud_url']) && is_string($cfg['cloud_url'])) {
        $cloudUrl = trim($cfg['cloud_url']);
      }
      if ($cloudSecret === '' && !empty($cfg['cloud_secret']) && is_string($cfg['cloud_secret'])) {
        $cloudSecret = trim($cfg['cloud_secret']);
      }
      if (!empty($cfg['geometry_timeout_sec'])) {
        $geomTimeout = intval($cfg['geometry_timeout_sec']);
      }
      if (!empty($cfg['structure_timeout_sec'])) {
        $structTimeout = intval($cfg['structure_timeout_sec']);
      }
    }
  }

  return [
    'cloud_url' => $cloudUrl,
    'cloud_secret' => $cloudSecret,
    'geometry_timeout_sec' => max(15, $geomTimeout),
    'structure_timeout_sec' => max(30, $structTimeout),
  ];
}

function swIsValidMineruUrl(string $url): bool {
  if ($url === '') return false;
  $parts = @parse_url($url);
  if (!is_array($parts)) return false;
  $scheme = strtolower((string)($parts['scheme'] ?? ''));
  $host = trim((string)($parts['host'] ?? ''));
  return in_array($scheme, ['http', 'https'], true) && $host !== '';
}

function swBuildMineruGeometryUrl(string $cloudUrl): string {
  $parts = @parse_url($cloudUrl);
  if (!is_array($parts) || empty($parts['scheme']) || empty($parts['host'])) {
    return preg_replace('#/[^/?#]*([?#].*)?$#', '/parse-geometry$1', $cloudUrl);
  }
  $port = isset($parts['port']) ? ':' . intval($parts['port']) : '';
  $query = isset($parts['query']) && $parts['query'] !== '' ? '?' . $parts['query'] : '';
  return $parts['scheme'] . '://' . $parts['host'] . $port . '/parse-geometry' . $query;
}

function swGetGeometryRejectionReason($summary, int $questionsLength): ?string {
  if (!is_array($summary)) {
    return 'missing_summary';
  }
  $qCount = isset($summary['question_count']) && is_numeric($summary['question_count'])
    ? intval($summary['question_count'])
    : 0;
  $answersParsed = isset($summary['answers_parsed']) && is_numeric($summary['answers_parsed'])
    ? intval($summary['answers_parsed'])
    : -1;
  $answerKey = isset($summary['answer_key']) && is_string($summary['answer_key'])
    ? $summary['answer_key']
    : 'present';
  $missing = isset($summary['missing_numbers']) && is_array($summary['missing_numbers'])
    ? $summary['missing_numbers']
    : null;
  $flagged = isset($summary['flagged_question_numbers']) && is_array($summary['flagged_question_numbers'])
    ? $summary['flagged_question_numbers']
    : null;

  if ($qCount < 2) {
    return "too_few_questions ({$qCount})";
  }
  if ($questionsLength !== $qCount) {
    return "question_count_mismatch ({$questionsLength}/{$qCount})";
  }
  if ($missing === null || count($missing) > 0) {
    $mLen = $missing === null ? 'invalid' : strval(count($missing));
    return "missing_numbers ({$mLen})";
  }
  if (!(($answersParsed === 0 && $answerKey === 'absent') || ($answerKey === 'present' && $answersParsed >= (0.5 * $qCount)) || $answersParsed === $qCount)) {
    return "answers_parsed_mismatch ({$answersParsed}/{$qCount})";
  }
  if ($flagged === null || count($flagged) > (0.50 * $qCount)) {
    $fLen = $flagged === null ? 'invalid' : strval(count($flagged));
    return "flagged_exceeds_50pct ({$fLen}/{$qCount})";
  }
  return null;
}

function swNormalizeGeometryQuestion(array $q, int $idx): array {
  $num = $q['num'] ?? ($idx + 1);
  $rawFlags = $q['flags'] ?? null;
  $reviewFlags = [];
  if (is_array($rawFlags)) {
    if (isset($rawFlags['review']) && is_array($rawFlags['review'])) {
      foreach ($rawFlags['review'] as $f) {
        $reviewFlags[] = (string)$f;
      }
    } elseif (array_is_list($rawFlags)) {
      foreach ($rawFlags as $f) {
        $reviewFlags[] = (string)$f;
      }
    }
  }

  $hasReview = count($reviewFlags) > 0;
  $existingUnc = (isset($q['uncertainty']) && is_array($q['uncertainty'])) ? $q['uncertainty'] : [];
  $existingSignals = (isset($existingUnc['signals']) && is_array($existingUnc['signals'])) ? $existingUnc['signals'] : [];
  if (count($existingSignals) > 0) {
    $signals = $existingSignals;
  } else {
    $signals = array_map(static function (string $f): array {
      return [
        'severity' => 'WARNING',
        'code' => strtoupper($f),
        'message' => $f,
      ];
    }, $reviewFlags);
  }

  $baseLevel = isset($existingUnc['level']) && is_string($existingUnc['level']) ? $existingUnc['level'] : 'OK';
  $q['num'] = $num;
  $q['review_status'] = 'needs_review';
  $q['uncertainty'] = [
    'questionNumber' => $existingUnc['questionNumber'] ?? $num,
    'level' => $baseLevel === 'CRITICAL' ? 'CRITICAL' : ($hasReview ? 'WARNING' : $baseLevel),
    'needsVisualFallback' => $hasReview ? true : !empty($existingUnc['needsVisualFallback']),
    'signals' => $signals,
  ];
  return $q;
}

function swDefaultMineruHttpPost(string $url, array $headers, string $jsonBody, int $timeoutSec): array {
  if (!function_exists('curl_init')) {
    return [
      'ok' => false,
      'status' => 0,
      'body' => '',
      'errno' => -1,
      'error' => 'PHP cURL extension is not enabled on this server.',
    ];
  }

  $ch = curl_init($url);
  if ($ch === false) {
    return [
      'ok' => false,
      'status' => 0,
      'body' => '',
      'errno' => -1,
      'error' => 'Failed to initialize cURL client.',
    ];
  }

  curl_setopt_array($ch, [
    CURLOPT_POST => true,
    CURLOPT_POSTFIELDS => $jsonBody,
    CURLOPT_HTTPHEADER => $headers,
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_CONNECTTIMEOUT => 10,
    CURLOPT_TIMEOUT => max(10, $timeoutSec),
    CURLOPT_SSL_VERIFYPEER => true,
    CURLOPT_SSL_VERIFYHOST => 2,
  ]);

  $respBody = curl_exec($ch);
  $errno = curl_errno($ch);
  $errStr = curl_error($ch);
  $status = intval(curl_getinfo($ch, CURLINFO_HTTP_CODE));
  curl_close($ch);

  if ($respBody === false || $errno !== 0) {
    return [
      'ok' => false,
      'status' => $status,
      'body' => '',
      'errno' => $errno,
      'error' => $errStr !== '' ? $errStr : 'Upstream VPS connection failed.',
    ];
  }

  return [
    'ok' => true,
    'status' => $status,
    'body' => (string)$respBody,
    'errno' => 0,
    'error' => '',
  ];
}

function swProxyMineruPdf(string $pdfBase64, array $options = []): array {
  $cfg = swGetMineruConfig($options['env'] ?? null, $options['config_file'] ?? null);
  $cloudUrl = $cfg['cloud_url'];
  $cloudSecret = $cfg['cloud_secret'];

  if ($cloudUrl === '' || !swIsValidMineruUrl($cloudUrl)) {
    $errMsg = 'Cloud MinerU VPS endpoint (MINERU_CLOUD_URL) is not configured on this PHP server. Configure MINERU_CLOUD_URL and MINERU_CLOUD_SECRET (via environment variables or mineru_config.php), or switch Extraction Engine to Standard (PDF.js + PaddleOCR).';
    return [
      'httpStatus' => 503,
      'body' => [
        'success' => false,
        'worker_available' => false,
        'requestedEngine' => (string)($options['requested_engine'] ?? 'mineru'),
        'actualEngine' => 'none',
        'fallbackReason' => 'mineru_not_configured',
        'proxyError' => $errMsg,
        'error_code' => 'MINERU_NOT_CONFIGURED',
        'error' => $errMsg
      ]
    ];
  }

  if (trim($pdfBase64) === '') {
    return [
      'httpStatus' => 400,
      'body' => ['success' => false, 'error_code' => 'INVALID_PDF', 'error' => 'Missing PDF payload.']
    ];
  }

  $b64 = trim($pdfBase64);
  if (strpos($b64, 'data:') === 0) {
    if (!preg_match('/^data:application\/pdf;base64,(.+)$/is', $b64, $m)) {
      return [
        'httpStatus' => 400,
        'body' => ['success' => false, 'error_code' => 'INVALID_PDF', 'error' => 'Only PDF data URLs are allowed.']
      ];
    }
    $b64 = $m[1];
  }

  $binary = base64_decode(preg_replace('/\s+/', '', $b64), true);
  $maxPdfBytes = intval($options['maxPdfBytes'] ?? (25 * 1024 * 1024));
  if ($binary === false || strlen($binary) === 0) {
    return [
      'httpStatus' => 400,
      'body' => ['success' => false, 'error_code' => 'INVALID_PDF', 'error' => 'Invalid base64 PDF payload.']
    ];
  }
  if (strlen($binary) > $maxPdfBytes) {
    return [
      'httpStatus' => 413,
      'body' => ['success' => false, 'error_code' => 'PDF_TOO_LARGE', 'error' => 'PDF exceeds maximum allowed size (25 MB).']
    ];
  }
  if (substr($binary, 0, 5) !== '%PDF-') {
    return [
      'httpStatus' => 400,
      'body' => ['success' => false, 'error_code' => 'INVALID_PDF', 'error' => 'Invalid PDF signature.']
    ];
  }

  $pagesRaw = trim((string)($options['pages'] ?? 'all'));
  if ($pagesRaw === '') $pagesRaw = 'all';
  if ($pagesRaw !== 'all' && !preg_match('/^\d{1,4}(?:-\d{1,4})?(?:,\d{1,4}(?:-\d{1,4})?)*$/', $pagesRaw)) {
    return [
      'httpStatus' => 400,
      'body' => ['success' => false, 'error_code' => 'INVALID_PAGES', 'error' => 'Invalid page range format. Use "all" or e.g. "1-5".']
    ];
  }

  $useGemini = !empty($options['use_gemini']);
  $modelRaw = trim((string)($options['model'] ?? ''));
  $modelName = ($modelRaw !== '' && preg_match('/^[a-zA-Z0-9._-]{2,64}$/', $modelRaw)) ? $modelRaw : null;

  $headers = [
    'Content-Type: application/json',
    'Accept: application/json',
  ];
  if ($cloudSecret !== '') {
    $headers[] = 'Authorization: Bearer ' . $cloudSecret;
  }

  $httpPostFn = $options['http_post_fn'] ?? 'swDefaultMineruHttpPost';
  $geomTimeoutSec = $useGemini ? max($cfg['geometry_timeout_sec'], 110) : $cfg['geometry_timeout_sec'];
  $structTimeoutSec = $cfg['structure_timeout_sec'];

  if (function_exists('set_time_limit')) {
    @set_time_limit($structTimeoutSec + 60);
  }

  // 1. Try geometry-first endpoint (/parse-geometry) unless explicitly skipped
  $geometryRejectedReason = null;
  $geomStart = microtime(true);
  if (empty($options['skip_geometry'])) {
    $geometryUrl = swBuildMineruGeometryUrl($cloudUrl);
    $geomPayload = [
      'pdf_base64' => $pdfBase64,
      'use_gemini' => $useGemini,
    ];
    if ($modelName !== null) $geomPayload['model'] = $modelName;

    $geomResp = $httpPostFn($geometryUrl, $headers, json_encode($geomPayload), $geomTimeoutSec);
    if (!empty($geomResp['ok'])) {
      $gStatus = intval($geomResp['status'] ?? 0);
      if ($gStatus === 401 || $gStatus === 403) {
        return [
          'httpStatus' => $gStatus,
          'body' => [
            'success' => false,
            'error_code' => 'MINERU_AUTH_ERROR',
            'error' => "MinerU VPS authentication failed (HTTP {$gStatus}). Verify MINERU_CLOUD_SECRET on the PHP server matches the VPS service."
          ]
        ];
      }
      if ($gStatus === 200) {
        $geomParsed = json_decode((string)($geomResp['body'] ?? ''), true);
        if (is_array($geomParsed) && !empty($geomParsed['success'])) {
          $rawQuestions = is_array($geomParsed['questions'] ?? null) ? $geomParsed['questions'] : [];
          $rejection = swGetGeometryRejectionReason($geomParsed['summary'] ?? null, count($rawQuestions));
          if ($rejection === null) {
            $normalized = [];
            foreach ($rawQuestions as $idx => $q) {
              if (is_array($q)) {
                $normalized[] = swNormalizeGeometryQuestion($q, $idx);
              }
            }
            $geomParsed['success'] = true;
            $geomParsed['parser'] = 'geometry';
            $geomParsed['requestedEngine'] = (string)($options['requested_engine'] ?? 'mineru');
            $geomParsed['actualEngine'] = 'geometry';
            $geomParsed['fallbackReason'] = 'none';
            $geomParsed['proxyError'] = 'none';
            $geomParsed['extractionVersion'] = (string)($geomParsed['extractionVersion'] ?? '2.1.0-hybrid-page-aware');
            $geomParsed['questions'] = $normalized;
            return [
              'httpStatus' => 200,
              'body' => $geomParsed,
            ];
          }
          $geometryRejectedReason = $rejection;
        } else {
          $geometryRejectedReason = is_array($geomParsed) ? 'geometry_unsuccessful' : 'geometry_bad_json';
        }
      } elseif ($gStatus === 422) {
        $geometryRejectedReason = 'no_text_layer';
      } else {
        $geometryRejectedReason = "geometry_http_{$gStatus}";
      }
    } else {
      $gErrno = intval($geomResp['errno'] ?? 0);
      $geometryRejectedReason = ($gErrno === 28) ? 'geometry_timeout' : 'geometry_network_error';
    }
  }

  // 2. Fallback to /structure endpoint on the VPS MinerU service
  $elapsedGeom = intval(floor(microtime(true) - $geomStart));
  $remainingStructTimeout = min($structTimeoutSec, max(30, $structTimeoutSec - $elapsedGeom));

  $structPayload = [
    'pdf_base64' => $pdfBase64,
    'parser' => 'mineru',
    'pages' => $pagesRaw,
    'use_gemini' => $useGemini,
  ];
  if ($modelName !== null) $structPayload['model'] = $modelName;

  $upstream = $httpPostFn($cloudUrl, $headers, json_encode($structPayload), $remainingStructTimeout);
  if (empty($upstream['ok'])) {
    $errno = intval($upstream['errno'] ?? 0);
    $isTimeout = ($errno === 28);
    if ($isTimeout) {
      $errMsg = 'Cloud MinerU VPS request timed out. Try a smaller page range (e.g. 1-5) or switch Extraction Engine to Standard (PDF.js + PaddleOCR).';
      return [
        'httpStatus' => 504,
        'body' => [
          'success' => false,
          'timed_out' => true,
          'requestedEngine' => (string)($options['requested_engine'] ?? 'mineru'),
          'actualEngine' => 'none',
          'fallbackReason' => (string)($geometryRejectedReason ?? 'geometry_skipped'),
          'proxyError' => $errMsg,
          'error_code' => 'MINERU_TIMEOUT',
          'error' => $errMsg
        ]
      ];
    }
    $errMsg = 'Cloud MinerU VPS is unreachable (' . ($upstream['error'] ?: 'connection failed') . '). Verify the VPS service is running or switch Extraction Engine to Standard (PDF.js + PaddleOCR).';
    return [
      'httpStatus' => 503,
      'body' => [
        'success' => false,
        'worker_available' => false,
        'requestedEngine' => (string)($options['requested_engine'] ?? 'mineru'),
        'actualEngine' => 'none',
        'fallbackReason' => (string)($geometryRejectedReason ?? 'geometry_skipped'),
        'proxyError' => $errMsg,
        'error_code' => 'MINERU_VPS_UNREACHABLE',
        'error' => $errMsg
      ]
    ];
  }

  $uStatus = intval($upstream['status'] ?? 502);
  if ($uStatus === 401 || $uStatus === 403) {
    return [
      'httpStatus' => $uStatus,
      'body' => [
        'success' => false,
        'error_code' => 'MINERU_AUTH_ERROR',
        'error' => "MinerU VPS authentication failed (HTTP {$uStatus}). Verify MINERU_CLOUD_SECRET on the PHP server matches the VPS service."
      ]
    ];
  }

  $parsed = json_decode((string)($upstream['body'] ?? ''), true);
  if (!is_array($parsed)) {
    $errBody = [
      'success' => false,
      'error_code' => 'MINERU_BAD_RESPONSE',
      'error' => "Cloud MinerU VPS returned non-JSON response (HTTP {$uStatus})."
    ];
    if ($geometryRejectedReason !== null) {
      $errBody['geometry_rejected_reason'] = $geometryRejectedReason;
    }
    return [
      'httpStatus' => 502,
      'body' => $errBody,
    ];
  }

  if ($uStatus >= 400 && empty($parsed['error'])) {
    $detail = $parsed['detail'] ?? null;
    $parsed['success'] = false;
    $parsed['error'] = is_string($detail)
      ? $detail
      : ($detail ? json_encode($detail) : "Cloud MinerU VPS error (HTTP {$uStatus}).");
  }
  if ($geometryRejectedReason !== null) {
    $parsed['geometry_rejected_reason'] = $geometryRejectedReason;
  }
  $parsed['requestedEngine'] = (string)($options['requested_engine'] ?? 'mineru');
  $parsed['actualEngine'] = (string)($parsed['actualEngine'] ?? ($parsed['parser'] ?? ($uStatus >= 400 ? 'none' : 'mineru')));
  $parsed['fallbackReason'] = (string)($geometryRejectedReason ?? 'geometry_skipped');
  $parsed['proxyError'] = ($uStatus >= 400 || empty($parsed['success'])) ? (string)($parsed['error'] ?? "HTTP {$uStatus}") : 'none';
  $parsed['extractionVersion'] = (string)($parsed['extractionVersion'] ?? '2.1.0-hybrid-page-aware');

  return [
    'httpStatus' => $uStatus > 0 ? $uStatus : 200,
    'body' => $parsed,
  ];
}
