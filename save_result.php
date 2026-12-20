<?php
session_start();
require_once __DIR__ . '/db.php';
swApplyStrictCorsHeaders();
header('Content-Type: application/json');

http_response_code(403);
echo json_encode([
    'status' => 'error',
    'success' => false,
    'error' => 'Forbidden: unauthenticated or client-graded result writes are disabled. Use exam_api.php?action=submit_attempt.'
]);
