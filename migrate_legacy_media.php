<?php
/**
 * ServerWorld Phase 5.4 — Safe Legacy Base64 Media Migration (CLI Only)
 *
 * Migrates legacy Base64 PNG/JPEG images in exams.json into persistent local
 * media storage via media.php helpers, with timestamped backups, dry-run mode,
 * resumable idempotent execution, and post-migration integrity verification.
 */

if (PHP_SAPI !== 'cli') {
    http_response_code(403);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['success' => false, 'error' => 'CLI execution only.']);
    exit(1);
}

require_once __DIR__ . '/media.php';

function swDecodeSupportedDataUri($val): array {
    if (!is_string($val)) {
        return ['is_data_uri' => false];
    }
    $s = trim($val);
    if (stripos($s, 'data:') !== 0) {
        return ['is_data_uri' => false];
    }
    if (!preg_match('/^data:image\/(png|jpeg|jpg);base64,(.+)$/is', $s, $m)) {
        return ['is_data_uri' => true, 'ok' => false, 'error' => 'Unsupported or non-PNG/JPEG data URI.'];
    }
    $bin = base64_decode(preg_replace('/\s+/', '', $m[2]), true);
    if ($bin === false || strlen($bin) === 0) {
        return ['is_data_uri' => true, 'ok' => false, 'error' => 'Invalid base64 encoding in image data URI.'];
    }
    $check = swValidateImageBinary($bin);
    if (!$check['ok']) {
        return ['is_data_uri' => true, 'ok' => false, 'error' => $check['error'] ?? 'Invalid image binary.'];
    }
    return ['is_data_uri' => true, 'ok' => true, 'binary' => $bin, 'ext' => $check['ext'], 'sha256' => hash('sha256', $bin)];
}

function swCreateExamsBackup(string $examsJsonPath, string $backupDir): array {
    if (!is_file($examsJsonPath)) {
        return ['ok' => false, 'error' => "Source exams file not found: {$examsJsonPath}"];
    }
    $raw = @file_get_contents($examsJsonPath);
    $decoded = is_string($raw) ? json_decode($raw, true) : null;
    if (!is_array($decoded)) {
        return ['ok' => false, 'error' => 'Source exams.json is not valid JSON.'];
    }
    if (!is_dir($backupDir) && !@mkdir($backupDir, 0750, true)) {
        return ['ok' => false, 'error' => "Failed to create backup directory: {$backupDir}"];
    }
    $stamp = date('Ymd_His');
    $backupPath = $backupDir . DIRECTORY_SEPARATOR . "exams_pre_migration_{$stamp}.json";
    $seq = 1;
    while (file_exists($backupPath)) {
        $backupPath = $backupDir . DIRECTORY_SEPARATOR . "exams_pre_migration_{$stamp}_{$seq}.json";
        $seq++;
    }
    if (@file_put_contents($backupPath, $raw, LOCK_EX) === false) {
        return ['ok' => false, 'error' => "Failed to write backup file: {$backupPath}"];
    }
    $verifyRaw = @file_get_contents($backupPath);
    if ($verifyRaw !== $raw) {
        return ['ok' => false, 'error' => 'Backup verification mismatch.'];
    }
    return ['ok' => true, 'backup_path' => $backupPath, 'bytes' => strlen($raw), 'exam_count' => count($decoded)];
}

function swStripImageValuesForDiff(array $exam): array {
    $copy = $exam;
    if (!is_array($copy['questions'] ?? null)) return $copy;
    foreach ($copy['questions'] as &$q) {
        if (!is_array($q)) continue;
        unset($q['image'], $q['visualFallbackStem'], $q['optionImages']);
        foreach (['visualFallbackBlocks', 'content_blocks'] as $bf) {
            if (is_array($q[$bf] ?? null)) {
                foreach ($q[$bf] as &$b) {
                    if (is_array($b) && strtoupper((string)($b['type'] ?? '')) === 'IMAGE') {
                        $b['value'] = '__IMAGE_SLOT__';
                    }
                }
                unset($b);
            }
        }
        if (is_array($q['options_structured'] ?? null)) {
            foreach ($q['options_structured'] as &$ob) {
                if (!is_array($ob)) continue;
                foreach ($ob as &$b) {
                    if (is_array($b) && strtoupper((string)($b['type'] ?? '')) === 'IMAGE') {
                        $b['value'] = '__IMAGE_SLOT__';
                    }
                }
                unset($b);
            }
            unset($ob);
        }
    }
    unset($q);
    return $copy;
}

function swVerifyMigratedExamsFile(string $examsJsonPath, string $backupPath, ?string $storageRootOverride = null): array {
    $cur = json_decode((string)@file_get_contents($examsJsonPath), true);
    $orig = json_decode((string)@file_get_contents($backupPath), true);
    if (!is_array($cur) || !is_array($orig)) {
        return ['ok' => false, 'error' => 'Failed to decode migrated or backup exams JSON for verification.'];
    }
    if (count($cur) !== count($orig)) {
        return ['ok' => false, 'error' => 'Exam count mismatch against backup.'];
    }

    $unrelatedDiffs = [];
    $unresolvedUrls = [];
    $remainingValidB64 = 0;
    $remainingInvalidB64 = 0;
    $verifiedUrls = 0;

    $checkField = function ($val, int $examId, $qNum, string $field) use (&$unresolvedUrls, &$remainingValidB64, &$remainingInvalidB64, &$verifiedUrls, $storageRootOverride) {
        if (!is_string($val) || trim($val) === '') return;
        $s = trim($val);
        if (stripos($s, 'data:') === 0) {
            $dec = swDecodeSupportedDataUri($s);
            if (!empty($dec['ok'])) $remainingValidB64++;
            else $remainingInvalidB64++;
            return;
        }
        $ref = swParseMediaReference($s);
        if ($ref !== null) {
            $resolved = swResolveStoredAssetPath($ref['exam_id'], $ref['asset'], $storageRootOverride);
            if ($resolved === null) {
                $unresolvedUrls[] = ['exam_id' => $examId, 'q' => $qNum, 'field' => $field, 'url' => $s];
            } else {
                $verifiedUrls++;
            }
        }
    };

    for ($i = 0; $i < count($cur); $i++) {
        if (json_encode(swStripImageValuesForDiff($cur[$i])) !== json_encode(swStripImageValuesForDiff($orig[$i]))) {
            $unrelatedDiffs[] = intval($cur[$i]['id'] ?? $i);
        }
        $examId = intval($cur[$i]['id'] ?? 0);
        foreach (($cur[$i]['questions'] ?? []) as $qIdx => $q) {
            if (!is_array($q)) continue;
            $qNum = $q['num'] ?? ($qIdx + 1);
            $checkField($q['image'] ?? null, $examId, $qNum, 'image');
            $checkField($q['visualFallbackStem'] ?? null, $examId, $qNum, 'visualFallbackStem');
            if (is_array($q['optionImages'] ?? null)) {
                foreach ($q['optionImages'] as $oi => $ov) {
                    $checkField($ov, $examId, $qNum, "optionImages[{$oi}]");
                }
            }
            foreach (['visualFallbackBlocks', 'content_blocks'] as $bf) {
                if (is_array($q[$bf] ?? null)) {
                    foreach ($q[$bf] as $bi => $b) {
                        if (is_array($b) && strtoupper((string)($b['type'] ?? '')) === 'IMAGE') {
                            $checkField($b['value'] ?? null, $examId, $qNum, "{$bf}[{$bi}]");
                        }
                    }
                }
            }
            if (is_array($q['options_structured'] ?? null)) {
                foreach ($q['options_structured'] as $oi => $ob) {
                    if (!is_array($ob)) continue;
                    foreach ($ob as $bi => $b) {
                        if (is_array($b) && strtoupper((string)($b['type'] ?? '')) === 'IMAGE') {
                            $checkField($b['value'] ?? null, $examId, $qNum, "options_structured[{$oi}][{$bi}]");
                        }
                    }
                }
            }
        }
    }

    return [
        'ok' => empty($unrelatedDiffs) && empty($unresolvedUrls) && $remainingValidB64 === 0,
        'verified_urls' => $verifiedUrls,
        'unresolved_urls' => $unresolvedUrls,
        'remaining_valid_base64' => $remainingValidB64,
        'remaining_invalid_base64' => $remainingInvalidB64,
        'unrelated_diffs' => $unrelatedDiffs
    ];
}

function swMigrateLegacyExamsMedia(array $opts = []): array {
    $examsJsonPath = $opts['examsJsonPath'] ?? (__DIR__ . DIRECTORY_SEPARATOR . 'exams.json');
    $storageRoot = $opts['storageRoot'] ?? swGetMediaStorageRoot();
    $dryRun = !empty($opts['dryRun']);
    $backupDir = $opts['backupDir'] ?? (rtrim($storageRoot, "\\/") . DIRECTORY_SEPARATOR . 'backups');
    $stopAfterExamIndex = isset($opts['stopAfterExamIndex']) ? intval($opts['stopAfterExamIndex']) : null;

    if (!is_file($examsJsonPath)) {
        return ['ok' => false, 'complete' => false, 'error' => "exams.json not found: {$examsJsonPath}"];
    }
    $raw = @file_get_contents($examsJsonPath);
    $exams = is_string($raw) ? json_decode($raw, true) : null;
    if (!is_array($exams)) {
        return ['ok' => false, 'complete' => false, 'error' => 'Invalid JSON in exams.json.'];
    }

    $backupPath = null;
    if (!$dryRun) {
        $bak = swCreateExamsBackup($examsJsonPath, $backupDir);
        if (!$bak['ok']) {
            return ['ok' => false, 'complete' => false, 'error' => $bak['error']];
        }
        $backupPath = $bak['backup_path'];
    }

    $stats = [
        'dry_run' => $dryRun,
        'backup_path' => $backupPath,
        'exams_scanned' => count($exams),
        'questions_scanned' => 0,
        'migrated_new' => 0,
        'deduplicated' => 0,
        'already_media_url' => 0,
        'failed_count' => 0,
        'failed_items' => [],
        'interrupted' => false,
    ];

    $seenHashesPerExam = [];
    $convertVal = function ($val, int $examId, $qNum, string $field) use ($dryRun, $storageRoot, &$stats, &$seenHashesPerExam) {
        if (!is_string($val) || trim($val) === '') return $val;
        $s = trim($val);
        if (strpos($s, 'media.php?') !== false) {
            $stats['already_media_url']++;
            return $val;
        }
        $dec = swDecodeSupportedDataUri($s);
        if (!$dec['is_data_uri']) {
            return $val;
        }
        if (empty($dec['ok'])) {
            $stats['failed_count']++;
            $stats['failed_items'][] = ['exam_id' => $examId, 'q' => $qNum, 'field' => $field, 'error' => $dec['error']];
            return $val;
        }
        if ($examId <= 0) {
            $stats['failed_count']++;
            $stats['failed_items'][] = ['exam_id' => $examId, 'q' => $qNum, 'field' => $field, 'error' => 'Invalid exam ID for media ownership.'];
            return $val;
        }

        if ($dryRun) {
            $hashKey = $examId . '/' . $dec['sha256'] . '.' . $dec['ext'];
            $existing = swResolveStoredAssetPath($examId, $dec['sha256'] . '.' . $dec['ext'], $storageRoot);
            if ($existing !== null || isset($seenHashesPerExam[$hashKey])) {
                $stats['deduplicated']++;
            } else {
                $seenHashesPerExam[$hashKey] = true;
                $stats['migrated_new']++;
            }
            return $val;
        }

        $stored = swStoreExamMediaAsset($examId, $dec['binary'], $storageRoot);
        if (empty($stored['ok']) || empty($stored['url'])) {
            $stats['failed_count']++;
            $stats['failed_items'][] = ['exam_id' => $examId, 'q' => $qNum, 'field' => $field, 'error' => $stored['error'] ?? 'Store failed.'];
            return $val;
        }
        if (!empty($stored['deduplicated'])) {
            $stats['deduplicated']++;
        } else {
            $stats['migrated_new']++;
        }
        return $stored['url'];
    };

    for ($eIdx = 0; $eIdx < count($exams); $eIdx++) {
        $examId = intval($exams[$eIdx]['id'] ?? 0);
        if (!is_array($exams[$eIdx]['questions'] ?? null)) continue;
        $examModified = false;

        foreach ($exams[$eIdx]['questions'] as $qIdx => &$q) {
            if (!is_array($q)) continue;
            $stats['questions_scanned']++;
            $qNum = $q['num'] ?? ($qIdx + 1);

            foreach (['image', 'visualFallbackStem'] as $sf) {
                if (isset($q[$sf])) {
                    $newV = $convertVal($q[$sf], $examId, $qNum, $sf);
                    if ($newV !== $q[$sf]) { $q[$sf] = $newV; $examModified = true; }
                }
            }
            if (is_array($q['optionImages'] ?? null)) {
                foreach ($q['optionImages'] as $oi => $ov) {
                    $newV = $convertVal($ov, $examId, $qNum, "optionImages[{$oi}]");
                    if ($newV !== $ov) { $q['optionImages'][$oi] = $newV; $examModified = true; }
                }
            }
            foreach (['visualFallbackBlocks', 'content_blocks'] as $bf) {
                if (is_array($q[$bf] ?? null)) {
                    foreach ($q[$bf] as $bi => &$b) {
                        if (is_array($b) && strtoupper((string)($b['type'] ?? '')) === 'IMAGE' && isset($b['value'])) {
                            $newV = $convertVal($b['value'], $examId, $qNum, "{$bf}[{$bi}]");
                            if ($newV !== $b['value']) { $b['value'] = $newV; $examModified = true; }
                        }
                    }
                    unset($b);
                }
            }
            if (is_array($q['options_structured'] ?? null)) {
                foreach ($q['options_structured'] as $oi => &$ob) {
                    if (!is_array($ob)) continue;
                    foreach ($ob as $bi => &$b) {
                        if (is_array($b) && strtoupper((string)($b['type'] ?? '')) === 'IMAGE' && isset($b['value'])) {
                            $newV = $convertVal($b['value'], $examId, $qNum, "options_structured[{$oi}][{$bi}]");
                            if ($newV !== $b['value']) { $b['value'] = $newV; $examModified = true; }
                        }
                    }
                    unset($b);
                }
                unset($ob);
            }
        }
        unset($q);

        if (!$dryRun && $examModified) {
            $encoded = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
            if ($encoded === false || @file_put_contents($examsJsonPath, $encoded, LOCK_EX) === false) {
                return array_merge($stats, ['ok' => false, 'complete' => false, 'error' => 'Failed to persist migrated exams.json checkpoint.']);
            }
        }

        if ($stopAfterExamIndex !== null && $eIdx === $stopAfterExamIndex) {
            $stats['interrupted'] = true;
            break;
        }
    }

    $verification = null;
    if (!$dryRun && $backupPath !== null && !$stats['interrupted']) {
        $verification = swVerifyMigratedExamsFile($examsJsonPath, $backupPath, $storageRoot);
    }

    $complete = !$stats['interrupted']
        && $stats['failed_count'] === 0
        && ($dryRun || ($verification && !empty($verification['ok'])));

    return array_merge($stats, [
        'ok' => $complete,
        'complete' => $complete,
        'verification' => $verification,
    ]);
}

function swRestoreExamsBackup(string $backupPath, string $examsJsonPath): array {
    if (!is_file($backupPath)) {
        return ['ok' => false, 'error' => 'Backup file not found.'];
    }
    $raw = @file_get_contents($backupPath);
    if (!is_string($raw) || !is_array(json_decode($raw, true))) {
        return ['ok' => false, 'error' => 'Backup file contains invalid JSON.'];
    }
    if (@file_put_contents($examsJsonPath, $raw, LOCK_EX) === false) {
        return ['ok' => false, 'error' => 'Failed to restore exams.json from backup.'];
    }
    return ['ok' => true, 'restored_bytes' => strlen($raw)];
}

if (isset($_SERVER['SCRIPT_FILENAME']) && realpath($_SERVER['SCRIPT_FILENAME']) === __FILE__) {
    $args = $argv ?? [];
    $isApply = in_array('--apply', $args, true);
    $isDryRun = in_array('--dry-run', $args, true) || !$isApply;
    $restoreArg = null;
    foreach ($args as $a) {
        if (strpos($a, '--restore=') === 0) {
            $restoreArg = substr($a, 10);
        }
    }

    if ($restoreArg !== null) {
        $res = swRestoreExamsBackup($restoreArg, __DIR__ . DIRECTORY_SEPARATOR . 'exams.json');
        echo json_encode($res, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES) . PHP_EOL;
        exit(!empty($res['ok']) ? 0 : 1);
    }

    $res = swMigrateLegacyExamsMedia(['dryRun' => $isDryRun]);
    echo json_encode($res, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES) . PHP_EOL;
    exit(!empty($res['ok']) ? 0 : 1);
}
