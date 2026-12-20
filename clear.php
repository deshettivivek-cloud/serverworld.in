<?php
session_start();
require_once __DIR__ . '/db.php';
swApplyStrictCorsHeaders();
header('Content-Type: application/json');

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    echo json_encode(['status' => 'error', 'success' => false, 'error' => 'Method not allowed.']);
    exit;
}

if (empty($_SESSION['admin'])) {
    http_response_code(403);
    echo json_encode(['status' => 'error', 'success' => false, 'error' => 'Unauthorized: administrator login required.']);
    exit;
}

swEnforceWriteSecurity($_POST);

file_put_contents(__DIR__ . '/results.json', json_encode([], JSON_PRETTY_PRINT));

if (!empty($_SERVER['HTTP_ACCEPT']) && strpos($_SERVER['HTTP_ACCEPT'], 'text/html') !== false && empty($_SERVER['HTTP_X_CSRF_TOKEN'])) {
    header('Location: admin.php?cleared=1');
    exit;
}

echo json_encode(['status' => 'ok', 'success' => true, 'msg' => 'Cleared']);
