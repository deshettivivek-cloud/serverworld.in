<?php
session_start();
require_once __DIR__ . '/db.php';
swApplyStrictCorsHeaders();
header('Content-Type: application/json');

if (empty($_SESSION['admin'])) {
    http_response_code(403);
    echo json_encode([
        'status' => 'error',
        'success' => false,
        'error' => 'Unauthorized: unauthenticated profile writes are disabled.'
    ]);
    exit;
}

swEnforceWriteSecurity();
http_response_code(410);
echo json_encode([
    'status' => 'error',
    'success' => false,
    'error' => 'Endpoint retired. Use admin.php?api=1 (action=save_candidate).'
]);
