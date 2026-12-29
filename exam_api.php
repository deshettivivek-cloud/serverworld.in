<?php
// =====================================================================
// ServerWorld Interactive Examination System - Student Exam API
// Handles secure code verification, server-side timer, autosave, and grading
// =====================================================================

if (session_status() === PHP_SESSION_NONE) {
    @session_start();
}

header('Content-Type: application/json; charset=utf-8');

require_once __DIR__ . '/db.php';
swApplyStrictCorsHeaders();

if (isset($_SERVER['REQUEST_METHOD']) && $_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
    exit(0);
}

$rawInput = file_get_contents('php://input');
$input = json_decode($rawInput, true);
if (!$input) {
    $input = $_POST;
}

$action = trim($_GET['action'] ?? $input['action'] ?? '');
$clientIp = $_SERVER['REMOTE_ADDR'] ?? '127.0.0.1';

if ($action === 'csrf_token') {
    echo json_encode(['success' => true, 'csrf_token' => swEnsureCsrfToken()]);
    exit;
}

$swStateChangingActions = [
    'student_login', 'student_logout', 'save_verification_photo',
    'verify_code', 'start_attempt', 'heartbeat', 'log_focus_event', 'save_response', 'submit_attempt'
];
if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'POST' || in_array($action, $swStateChangingActions, true)) {
    swEnforceWriteSecurity($input);
}

function swValidateAttemptOwnershipForSession(string $token, array $input = []): array {
    $sessionRoll = trim((string)($_SESSION['candidate_roll'] ?? $_SESSION['student_roll'] ?? ''));
    $sessionExamId = intval($_SESSION['candidate_exam_id'] ?? 0);
    if ($sessionRoll === '' || $sessionExamId <= 0) {
        http_response_code(401);
        echo json_encode(['success' => false, 'error' => 'Authenticated candidate exam session required.']);
        exit;
    }
    $attempt = ExamDB::getAttemptByToken($token);
    if (!is_array($attempt)) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Attempt session not found.']);
        exit;
    }
    $attRoll = trim((string)($attempt['roll'] ?? ''));
    $attExamId = intval($attempt['examId'] ?? 0);
    if ($attRoll === '' || strcasecmp($attRoll, $sessionRoll) !== 0 || $attExamId !== $sessionExamId) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Attempt does not belong to the authenticated candidate or exam session.']);
        exit;
    }
    $reqExamId = intval($input['examId'] ?? $_GET['exam_id'] ?? 0);
    if ($reqExamId > 0 && $reqExamId !== $sessionExamId) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Requested exam ID does not match active candidate session.']);
        exit;
    }
    return $attempt;
}

// ---------------------------------------------------------------------
// 0a. STUDENT LOGIN (SERVER-SIDE AUTH WITHOUT EXPOSING profiles.json)
// ---------------------------------------------------------------------
if ($action === 'student_login') {
    $u = trim($input['username'] ?? $input['roll'] ?? '');
    $p = trim($input['password'] ?? '');
    if ($u === '' || $p === '') {
        echo json_encode(['success' => false, 'error' => 'Please enter both your Roll Number and Password.']);
        exit;
    }
    $profilesFile = __DIR__ . '/profiles.json';
    $matched = null;
    if (file_exists($profilesFile)) {
        $list = json_decode(@file_get_contents($profilesFile), true) ?: [];
        foreach ($list as $pr) {
            $prUser = trim($pr['username'] ?? '');
            $prRoll = trim($pr['roll'] ?? '');
            if ((strcasecmp($prUser, $u) === 0 || strcasecmp($prRoll, $u) === 0)) {
                $storedPass = (string)($pr['password'] ?? '');
                if ($storedPass !== '' && (hash_equals($storedPass, $p) || password_verify($p, $storedPass))) {
                    $matched = $pr;
                    unset($matched['password']);
                    break;
                }
            }
        }
    }
    if ($matched) {
        unset($_SESSION['candidate_roll'], $_SESSION['student_roll'], $_SESSION['candidate_exam_id']);
        if (PHP_SAPI !== 'cli' && !headers_sent()) {
            @session_regenerate_id(true);
        }
        $_SESSION['candidate_roll'] = trim((string)($matched['roll'] ?? $matched['username'] ?? $u));
        echo json_encode(['success' => true, 'profile' => $matched]);
    } else {
        echo json_encode(['success' => false, 'error' => 'Invalid Roll Number or Password. Only administrator-registered candidates are authorized.']);
    }
    exit;
}

// ---------------------------------------------------------------------
// 0a-2. STUDENT LOGOUT (CLEAR CANDIDATE SESSION WITHOUT TOUCHING ADMIN)
// ---------------------------------------------------------------------
if ($action === 'student_logout') {
    unset($_SESSION['candidate_roll'], $_SESSION['student_roll'], $_SESSION['candidate_exam_id']);
    if (empty($_SESSION['admin'])) {
        $_SESSION = [];
        if (PHP_SAPI !== 'cli' && !headers_sent() && ini_get('session.use_cookies')) {
            $params = session_get_cookie_params();
            @setcookie(
                session_name(),
                '',
                time() - 42000,
                $params['path'] ?? '/',
                $params['domain'] ?? '',
                !empty($params['secure']),
                !empty($params['httponly'])
            );
        }
        @session_destroy();
    } else {
        if (PHP_SAPI !== 'cli' && !headers_sent()) {
            @session_regenerate_id(true);
        }
    }
    echo json_encode(['success' => true]);
    exit;
}

// ---------------------------------------------------------------------
// 0b. LIST SANITIZED EXAMS FOR CANDIDATE PORTAL (NO ANSWER KEYS)
// ---------------------------------------------------------------------
if ($action === 'list_exams') {
    $allExams = ExamDB::getAllExams();
    $sessionRoll = trim((string)($_SESSION['candidate_roll'] ?? $_SESSION['student_roll'] ?? ''));
    $safeExams = [];
    foreach ($allExams as $ex) {
        if (($ex['status'] ?? 'LIVE') !== 'LIVE') continue;
        $safeExam = $ex;
        unset($safeExam['file'], $safeExam['paperFile']);
        if (isset($safeExam['questions']) && is_array($safeExam['questions'])) {
            foreach ($safeExam['questions'] as &$q) {
                unset($q['ans'], $q['answer'], $q['correctAnswer'], $q['correct_text'], $q['correctText'], $q['accepted_answers'], $q['acceptedAnswers'], $q['explanation']);
            }
            unset($q);
        }
        if ($sessionRoll !== '') {
            $acc = ExamDB::getCandidateExamAccommodation($sessionRoll, $ex['id']);
            $safeExam['baseDuration'] = intval($ex['duration'] ?? 15);
            $safeExam['extraMinutes'] = intval($acc['extraMinutes'] ?? 0);
            $safeExam['scribeEnabled'] = !empty($acc['scribeEnabled']);
        }
        $safeExams[] = $safeExam;
    }
    echo json_encode(['success' => true, 'exams' => $safeExams]);
    exit;
}

// ---------------------------------------------------------------------
// 0c. LIST STUDENT'S OWN SUBMITTED RESULTS (WITH SOLUTIONS IF RELEASED)
// ---------------------------------------------------------------------
if ($action === 'list_results') {
    $roll = trim($input['roll'] ?? $_GET['roll'] ?? '');
    if ($roll === '') {
        echo json_encode(['success' => false, 'error' => 'Roll number required.']);
        exit;
    }
    $allResults = ExamDB::getAllResults();
    $myResults = [];
    foreach ($allResults as $r) {
        if (strcasecmp(trim($r['roll'] ?? ''), $roll) === 0) {
            if (($r['result_visibility'] ?? 'immediate') === 'hidden') {
                $r['solutions'] = [];
            }
            $myResults[] = $r;
        }
    }
    echo json_encode(['success' => true, 'results' => $myResults]);
    exit;
}

// ---------------------------------------------------------------------
// 0. SAVE STUDENT PRE-EXAM VERIFICATION PHOTO
// ---------------------------------------------------------------------
if ($action === 'save_verification_photo') {
    $roll = trim($input['roll'] ?? '');
    $photo = $input['photo'] ?? '';
    if (!empty($roll) && !empty($photo)) {
        $profilesFile = __DIR__ . '/profiles.json';
        if (file_exists($profilesFile)) {
            $profiles = json_decode(file_get_contents($profilesFile), true);
            if (is_array($profiles)) {
                $saved = false;
                foreach ($profiles as &$p) {
                    if (strcasecmp(trim($p['roll'] ?? $p['username'] ?? ''), $roll) === 0) {
                        $p['photo'] = $photo;
                        $p['verified_at'] = date('Y-m-d H:i:s');
                        $saved = true;
                        break;
                    }
                }
                unset($p);
                if ($saved) {
                    file_put_contents($profilesFile, json_encode($profiles, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE));
                }
            }
        }
        echo json_encode(['success' => true, 'saved' => true]);
        exit;
    }
    echo json_encode(['success' => false, 'error' => 'Roll and photo required.']);
    exit;
}

// ---------------------------------------------------------------------
// 1. VERIFY EXAM ACCESS CODE
// ---------------------------------------------------------------------
if ($action === 'verify_code') {
    $code = strtoupper(trim($input['code'] ?? ''));
    $roll = trim($input['roll'] ?? '');
    if (empty($code)) {
        echo json_encode(['success' => false, 'error' => 'Please enter an examination access code.']);
        exit;
    }

    $exam = ExamDB::getExamByCode($code);
    if (!$exam) {
        echo json_encode(['success' => false, 'error' => "Invalid Access Code: '{$code}'. Please check with your instructor."]);
        exit;
    }

    if (($exam['status'] ?? 'LIVE') !== 'LIVE') {
        echo json_encode(['success' => false, 'error' => "This examination is currently not active (Status: {$exam['status']})."]);
        exit;
    }

    // Check if student has already submitted this Live Test
    $testType = $exam['testType'] ?? 'live';
    $isSingleAttempt = ($testType === 'live') || !empty($exam['single_attempt']);

    if ($isSingleAttempt && !empty($roll)) {
        $results = ExamDB::getAllResults();
        foreach ($results as $r) {
            if (intval($r['examId'] ?? 0) === intval($exam['id']) && strtolower(trim($r['roll'] ?? '')) === strtolower($roll)) {
                $safeExam = $exam;
                unset($safeExam['file'], $safeExam['questions']);
                echo json_encode([
                    'success' => false,
                    'alreadySubmitted' => true,
                    'exam' => $safeExam,
                    'result' => $r,
                    'error' => "Access denied: You have already completed and submitted this Live Examination. Multiple attempts are strictly prohibited."
                ]);
                exit;
            }
        }
    }

    $qCount = isset($exam['questions']) ? count($exam['questions']) : intval($exam['qCount'] ?? 0);

    echo json_encode([
        'success' => true,
        'exam' => [
            'id' => $exam['id'],
            'title' => $exam['title'],
            'category' => $exam['category'] ?? 'General',
            'testType' => $exam['testType'] ?? 'live',
            'duration' => intval($exam['duration'] ?? 15),
            'maxMarks' => floatval($exam['maxMarks'] ?? $qCount),
            'totalQuestions' => $qCount,
            'certificateThreshold' => intval($exam['certificateThreshold'] ?? 85),
            'paperFile' => null,
            'paperType' => $exam['paperType'] ?? 'interactive'
        ]
    ]);
    exit;
}

// ---------------------------------------------------------------------
// 2. START EXAMINATION ATTEMPT (SERVER-SIDE TIMER INITIALIZATION)
// ---------------------------------------------------------------------
if ($action === 'start_attempt') {
    $sessionRoll = trim((string)($_SESSION['candidate_roll'] ?? $_SESSION['student_roll'] ?? ''));
    if ($sessionRoll === '') {
        http_response_code(401);
        echo json_encode(['success' => false, 'error' => 'Candidate authentication required before starting an examination.']);
        exit;
    }

    $code = strtoupper(trim($input['code'] ?? ''));
    $examId = intval($input['examId'] ?? 0);
    $name = trim($input['name'] ?? 'Candidate');
    $postedRoll = trim((string)($input['roll'] ?? ''));
    if ($postedRoll !== '' && strcasecmp($postedRoll, $sessionRoll) !== 0) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Requested roll number does not match the authenticated candidate session.']);
        exit;
    }
    $roll = $sessionRoll;

    $exam = null;
    if ($examId > 0) {
        $exam = ExamDB::getExamById($examId);
    }
    if (!$exam && !empty($code)) {
        $exam = ExamDB::getExamByCode($code);
    }

    if (!$exam) {
        echo json_encode(['success' => false, 'error' => 'Examination not found.']);
        exit;
    }

    // Check paperType: ONLY tests with structured questions and answers can be started as interactive exams!
    $paperType = $exam['paperType'] ?? 'interactive';
    $qCount = isset($exam['questions']) ? count($exam['questions']) : intval($exam['qCount'] ?? 0);
    if ($paperType === 'document' || $qCount === 0) {
        echo json_encode(['success' => false, 'error' => 'This assessment is a reference document only. Interactive exams require structured questions with choices and answers.']);
        exit;
    }

    // Test Type enforcement: Live Tests require access code; Mock Tests are open!
    $testType = $exam['testType'] ?? 'live';
    if ($testType === 'live') {
        $requiredCode = strtoupper(trim($exam['accessCode'] ?? ''));
        if (empty($code) || $code !== $requiredCode) {
            echo json_encode(['success' => false, 'error' => 'This Live Test requires a valid access code from your instructor to begin.']);
            exit;
        }
    }

    // Single attempt rule check: LIVE tests and single_attempt exams are strictly ONE attempt per student!
    $isSingleAttempt = ($testType === 'live') || !empty($exam['single_attempt']);

    if ($isSingleAttempt) {
        $results = ExamDB::getAllResults();
        foreach ($results as $r) {
            if (intval($r['examId'] ?? 0) === intval($exam['id']) && strtolower(trim($r['roll'] ?? '')) === strtolower($roll)) {
                $subDate = $r['timestamp'] ?? $r['date'] ?? '';
                echo json_encode([
                    'success' => false,
                    'alreadySubmitted' => true,
                    'error' => "You have already completed and submitted this Live Examination" . ($subDate ? " on {$subDate}" : "") . ". Multiple attempts are strictly prohibited."
                ]);
                exit;
            }
        }

        // Also check attempts table for any SUBMITTED attempt
        $attempts = ExamDB::getAllAttempts();
        foreach ($attempts as $att) {
            if (intval($att['examId'] ?? 0) === intval($exam['id']) && strtolower(trim($att['roll'] ?? '')) === strtolower($roll) && ($att['status'] ?? '') === 'SUBMITTED') {
                echo json_encode([
                    'success' => false,
                    'alreadySubmitted' => true,
                    'error' => "You have already completed and submitted this Live Examination. Multiple attempts are strictly prohibited."
                ]);
                exit;
            }
        }
    }

    // Check if an existing IN_PROGRESS attempt exists for this session/candidate to resume
    $existingAttempts = ExamDB::getAllAttempts();
    $resumeToken = null;
    $lockedAttempt = false;
    foreach ($existingAttempts as $att) {
        if (intval($att['examId']) === intval($exam['id']) && strtolower(trim($att['roll'])) === strtolower($roll) && ($att['status'] ?? '') === 'IN_PROGRESS') {
            $tmpAtt = $att;
            $syncCheck = ExamDB::syncAttemptActivity($tmpAtt, false, 0);
            if (!empty($syncCheck['locked'])) {
                $lockedAttempt = true;
                $resumeToken = $att['token'];
                break;
            }
            if (!empty($syncCheck['expired'])) {
                ExamDB::recordHeartbeat($att['token']);
                if ($isSingleAttempt) {
                    http_response_code(403);
                    echo json_encode([
                        'success' => false,
                        'expired' => true,
                        'error' => 'Your examination time has expired. Multiple attempts are prohibited.'
                    ]);
                    exit;
                }
                continue;
            }
            if (!$syncCheck['expired'] && $syncCheck['remainingSeconds'] > 0) {
                $resumeToken = $att['token'];
                break;
            }
        }
    }

    if ($resumeToken) {
        $hbOrSync = ExamDB::recordHeartbeat($resumeToken);
        if (!empty($hbOrSync['lockedRecovery']) || $lockedAttempt) {
            http_response_code(403);
            echo json_encode([
                'success' => false,
                'lockedRecovery' => true,
                'pauseState' => 'LOCKED_RECOVERY',
                'error' => $hbOrSync['error'] ?? 'Attempt is locked for administrator recovery approval.'
            ]);
            exit;
        }
        $att = ExamDB::getAttemptByToken($resumeToken);
        $remaining = intval($hbOrSync['remainingSeconds'] ?? 0);

        $prevRoll = trim((string)($_SESSION['candidate_roll'] ?? ''));
        $prevExam = intval($_SESSION['candidate_exam_id'] ?? 0);
        if ($prevExam !== intval($exam['id']) || strcasecmp($prevRoll, $roll) !== 0) {
            if (PHP_SAPI !== 'cli' && !headers_sent()) {
                @session_regenerate_id(true);
            }
        }
        $_SESSION['candidate_roll'] = $roll;
        $_SESSION['candidate_exam_id'] = intval($exam['id']);
        $resumedExtraMins = intval($att['extraMinutes'] ?? 0);
        $resumedBaseMins = intval($att['baseDurationMinutes'] ?? ($exam['duration'] ?? 15));
        echo json_encode([
            'success' => true,
            'token' => $resumeToken,
            'attemptId' => $att['id'],
            'resumed' => true,
            'remainingSeconds' => $remaining,
            'pauseState' => $att['pauseState'] ?? 'ACTIVE',
            'pauseCount' => intval($att['pauseCount'] ?? 0),
            'maxPauses' => ExamDB::MAX_PAUSES_PER_ATTEMPT,
            'pausedSecondsTotal' => intval($att['pausedSecondsTotal'] ?? 0),
            'maxPausedSeconds' => ExamDB::MAX_PAUSED_SECONDS,
            'extraMinutes' => $resumedExtraMins,
            'baseDuration' => $resumedBaseMins,
            'scribeEnabled' => !empty($att['scribeEnabled']),
            'exam' => [
                'id' => $exam['id'],
                'title' => $exam['title'],
                'category' => $exam['category'] ?? 'General',
                'duration' => $resumedBaseMins + $resumedExtraMins,
                'baseDuration' => $resumedBaseMins,
                'extraMinutes' => $resumedExtraMins,
                'totalQuestions' => count($exam['questions'] ?? []),
                'maxMarks' => $exam['maxMarks'] ?? count($exam['questions'] ?? []),
                'certificateThreshold' => $exam['certificateThreshold'] ?? 85,
                'questions' => array_map(function($q, $idx) {
                    $qt = strtoupper(trim((string)($q['questionType'] ?? '')));
                    $isBlank = ($q['type'] ?? '') === 'blank' || $qt === 'FILL_IN_THE_BLANK' || ($q['topic'] ?? '') === 'Fill in the Blanks' || strpos($q['q'] ?? '', '__________') !== false;
                    return [
                        'num' => $idx + 1,
                        'q' => $q['q'] ?? '',
                        'opts' => $isBlank ? [] : ($q['opts'] ?? []),
                        'marks' => floatval($q['marks'] ?? 1.0),
                        'topic' => $q['topic'] ?? '',
                        'passage' => $q['passage'] ?? null,
                        'image' => $q['image'] ?? null,
                        'optionImages' => $q['optionImages'] ?? null,
                        'table' => $q['table'] ?? null,
                        'content_blocks' => $q['content_blocks'] ?? null,
                        'options_structured' => $q['options_structured'] ?? null,
                        'type' => $isBlank ? 'blank' : 'mcq'
                        // NOTE: Correct answer, correct_text, and original paperFile strictly omitted!
                    ];
                }, $exam['questions'] ?? [], array_keys($exam['questions'] ?? []))
            ],
            'responses' => $att['responses'] ?? [],
            'tabSwitchCount' => intval($att['tabSwitchCount'] ?? 0),
            'fullscreenExitCount' => intval($att['fullscreenExitCount'] ?? 0),
            'focusEvents' => $att['focusEvents'] ?? []
        ]);
        exit;
    }

    $res = ExamDB::createAttempt($exam['id'], $name, $roll, $code, $clientIp);
    if (!empty($res['success'])) {
        $prevRoll = trim((string)($_SESSION['candidate_roll'] ?? ''));
        $prevExam = intval($_SESSION['candidate_exam_id'] ?? 0);
        if ($prevExam !== intval($exam['id']) || strcasecmp($prevRoll, $roll) !== 0) {
            if (PHP_SAPI !== 'cli' && !headers_sent()) {
                @session_regenerate_id(true);
            }
        }
        $_SESSION['candidate_roll'] = $roll;
        $_SESSION['candidate_exam_id'] = intval($exam['id']);
    }
    echo json_encode($res);
    exit;
}

// ---------------------------------------------------------------------
// 3. GET ATTEMPT (SERVER-SIDE TIMER & STATE RESTORATION ON REFRESH)
// ---------------------------------------------------------------------
if ($action === 'get_attempt') {
    $token = trim($input['token'] ?? $_GET['token'] ?? '');
    if (empty($token)) {
        echo json_encode(['success' => false, 'error' => 'Attempt token required.']);
        exit;
    }

    $attempt = ExamDB::getAttemptByToken($token);
    if (!$attempt) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Attempt session not found.']);
        exit;
    }

    $attRoll = trim((string)($attempt['roll'] ?? ''));
    $attExamId = intval($attempt['examId'] ?? 0);
    $reqExamId = intval($input['examId'] ?? $_GET['exam_id'] ?? 0);
    if ($reqExamId > 0 && $reqExamId !== $attExamId) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Attempt token does not match the requested exam.']);
        exit;
    }

    $sessionRoll = trim((string)($_SESSION['candidate_roll'] ?? $_SESSION['student_roll'] ?? ''));
    if ($sessionRoll === '') {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Candidate authentication required to bind exam attempt session.']);
        exit;
    }
    if ($attRoll === '' || strcasecmp($attRoll, $sessionRoll) !== 0) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Attempt token does not belong to the authenticated candidate.']);
        exit;
    }

    $examRecord = ExamDB::getExamById($attExamId);
    if (!$examRecord) {
        http_response_code(403);
        echo json_encode(['success' => false, 'error' => 'Associated exam record not found.']);
        exit;
    }

    if (intval($_SESSION['candidate_exam_id'] ?? 0) !== $attExamId) {
        if (PHP_SAPI !== 'cli' && !headers_sent()) {
            @session_regenerate_id(true);
        }
    }
    $_SESSION['candidate_roll'] = $attRoll;
    $_SESSION['candidate_exam_id'] = $attExamId;

    $status = $attempt['status'];
    $remaining = 0;
    $pauseState = $attempt['pauseState'] ?? 'ACTIVE';
    $pauseCount = intval($attempt['pauseCount'] ?? 0);
    $pausedSecondsTotal = intval($attempt['pausedSecondsTotal'] ?? 0);

    if ($status === 'IN_PROGRESS') {
        $hbSync = ExamDB::recordHeartbeat($token);
        if (!empty($hbSync['expired'])) {
            $status = 'EXPIRED';
            $remaining = 0;
        } elseif (!empty($hbSync['lockedRecovery'])) {
            $pauseState = 'LOCKED_RECOVERY';
            $remaining = intval($hbSync['remainingSeconds'] ?? 0);
            $pauseCount = intval($hbSync['pauseCount'] ?? $pauseCount);
            $pausedSecondsTotal = intval($hbSync['pausedSecondsTotal'] ?? $pausedSecondsTotal);
        } else {
            $remaining = intval($hbSync['remainingSeconds'] ?? 0);
            $pauseState = $hbSync['pauseState'] ?? $pauseState;
            $pauseCount = intval($hbSync['pauseCount'] ?? $pauseCount);
            $pausedSecondsTotal = intval($hbSync['pausedSecondsTotal'] ?? $pausedSecondsTotal);
        }
    }

    echo json_encode([
        'success' => true,
        'status' => $status,
        'remainingSeconds' => $remaining,
        'pauseState' => $pauseState,
        'pauseCount' => $pauseCount,
        'maxPauses' => ExamDB::MAX_PAUSES_PER_ATTEMPT,
        'pausedSecondsTotal' => $pausedSecondsTotal,
        'maxPausedSeconds' => ExamDB::MAX_PAUSED_SECONDS,
        'responses' => $attempt['responses'] ?? [],
        'tabSwitchCount' => intval($attempt['tabSwitchCount'] ?? 0),
        'fullscreenExitCount' => intval($attempt['fullscreenExitCount'] ?? 0),
        'focusEvents' => $attempt['focusEvents'] ?? [],
        'studentName' => $attempt['name'],
        'studentRoll' => $attempt['roll']
    ]);
    exit;
}

// ---------------------------------------------------------------------
// 3b. HEARTBEAT (SERVER-AUTHORITATIVE TIMER & DISCONNECT PAUSE CHECK)
// ---------------------------------------------------------------------
if ($action === 'heartbeat') {
    $token = trim($input['token'] ?? '');
    if (empty($token)) {
        http_response_code(400);
        echo json_encode(['success' => false, 'error' => 'Attempt token required.']);
        exit;
    }
    swValidateAttemptOwnershipForSession($token, $input);

    $res = ExamDB::recordHeartbeat($token);
    if (!empty($res['alreadySubmitted'])) {
        http_response_code(409);
        echo json_encode(array_merge(['success' => false], $res));
        exit;
    }
    if (!empty($res['lockedRecovery']) || !empty($res['expired']) || empty($res['success'])) {
        http_response_code(403);
        echo json_encode(array_merge(['success' => false], $res));
        exit;
    }
    echo json_encode($res);
    exit;
}

// ---------------------------------------------------------------------
// 3c. GET RESUMABLE ATTEMPT (CRASH / RESTART RECOVERY BY SESSION)
// ---------------------------------------------------------------------
if ($action === 'get_resumable_attempt') {
    $sessionRoll = trim((string)($_SESSION['candidate_roll'] ?? $_SESSION['student_roll'] ?? ''));
    if ($sessionRoll === '') {
        http_response_code(401);
        echo json_encode(['success' => false, 'error' => 'Candidate authentication required.']);
        exit;
    }
    $reqExamId = intval($input['examId'] ?? $_GET['exam_id'] ?? 0);
    $allAttempts = ExamDB::getAllAttempts();
    $candidateAttempt = null;
    for ($i = count($allAttempts) - 1; $i >= 0; $i--) {
        $att = $allAttempts[$i];
        if (strtolower(trim((string)($att['roll'] ?? ''))) !== strtolower($sessionRoll)) continue;
        if ($reqExamId > 0 && intval($att['examId'] ?? 0) !== $reqExamId) continue;
        if (($att['status'] ?? '') === 'IN_PROGRESS') {
            $candidateAttempt = $att;
            break;
        }
    }
    if (!$candidateAttempt) {
        echo json_encode(['success' => true, 'hasAttempt' => false]);
        exit;
    }

    $hbSync = ExamDB::recordHeartbeat($candidateAttempt['token']);
    $attExamId = intval($candidateAttempt['examId'] ?? 0);
    if (!empty($hbSync['expired'])) {
        echo json_encode([
            'success' => true,
            'hasAttempt' => false,
            'expired' => true,
            'examId' => $attExamId,
            'examTitle' => $candidateAttempt['examTitle'] ?? ''
        ]);
        exit;
    }

    if (intval($_SESSION['candidate_exam_id'] ?? 0) !== $attExamId) {
        if (PHP_SAPI !== 'cli' && !headers_sent()) {
            @session_regenerate_id(true);
        }
    }
    $_SESSION['candidate_roll'] = $sessionRoll;
    $_SESSION['candidate_exam_id'] = $attExamId;

    if (!empty($hbSync['lockedRecovery'])) {
        echo json_encode([
            'success' => true,
            'hasAttempt' => true,
            'lockedRecovery' => true,
            'pauseState' => 'LOCKED_RECOVERY',
            'token' => $candidateAttempt['token'],
            'examId' => $attExamId,
            'examTitle' => $candidateAttempt['examTitle'] ?? '',
            'remainingSeconds' => intval($hbSync['remainingSeconds'] ?? 0),
            'error' => $hbSync['error'] ?? 'Attempt is locked for administrator recovery approval.'
        ]);
        exit;
    }

    echo json_encode([
        'success' => true,
        'hasAttempt' => true,
        'token' => $candidateAttempt['token'],
        'examId' => $attExamId,
        'examTitle' => $candidateAttempt['examTitle'] ?? '',
        'accessCode' => $candidateAttempt['accessCode'] ?? '',
        'remainingSeconds' => intval($hbSync['remainingSeconds'] ?? 0),
        'pauseState' => $hbSync['pauseState'] ?? 'ACTIVE',
        'pauseCount' => intval($hbSync['pauseCount'] ?? 0),
        'pausedSecondsTotal' => intval($hbSync['pausedSecondsTotal'] ?? 0),
        'studentName' => $candidateAttempt['name'] ?? 'Candidate',
        'studentRoll' => $candidateAttempt['roll'] ?? $sessionRoll
    ]);
    exit;
}

// ---------------------------------------------------------------------
// 4. LOG FOCUS EVENT (FOCUSED EXAM MODE: TAB SWITCH / FULLSCREEN EXIT)
// ---------------------------------------------------------------------
if ($action === 'log_focus_event') {
    $token = trim($input['token'] ?? '');
    $eventType = trim($input['eventType'] ?? 'tab_switch');
    $timestamp = trim($input['timestamp'] ?? date('Y-m-d H:i:s'));
    $details = trim($input['details'] ?? '');

    if (empty($token)) {
        http_response_code(400);
        echo json_encode(['success' => false, 'error' => 'Attempt token required.']);
        exit;
    }
    swValidateAttemptOwnershipForSession($token, $input);

    $res = ExamDB::logFocusEvent($token, $eventType, $timestamp, $details);
    echo json_encode($res);
    exit;
}

// ---------------------------------------------------------------------
// 5. SAVE STUDENT RESPONSE (AUTOSAVE VIA AJAX)
// ---------------------------------------------------------------------
if ($action === 'save_response') {
    $token = trim($input['token'] ?? '');
    $qIndex = intval($input['qIndex'] ?? 0);
    $selectedOption = isset($input['selectedOption']) && $input['selectedOption'] !== '' ? $input['selectedOption'] : null;
    $isMarked = !empty($input['isMarked']);

    if (empty($token)) {
        http_response_code(400);
        echo json_encode(['success' => false, 'error' => 'Attempt token required.']);
        exit;
    }
    swValidateAttemptOwnershipForSession($token, $input);

    $focusData = [
        'tabSwitchCount' => isset($input['tabSwitchCount']) ? intval($input['tabSwitchCount']) : null,
        'fullscreenExitCount' => isset($input['fullscreenExitCount']) ? intval($input['fullscreenExitCount']) : null,
        'focusEvents' => is_array($input['focusEvents'] ?? null) ? $input['focusEvents'] : null
    ];

    $res = ExamDB::saveResponse($token, $qIndex, $selectedOption, $isMarked, $focusData);
    echo json_encode($res);
    exit;
}

// ---------------------------------------------------------------------
// 6. SUBMIT EXAMINATION (SERVER-SIDE EVALUATION & SCORING)
// ---------------------------------------------------------------------
if ($action === 'submit_attempt') {
    $token = trim($input['token'] ?? '');
    if (empty($token)) {
        http_response_code(400);
        echo json_encode(['success' => false, 'error' => 'Attempt token required.']);
        exit;
    }
    swValidateAttemptOwnershipForSession($token, $input);

    $focusData = [
        'tabSwitchCount' => isset($input['tabSwitchCount']) ? intval($input['tabSwitchCount']) : null,
        'fullscreenExitCount' => isset($input['fullscreenExitCount']) ? intval($input['fullscreenExitCount']) : null,
        'focusEvents' => is_array($input['focusEvents'] ?? null) ? $input['focusEvents'] : null
    ];

    $res = ExamDB::submitAttempt($token, $focusData);
    echo json_encode($res);
    exit;
}

// Unknown action
echo json_encode(['success' => false, 'error' => 'Invalid API action.']);
exit;

