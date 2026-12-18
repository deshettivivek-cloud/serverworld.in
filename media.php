<?php
/**
 * ServerWorld Phase 5.1 — Persistent Local Media Storage & Secure Serving
 *
 * Stores validated PNG/JPEG assets outside the public web root using SHA-256
 * content-addressed filenames under <storage_root>/exams/<exam_id>/ and serves
 * them only to authorized administrators or candidates with valid exam attempts.
 */

if (session_status() === PHP_SESSION_NONE) {
    @session_start();
}

require_once __DIR__ . '/db.php';

function swGetMediaStorageRoot(): string {
    $envRoot = getenv('SW_STORAGE_ROOT');
    if (is_string($envRoot) && trim($envRoot) !== '') {
        return rtrim(trim($envRoot), "\\/");
    }

    $cfgFile = __DIR__ . DIRECTORY_SEPARATOR . 'storage_config.php';
    if (is_file($cfgFile)) {
        $cfg = @include $cfgFile;
        if (is_array($cfg) && !empty($cfg['storage_root']) && is_string($cfg['storage_root'])) {
            return rtrim(trim($cfg['storage_root']), "\\/");
        }
        if (defined('SW_STORAGE_ROOT') && is_string(SW_STORAGE_ROOT) && trim(SW_STORAGE_ROOT) !== '') {
            return rtrim(trim(SW_STORAGE_ROOT), "\\/");
        }
    }

    $parentTwo = dirname(__DIR__, 2);
    if ($parentTwo !== '' && is_dir($parentTwo) && is_writable($parentTwo)) {
        return $parentTwo . DIRECTORY_SEPARATOR . 'sw_storage';
    }

    return rtrim(sys_get_temp_dir(), "\\/") . DIRECTORY_SEPARATOR . 'sw_storage';
}

function swValidateExamId($raw): ?int {
    if ($raw === null || $raw === '') {
        return null;
    }
    $s = trim((string)$raw);
    if (!preg_match('/^\d{1,18}$/', $s)) {
        return null;
    }
    $id = intval($s);
    return $id > 0 ? $id : null;
}

function swValidateAssetFilename($raw): ?string {
    if (!is_string($raw) || $raw === '') {
        return null;
    }
    $s = trim($raw);
    if (!preg_match('/^[a-f0-9]{64}\.(png|jpg)$/', $s)) {
        return null;
    }
    return $s;
}

function swIsAdminAuthorized(array $payload = []): bool {
    if (!empty($_SESSION['admin'])) {
        return true;
    }
    $passFile = __DIR__ . DIRECTORY_SEPARATOR . 'admin_pass.txt';
    $storedPass = is_file($passFile) ? trim((string)@file_get_contents($passFile)) : 'admin123';
    $tryPass = trim((string)($payload['adminPass'] ?? $_POST['adminPass'] ?? ''));
    return $tryPass !== '' && hash_equals($storedPass, $tryPass);
}

function swIsCandidateAuthorizedForExam(int $examId, ?string $token = null): bool {
    $sessionRoll = trim((string)($_SESSION['candidate_roll'] ?? $_SESSION['student_roll'] ?? ''));
    $sessionExamId = intval($_SESSION['candidate_exam_id'] ?? 0);

    if ($sessionRoll !== '' && $sessionExamId === $examId) {
        return true;
    }

    $tok = trim((string)($token ?? $_GET['token'] ?? $_SERVER['HTTP_X_ATTEMPT_TOKEN'] ?? ''));
    if ($tok !== '') {
        $attempt = ExamDB::getAttemptByToken($tok);
        if (is_array($attempt) && intval($attempt['examId'] ?? 0) === $examId) {
            $attRoll = trim((string)($attempt['roll'] ?? ''));
            if ($sessionRoll !== '' && $attRoll !== '' && strcasecmp($attRoll, $sessionRoll) === 0) {
                return true;
            }
        }
    }
    return false;
}

function swValidateImageBinary(string $binary, int $maxBytes = 10485760): array {
    $len = strlen($binary);
    if ($len === 0) {
        return ['ok' => false, 'httpStatus' => 400, 'error' => 'Empty image payload.'];
    }
    if ($len > $maxBytes) {
        return ['ok' => false, 'httpStatus' => 413, 'error' => 'Image exceeds maximum allowed size (10 MB).'];
    }

    $ext = null;
    $mime = null;
    $expectedType = null;

    if (substr($binary, 0, 8) === "\x89PNG\r\n\x1a\n") {
        $ext = 'png';
        $mime = 'image/png';
        $expectedType = IMAGETYPE_PNG;
    } elseif (substr($binary, 0, 3) === "\xFF\xD8\xFF") {
        $ext = 'jpg';
        $mime = 'image/jpeg';
        $expectedType = IMAGETYPE_JPEG;
    } else {
        return ['ok' => false, 'httpStatus' => 400, 'error' => 'Unsupported file signature. Only PNG and JPEG images are allowed.'];
    }

    $info = @getimagesizefromstring($binary);
    if ($info === false || ($info[2] ?? 0) !== $expectedType || ($info[0] ?? 0) < 1 || ($info[1] ?? 0) < 1) {
        return ['ok' => false, 'httpStatus' => 400, 'error' => 'Corrupt or invalid PNG/JPEG image data.'];
    }

    return [
        'ok' => true,
        'ext' => $ext,
        'mime' => $mime,
        'width' => intval($info[0]),
        'height' => intval($info[1]),
        'bytes' => $len,
    ];
}

function swStoreExamMediaAsset(int $examId, string $binary, ?string $storageRootOverride = null): array {
    $check = swValidateImageBinary($binary);
    if (!$check['ok']) {
        return $check;
    }

    $root = $storageRootOverride !== null ? rtrim($storageRootOverride, "\\/") : swGetMediaStorageRoot();
    $examDir = $root . DIRECTORY_SEPARATOR . 'exams' . DIRECTORY_SEPARATOR . $examId;
    if (!is_dir($examDir) && !@mkdir($examDir, 0750, true)) {
        return ['ok' => false, 'httpStatus' => 500, 'error' => 'Failed to create persistent media storage directory.'];
    }

    $hash = hash('sha256', $binary);
    $filename = $hash . '.' . $check['ext'];
    $targetPath = $examDir . DIRECTORY_SEPARATOR . $filename;
    $deduplicated = is_file($targetPath);

    if (!$deduplicated) {
        if (@file_put_contents($targetPath, $binary, LOCK_EX) === false) {
            return ['ok' => false, 'httpStatus' => 500, 'error' => 'Failed to write media asset to persistent storage.'];
        }
    }

    return [
        'ok' => true,
        'httpStatus' => 200,
        'exam_id' => $examId,
        'sha256' => $hash,
        'asset' => $filename,
        'mime' => $check['mime'],
        'width' => $check['width'],
        'height' => $check['height'],
        'bytes' => $check['bytes'],
        'deduplicated' => $deduplicated,
        'url' => 'media.php?exam=' . $examId . '&asset=' . $filename,
    ];
}

function swResolveStoredAssetPath(int $examId, string $assetFilename, ?string $storageRootOverride = null): ?string {
    $root = $storageRootOverride !== null ? rtrim($storageRootOverride, "\\/") : swGetMediaStorageRoot();
    $baseDir = realpath($root . DIRECTORY_SEPARATOR . 'exams' . DIRECTORY_SEPARATOR . $examId);
    if ($baseDir === false || !is_dir($baseDir)) {
        return null;
    }
    $candidate = realpath($baseDir . DIRECTORY_SEPARATOR . $assetFilename);
    if ($candidate === false || !is_file($candidate)) {
        return null;
    }
    if (strpos($candidate, $baseDir . DIRECTORY_SEPARATOR) !== 0) {
        return null;
    }
    return $candidate;
}

function swParseMediaReference($val): ?array {
    if (!is_string($val) || trim($val) === '') {
        return null;
    }
    $s = trim($val);
    if (stripos($s, 'data:') === 0 || strpos($s, 'media.php') === false) {
        return null;
    }
    $qPos = strpos($s, '?');
    if ($qPos === false) {
        return null;
    }
    $queryStr = substr($s, $qPos + 1);
    parse_str($queryStr, $params);
    $examId = swValidateExamId($params['exam'] ?? $params['exam_id'] ?? null);
    $asset = swValidateAssetFilename($params['asset'] ?? null);
    if ($examId === null || $asset === null) {
        return null;
    }
    return ['exam_id' => $examId, 'asset' => $asset];
}

function swCollectExamMediaRefs(array $exam): array {
    $refs = [];
    $addRef = function ($val) use (&$refs) {
        $parsed = swParseMediaReference($val);
        if ($parsed !== null) {
            $key = $parsed['exam_id'] . '/' . $parsed['asset'];
            $refs[$key] = $parsed;
        }
    };

    $questions = is_array($exam['questions'] ?? null) ? $exam['questions'] : [];
    foreach ($questions as $q) {
        if (!is_array($q)) continue;
        $addRef($q['image'] ?? null);
        $addRef($q['visualFallbackStem'] ?? null);

        if (is_array($q['optionImages'] ?? null)) {
            foreach ($q['optionImages'] as $optImg) {
                $addRef($optImg);
            }
        }
        foreach (['visualFallbackBlocks', 'content_blocks'] as $blkField) {
            if (is_array($q[$blkField] ?? null)) {
                foreach ($q[$blkField] as $blk) {
                    if (is_array($blk) && strtoupper((string)($blk['type'] ?? '')) === 'IMAGE') {
                        $addRef($blk['value'] ?? null);
                    }
                }
            }
        }
        if (is_array($q['options_structured'] ?? null)) {
            foreach ($q['options_structured'] as $optBlocks) {
                if (!is_array($optBlocks)) continue;
                foreach ($optBlocks as $blk) {
                    if (is_array($blk) && strtoupper((string)($blk['type'] ?? '')) === 'IMAGE') {
                        $addRef($blk['value'] ?? null);
                    }
                }
            }
        }
    }
    return $refs;
}

function swCleanupDeletedExamMedia(int $deletedExamId, ?array $deletedExamRecord, array $remainingExams, ?string $storageRootOverride = null): array {
    if ($deletedExamId <= 0) {
        return ['ok' => false, 'error' => 'Invalid exam ID.', 'deleted_files' => [], 'preserved_shared' => [], 'missing_count' => 0, 'failed' => []];
    }

    $stillReferenced = [];
    foreach ($remainingExams as $remExam) {
        if (!is_array($remExam)) continue;
        if (intval($remExam['id'] ?? 0) === $deletedExamId) continue;
        foreach (swCollectExamMediaRefs($remExam) as $key => $ref) {
            $stillReferenced[$key] = true;
        }
    }

    $candidates = [];
    if (is_array($deletedExamRecord)) {
        foreach (swCollectExamMediaRefs($deletedExamRecord) as $ref) {
            if ($ref['exam_id'] === $deletedExamId) {
                $candidates[$ref['asset']] = true;
            }
        }
    }

    $root = $storageRootOverride !== null ? rtrim($storageRootOverride, "\\/") : swGetMediaStorageRoot();
    $examDir = $root . DIRECTORY_SEPARATOR . 'exams' . DIRECTORY_SEPARATOR . $deletedExamId;
    $realRoot = realpath($root);

    if (is_dir($examDir)) {
        $entries = @scandir($examDir);
        if (is_array($entries)) {
            foreach ($entries as $entry) {
                if ($entry === '.' || $entry === '..') continue;
                $validAsset = swValidateAssetFilename($entry);
                if ($validAsset !== null) {
                    $candidates[$validAsset] = true;
                }
            }
        }
    }

    $deletedFiles = [];
    $preservedShared = [];
    $missingCount = 0;
    $failed = [];

    foreach (array_keys($candidates) as $asset) {
        $refKey = $deletedExamId . '/' . $asset;
        if (isset($stillReferenced[$refKey])) {
            $preservedShared[] = $refKey;
            continue;
        }

        $resolved = swResolveStoredAssetPath($deletedExamId, $asset, $storageRootOverride);
        if ($resolved === null) {
            $missingCount++;
            continue;
        }
        if ($realRoot === false || strpos($resolved, $realRoot . DIRECTORY_SEPARATOR) !== 0 || is_link($resolved)) {
            $failed[] = ['asset' => $refKey, 'error' => 'Refused to delete path outside configured media storage root.'];
            continue;
        }
        if (@unlink($resolved)) {
            $deletedFiles[] = $refKey;
        } else {
            $failed[] = ['asset' => $refKey, 'error' => 'Failed to unlink media asset.'];
        }
    }

    $dirRemoved = false;
    if (is_dir($examDir) && empty($preservedShared) && empty($failed)) {
        $remEntries = @scandir($examDir);
        if (is_array($remEntries) && count($remEntries) <= 2) {
            $dirRemoved = @rmdir($examDir);
        }
    }

    return [
        'ok' => count($failed) === 0,
        'deleted_files' => $deletedFiles,
        'preserved_shared' => $preservedShared,
        'missing_count' => $missingCount,
        'failed' => $failed,
        'dir_removed' => $dirRemoved
    ];
}

if (isset($_SERVER['SCRIPT_FILENAME']) && realpath($_SERVER['SCRIPT_FILENAME']) === __FILE__) {
    swApplyStrictCorsHeaders();
    $method = $_SERVER['REQUEST_METHOD'] ?? 'GET';

    if ($method === 'GET' && ($_GET['action'] ?? '') === 'csrf_token') {
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode(['success' => true, 'csrf_token' => swEnsureCsrfToken()]);
        exit;
    }

    if ($method === 'POST') {
        header('Content-Type: application/json; charset=utf-8');
        $rawBody = file_get_contents('php://input');
        $payload = json_decode((string)$rawBody, true);
        if (!is_array($payload)) {
            $payload = $_POST;
        }
        swEnforceWriteSecurity($payload);

        if (!swIsAdminAuthorized($payload)) {
            http_response_code(403);
            echo json_encode(['success' => false, 'error' => 'Unauthorized: administrator authentication required to store media.']);
            exit;
        }

        if (isset($payload['path']) || isset($payload['file_path']) || isset($_POST['path'])) {
            http_response_code(400);
            echo json_encode(['success' => false, 'error' => 'Arbitrary filesystem paths are not permitted.']);
            exit;
        }

        $examId = swValidateExamId($payload['examId'] ?? $payload['exam_id'] ?? $_POST['examId'] ?? null);
        if ($examId === null) {
            http_response_code(400);
            echo json_encode(['success' => false, 'error' => 'Invalid exam ID.']);
            exit;
        }

        $binary = null;
        if (!empty($_FILES['asset']['tmp_name']) && is_uploaded_file($_FILES['asset']['tmp_name'])) {
            $binary = @file_get_contents($_FILES['asset']['tmp_name']);
        } else {
            $imgStr = $payload['image_base64'] ?? $payload['data_url'] ?? $payload['imageData'] ?? '';
            if (!is_string($imgStr) || trim($imgStr) === '') {
                http_response_code(400);
                echo json_encode(['success' => false, 'error' => 'Missing PNG/JPEG image data.']);
                exit;
            }
            $imgStr = trim($imgStr);
            if (strpos($imgStr, 'data:') === 0) {
                if (!preg_match('/^data:image\/(png|jpeg|jpg);base64,(.+)$/is', $imgStr, $m)) {
                    http_response_code(400);
                    echo json_encode(['success' => false, 'error' => 'Only PNG and JPEG data URLs are allowed.']);
                    exit;
                }
                $imgStr = $m[2];
            }
            $binary = base64_decode(preg_replace('/\s+/', '', $imgStr), true);
            if ($binary === false) {
                http_response_code(400);
                echo json_encode(['success' => false, 'error' => 'Invalid base64 image encoding.']);
                exit;
            }
        }

        if (!is_string($binary)) {
            http_response_code(400);
            echo json_encode(['success' => false, 'error' => 'Failed to read uploaded image payload.']);
            exit;
        }

        $res = swStoreExamMediaAsset($examId, $binary);
        http_response_code(intval($res['httpStatus'] ?? 500));
        unset($res['httpStatus']);
        echo json_encode(array_merge(['success' => !empty($res['ok'])], $res), JSON_UNESCAPED_UNICODE);
        exit;
    }

    if ($method === 'GET') {
        if (isset($_GET['path']) || isset($_GET['file'])) {
            http_response_code(400);
            header('Content-Type: application/json; charset=utf-8');
            echo json_encode(['success' => false, 'error' => 'Arbitrary filesystem paths are not permitted.']);
            exit;
        }

        $examId = swValidateExamId($_GET['exam'] ?? $_GET['exam_id'] ?? null);
        if ($examId === null) {
            http_response_code(400);
            header('Content-Type: application/json; charset=utf-8');
            echo json_encode(['success' => false, 'error' => 'Invalid exam ID.']);
            exit;
        }

        $assetName = swValidateAssetFilename($_GET['asset'] ?? null);
        if ($assetName === null) {
            http_response_code(400);
            header('Content-Type: application/json; charset=utf-8');
            echo json_encode(['success' => false, 'error' => 'Invalid asset identifier.']);
            exit;
        }

        if (!swIsAdminAuthorized() && !swIsCandidateAuthorizedForExam($examId)) {
            http_response_code(403);
            header('Content-Type: application/json; charset=utf-8');
            echo json_encode(['success' => false, 'error' => 'Unauthorized media access.']);
            exit;
        }

        $fullPath = swResolveStoredAssetPath($examId, $assetName);
        if ($fullPath === null) {
            http_response_code(404);
            header('Content-Type: application/json; charset=utf-8');
            echo json_encode(['success' => false, 'error' => 'Media asset not found.']);
            exit;
        }

        $ext = strtolower(pathinfo($fullPath, PATHINFO_EXTENSION));
        $mime = ($ext === 'png') ? 'image/png' : 'image/jpeg';
        header('Content-Type: ' . $mime);
        header('Content-Length: ' . filesize($fullPath));
        header('Cache-Control: private, max-age=86400');
        header('X-Content-Type-Options: nosniff');
        readfile($fullPath);
        exit;
    }

    http_response_code(405);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['success' => false, 'error' => 'Method not allowed.']);
    exit;
}
