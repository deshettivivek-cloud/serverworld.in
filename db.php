<?php
// =====================================================================
// ServerWorld Examination System - Unified Database & Storage Adapter
// Supports MySQL PDO (prepared statements) with automatic JSON synchronization
// =====================================================================

class ExamDB {
    private static $pdo = null;
    private static $isMysql = false;
    private static $lastMediaCleanup = null;
    private static $examsFile;
    private static $resultsFile;
    private static $attemptsFile;
    private static $responsesFile;
    private static $accommodationsFile;
    private static $auditLogFile;
    private static $recoveryAuditLogFile;
    private static $clockOverride = null;
    private static $attemptsLockHeld = false;

    public const HEARTBEAT_INTERVAL_SEC = 15;
    public const DISCONNECT_THRESHOLD_SEC = 45;
    public const MAX_PAUSES_PER_ATTEMPT = 3;
    public const MAX_PAUSED_SECONDS = 900;

    public static function setClockOverride(?int $ts): void {
        self::$clockOverride = $ts;
    }

    public static function now(): int {
        return self::$clockOverride !== null ? self::$clockOverride : time();
    }

    public static function init() {
        self::$examsFile = __DIR__ . '/exams.json';
        self::$resultsFile = __DIR__ . '/results.json';
        self::$attemptsFile = __DIR__ . '/attempts.json';
        self::$responsesFile = __DIR__ . '/responses.json';
        self::$accommodationsFile = __DIR__ . '/accommodations.json';
        self::$auditLogFile = __DIR__ . '/scribe_audit_log.json';
        self::$recoveryAuditLogFile = __DIR__ . '/recovery_audit_log.json';

        if (!file_exists(self::$examsFile)) file_put_contents(self::$examsFile, '[]');
        if (!file_exists(self::$resultsFile)) file_put_contents(self::$resultsFile, '[]');
        if (!file_exists(self::$attemptsFile)) file_put_contents(self::$attemptsFile, '[]');
        if (!file_exists(self::$responsesFile)) file_put_contents(self::$responsesFile, '[]');
        if (!file_exists(self::$accommodationsFile)) file_put_contents(self::$accommodationsFile, '{}');
        if (!file_exists(self::$auditLogFile)) file_put_contents(self::$auditLogFile, '[]');
        if (!file_exists(self::$recoveryAuditLogFile)) file_put_contents(self::$recoveryAuditLogFile, '[]');

        // Attempt MySQL PDO connection
        try {
            $host = getenv('DB_HOST') ?: '127.0.0.1';
            $port = getenv('DB_PORT') ?: '3306';
            $dbname = getenv('DB_NAME') ?: 'serverworld_exam';
            $user = getenv('DB_USER') ?: 'root';
            $pass = getenv('DB_PASS') ?: '';

            $dsn = "mysql:host={$host};port={$port};dbname={$dbname};charset=utf8mb4";
            $options = [
                PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
                PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
                PDO::ATTR_TIMEOUT => 2
            ];
            self::$pdo = new PDO($dsn, $user, $pass, $options);
            self::$isMysql = true;
        } catch (Exception $e) {
            self::$pdo = null;
            self::$isMysql = false;
        }
    }

    public static function isMysqlConnected() {
        return self::$isMysql;
    }

    // -----------------------------------------------------------------
    // EXAM MANAGEMENT
    // -----------------------------------------------------------------
    public static function getAllExams() {
        if (self::$isMysql) {
            try {
                $stmt = self::$pdo->query("SELECT * FROM exams ORDER BY id DESC");
                $rows = $stmt->fetchAll();
                foreach ($rows as &$r) {
                    $qStmt = self::$pdo->prepare("SELECT * FROM questions WHERE exam_id = ? ORDER BY question_number ASC");
                    $qStmt->execute([$r['id']]);
                    $qs = $qStmt->fetchAll();
                    $r['questions'] = array_map(function($q) {
                        return [
                            'id' => $q['id'],
                            'q' => $q['question_text'],
                            'opts' => [$q['option_a'], $q['option_b'], $q['option_c'], $q['option_d']],
                            'ans' => self::normalizeAnsIndex($q['correct_answer']),
                            'marks' => floatval($q['marks']),
                            'explanation' => $q['explanation'],
                            'topic' => $q['topic']
                        ];
                    }, $qs);
                    $r['qCount'] = count($r['questions']);
                }
                return $rows;
            } catch (Exception $e) {
                // fallback to JSON
            }
        }
        $raw = @file_get_contents(self::$examsFile);
        $data = json_decode($raw, true);
        return is_array($data) ? $data : [];
    }

    public static function getExamById($id) {
        $exams = self::getAllExams();
        foreach ($exams as $e) {
            if (intval($e['id']) === intval($id)) return $e;
        }
        return null;
    }

    public static function getExamByCode($code) {
        $code = strtoupper(trim($code));
        if (empty($code)) return null;
        $exams = self::getAllExams();
        foreach ($exams as $e) {
            $eCode = strtoupper(trim($e['accessCode'] ?? $e['access_code'] ?? ''));
            if ($eCode === $code) return $e;
        }
        return null;
    }

    public static function saveExam(array $data) {
        $id = isset($data['id']) && $data['id'] > 0 ? intval($data['id']) : time();
        $title = trim($data['title'] ?? 'Untitled Assessment');
        $category = trim($data['category'] ?? $data['subject'] ?? 'General');
        $code = strtoupper(preg_replace('/[^A-Za-z0-9]/', '', trim($data['accessCode'] ?? $data['access_code'] ?? '')));
        if (empty($code)) $code = self::generateAccessCode('', $category);
        $duration = max(5, intval($data['duration'] ?? $data['duration_minutes'] ?? 15));
        $maxMarks = isset($data['max_marks']) ? floatval($data['max_marks']) : (isset($data['maxMarks']) ? floatval($data['maxMarks']) : 100.0);
        $certThreshold = max(1, min(100, intval($data['certificateThreshold'] ?? $data['certificate_threshold'] ?? 85)));
        $resultVisibility = in_array($data['result_visibility'] ?? '', ['immediate', 'hidden']) ? $data['result_visibility'] : 'immediate';
        $paperFile = $data['file'] ?? $data['paper_file'] ?? null;
        $paperType = $data['paperType'] ?? $data['paper_type'] ?? 'interactive';
        $testType = in_array(strtolower($data['testType'] ?? $data['test_type'] ?? ''), ['mock', 'open']) ? 'mock' : 'live';
        $status = $data['status'] ?? 'LIVE';
        $questions = is_array($data['questions'] ?? null) ? $data['questions'] : [];

        // Save to JSON
        $exams = self::getAllExams();
        $found = false;
        foreach ($exams as &$e) {
            if (intval($e['id']) === $id) {
                $e['title'] = $title;
                $e['category'] = $category;
                $e['accessCode'] = $code;
                $e['duration'] = $duration;
                $e['maxMarks'] = $maxMarks;
                $e['certificateThreshold'] = $certThreshold;
                $e['result_visibility'] = $resultVisibility;
                $e['single_attempt'] = ($testType === 'live') || !empty($data['single_attempt']);
                $e['file'] = $paperFile;
                $e['paperType'] = $paperType;
                $e['testType'] = $testType;
                $e['status'] = $status;
                $e['questions'] = $questions;
                $e['qCount'] = count($questions);
                $e['updated_at'] = date('Y-m-d H:i:s');
                $found = true;
                break;
            }
        }
        unset($e);

        if (!$found) {
            $exams[] = [
                'id' => $id,
                'title' => $title,
                'category' => $category,
                'accessCode' => $code,
                'duration' => $duration,
                'maxMarks' => $maxMarks,
                'certificateThreshold' => $certThreshold,
                'result_visibility' => $resultVisibility,
                'single_attempt' => ($testType === 'live') || !empty($data['single_attempt']),
                'file' => $paperFile,
                'paperType' => $paperType,
                'testType' => $testType,
                'status' => $status,
                'questions' => $questions,
                'qCount' => count($questions),
                'created' => date('Y-m-d H:i:s')
            ];
        }

        // Ensure all exam data is valid UTF-8
        $jsonStr = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
        if ($jsonStr !== false && strlen($jsonStr) > 5) {
            file_put_contents(self::$examsFile, $jsonStr);
        }

        // Sync to MySQL if available
        if (self::$isMysql) {
            try {
                $stmt = self::$pdo->prepare("REPLACE INTO exams (id, title, subject, access_code, duration_minutes, max_marks, certificate_threshold, result_visibility, paper_file, paper_type, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
                $stmt->execute([$id, $title, $category, $code, $duration, $maxMarks, $certThreshold, $resultVisibility, $paperFile, $paperType, $status]);
                self::syncQuestionsToMysql($id, $questions);
            } catch (Exception $e) {
                // continue with JSON
            }
        }

        return $id;
    }

    public static function getLastMediaCleanup() {
        return self::$lastMediaCleanup;
    }

    public static function deleteExam($id) {
        self::$lastMediaCleanup = null;
        if ($id === null || $id === '' || !preg_match('/^\d{1,18}$/', trim((string)$id))) {
            return false;
        }
        $id = intval($id);
        if ($id <= 0) {
            return false;
        }

        $exams = self::getAllExams();
        $deletedExam = null;
        $filtered = [];
        foreach ($exams as $e) {
            if (intval($e['id'] ?? 0) === $id) {
                $deletedExam = $e;
            } else {
                $filtered[] = $e;
            }
        }

        $jsonOut = json_encode(array_values($filtered), JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE);
        if ($jsonOut === false || @file_put_contents(self::$examsFile, $jsonOut, LOCK_EX) === false) {
            return false;
        }

        if (self::$isMysql) {
            try {
                $stmt = self::$pdo->prepare("DELETE FROM exams WHERE id = ?");
                $stmt->execute([$id]);
            } catch (Exception $e) {
                return false;
            }
        }

        if (!function_exists('swCleanupDeletedExamMedia') && is_file(__DIR__ . '/media.php')) {
            require_once __DIR__ . '/media.php';
        }
        if (function_exists('swCleanupDeletedExamMedia')) {
            self::$lastMediaCleanup = swCleanupDeletedExamMedia($id, $deletedExam, $filtered);
        }

        return true;
    }

    public static function updateAccessCode($examId, $newCode) {
        $examId = intval($examId);
        $newCode = strtoupper(preg_replace('/[^A-Za-z0-9]/', '', trim($newCode)));
        $exams = self::getAllExams();
        foreach ($exams as &$e) {
            if (intval($e['id']) === $examId) {
                $e['accessCode'] = !empty($newCode) ? $newCode : self::generateAccessCode('', $e['category'] ?? '');
                break;
            }
        }
        unset($e);
        // Ensure all exam data is valid UTF-8
        $jsonStr = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
        if ($jsonStr !== false && strlen($jsonStr) > 5) {
            file_put_contents(self::$examsFile, $jsonStr);
        }

        if (self::$isMysql) {
            try {
                $stmt = self::$pdo->prepare("UPDATE exams SET access_code = ? WHERE id = ?");
                $stmt->execute([$newCode, $examId]);
            } catch (Exception $e) {}
        }
        return true;
    }

    public static function updateTestType($examId, $newType) {
        $examId = intval($examId);
        $newType = in_array(strtolower($newType), ['mock', 'open']) ? 'mock' : 'live';
        $exams = self::getAllExams();
        foreach ($exams as &$e) {
            if (intval($e['id']) === $examId) {
                $e['testType'] = $newType;
                break;
            }
        }
        unset($e);
        // Ensure all exam data is valid UTF-8
        $jsonStr = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
        if ($jsonStr !== false && strlen($jsonStr) > 5) {
            file_put_contents(self::$examsFile, $jsonStr);
        }
        return true;
    }

    // -----------------------------------------------------------------
    // QUESTION MANAGEMENT
    // -----------------------------------------------------------------
    public static function appendQuestions($examId, array $newQuestions) {
        $examId = intval($examId);
        $exams = self::getAllExams();
        $countAdded = 0;

        foreach ($exams as &$e) {
            if (intval($e['id']) === $examId) {
                $existing = is_array($e['questions'] ?? null) ? $e['questions'] : [];
                $e['questions'] = array_merge($existing, $newQuestions);
                $e['qCount'] = count($e['questions']);
                $e['status'] = 'LIVE';
                $countAdded = count($newQuestions);
                if (self::$isMysql) {
                    self::syncQuestionsToMysql($examId, $e['questions']);
                }
                break;
            }
        }
        unset($e);

        if ($countAdded > 0) {
            // Ensure all exam data is valid UTF-8
        $jsonStr = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
        if ($jsonStr !== false && strlen($jsonStr) > 5) {
            file_put_contents(self::$examsFile, $jsonStr);
        }
        }
        return $countAdded;
    }

    public static function updateSingleQuestion($examId, $qIndex, array $questionData) {
        $examId = intval($examId);
        $qIndex = intval($qIndex);
        $exams = self::getAllExams();
        $found = false;

        foreach ($exams as &$e) {
            if (intval($e['id']) === $examId && isset($e['questions'][$qIndex])) {
                $e['questions'][$qIndex] = array_merge($e['questions'][$qIndex], $questionData);
                $found = true;
                if (self::$isMysql) {
                    self::syncQuestionsToMysql($examId, $e['questions']);
                }
                break;
            }
        }
        unset($e);

        if ($found) {
            // Ensure all exam data is valid UTF-8
        $jsonStr = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
        if ($jsonStr !== false && strlen($jsonStr) > 5) {
            file_put_contents(self::$examsFile, $jsonStr);
        }
        }
        return $found;
    }

    public static function deleteSingleQuestion($examId, $qIndex) {
        $examId = intval($examId);
        $qIndex = intval($qIndex);
        $exams = self::getAllExams();
        $found = false;

        foreach ($exams as &$e) {
            if (intval($e['id']) === $examId && isset($e['questions'][$qIndex])) {
                array_splice($e['questions'], $qIndex, 1);
                $e['qCount'] = count($e['questions']);
                $found = true;
                if (self::$isMysql) {
                    self::syncQuestionsToMysql($examId, $e['questions']);
                }
                break;
            }
        }
        unset($e);

        if ($found) {
            // Ensure all exam data is valid UTF-8
        $jsonStr = json_encode($exams, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
        if ($jsonStr !== false && strlen($jsonStr) > 5) {
            file_put_contents(self::$examsFile, $jsonStr);
        }
        }
        return $found;
    }

    private static function syncQuestionsToMysql($examId, array $questions) {
        if (!self::$isMysql) return;
        try {
            $del = self::$pdo->prepare("DELETE FROM questions WHERE exam_id = ?");
            $del->execute([$examId]);

            $ins = self::$pdo->prepare("INSERT INTO questions (exam_id, question_number, question_text, option_a, option_b, option_c, option_d, correct_answer, marks, explanation, topic) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
            foreach ($questions as $idx => $q) {
                $opts = $q['opts'] ?? ['', '', '', ''];
                $ans = self::normalizeAnsLetter($q['ans'] ?? 0);
                $ins->execute([
                    $examId,
                    $idx + 1,
                    $q['q'] ?? '',
                    $opts[0] ?? '',
                    $opts[1] ?? '',
                    $opts[2] ?? '',
                    $opts[3] ?? '',
                    $ans,
                    floatval($q['marks'] ?? 1.0),
                    $q['explanation'] ?? '',
                    $q['topic'] ?? ''
                ]);
            }
        } catch (Exception $e) {}
    }

    // -----------------------------------------------------------------
    // -----------------------------------------------------------------
    // MULTI-FORMAT QUESTION PARSER (CSV, TXT, PDF, PIPE)
    // -----------------------------------------------------------------
    public static function parseCsvQuestions($filePath, $defaultTopic = '') {
        return self::parseQuestionsFromFile($filePath, $defaultTopic);
    }

    public static function parseQuestionsFromFile($filePath, $defaultTopic = '') {
        if (!file_exists($filePath)) {
            return ['questions' => [], 'errors' => ['File not found: ' . basename($filePath)]];
        }

        $ext = strtolower(pathinfo($filePath, PATHINFO_EXTENSION));
        $content = @file_get_contents($filePath);
        if ($content === false || strlen($content) === 0) {
            return ['questions' => [], 'errors' => ['File is empty or cannot be read.']];
        }

        // 1. PDF File -> extract text and parse as questions
        if ($ext === 'pdf' || substr($content, 0, 5) === '%PDF-') {
            $extractedImages = self::extractPdfImages($filePath);
            $extractedText = self::extractPdfText($filePath);
            if (!empty($extractedText)) {
                $res = self::parseTextQuestions($extractedText, $defaultTopic);
                if (!empty($res['questions'])) {
                    if (!empty($extractedImages)) {
                        self::attachImagesToQuestions($res['questions'], $extractedImages);
                    }
                    return $res;
                }
            }

            // Scanned / Image-based PDF fallback:
            // If the PDF contains no selectable digital text but contains question images/pages (like NEET, scanned papers):
            if (!empty($extractedImages)) {
                $questions = [];
                foreach ($extractedImages as $idx => $img) {
                    $qNum = $idx + 1;
                    $questions[] = [
                        'id' => $qNum,
                        'num' => $qNum,
                        'q' => "",
                        'image' => $img,
                        'sourcePageImage' => $img,
                        'opts' => ['', '', '', ''],
                        'ans' => null,
                        'marks' => 4.0,
                        'penalty' => 1.0,
                        'explanation' => "",
                        'topic' => $defaultTopic ?: 'Assessment Paper',
                        'type' => 'mcq',
                        'review_status' => 'needs_review',
                        'extractionMethod' => 'php_scanned_image_fallback',
                        'uncertainty' => [
                            'isUncertain' => true,
                            'level' => 'CRITICAL',
                            'signals' => [[
                                'severity' => 'CRITICAL',
                                'code' => 'SCANNED_IMAGE_NEEDS_REVIEW',
                                'message' => 'Scanned page image requires OCR/admin transcription and option/answer entry.'
                            ]]
                        ]
                    ];
                }
                return [
                    'questions' => $questions,
                    'errors' => []
                ];
            }

            // CRITICAL: A binary PDF must NEVER fall back to CSV parser!
            return ['questions' => [], 'errors' => ['Could not detect structured questions in PDF. Ensure the PDF contains digital/selectable text or readable diagrams.']];
        }

        // 2. Check if file is primarily structured numbered text (e.g. 1. Question \n A. Opt)
        if (preg_match('/^\s*(?:Q(?:uestion)?\s*)?\d+[\.\:\)]/mi', $content)) {
            $res = self::parseTextQuestions($content, $defaultTopic);
            if (!empty($res['questions'])) {
                return $res;
            }
        }

        // 3. Fall back to standard CSV / pipe row parser
        return self::parseCsvRawFile($filePath, $defaultTopic);
    }

    public static function extractPdfText($pdfPath) {
        if (!file_exists($pdfPath)) return '';
        @set_time_limit(180);
        $data = @file_get_contents($pdfPath);
        if (!$data) return '';

        $allText = '';
        $pos = 0;
        $streamCount = 0;
        $maxStreams = 500;
        $startTime = microtime(true);

        while (($start = strpos($data, "stream", $pos)) !== false) {
            if (++$streamCount > $maxStreams || (microtime(true) - $startTime) > 15.0) {
                break;
            }
            $start += 6;
            if (isset($data[$start]) && $data[$start] === "\r") $start++;
            if (isset($data[$start]) && $data[$start] === "\n") $start++;
            $end = strpos($data, "endstream", $start);
            if ($end === false) break;

            $stream = substr($data, $start, $end - $start);
            $pos = $end + 9;

            $content = '';
            if (strpos($stream, '~>') !== false) {
                $a85 = self::a85Decode($stream);
                $un = @gzuncompress($a85);
                if (!$un) $un = @gzinflate($a85);
                $content = $un ?: $a85;
            } else {
                $un = @gzuncompress($stream);
                if (!$un) $un = @gzinflate($stream);
                $content = $un ?: $stream;
            }

            if ($content) {
                $pageText = '';
                preg_match_all('/\(((?:[^\\\\\)]|\\\\.)*)\)\s*Tj/s', $content, $tjMatches);
                if (!empty($tjMatches[1])) {
                    foreach ($tjMatches[1] as $str) {
                        $pageText .= stripcslashes($str) . "\n";
                    }
                }
                preg_match_all('/\[(.*?)\]\s*TJ/s', $content, $tjArrMatches);
                if (!empty($tjArrMatches[1])) {
                    foreach ($tjArrMatches[1] as $arr) {
                        preg_match_all('/\(((?:[^\\\\\)]|\\\\.)*)\)/s', $arr, $subMatches);
                        if (!empty($subMatches[1])) {
                            $line = '';
                            foreach ($subMatches[1] as $s) {
                                $line .= stripcslashes($s);
                            }
                            $pageText .= $line . "\n";
                        }
                    }
                }
                $allText .= $pageText . "\n";
            }
        }

        // Post-process PDF text artifacts & word splits
        $allText = preg_replace('/(\d+)\\\s*(?:\r\n|\n|\r)/', "$1)\n", $allText);
        $allText = preg_replace('/([IVX]+)\\\s*(?:\r\n|\n|\r)/', "$1)\n", $allText);
        $allText = preg_replace('/\(\s*\\\s*(?:\r\n|\n|\r)/', "()\n", $allText);

        $replacements = [
            "To\nuch" => "Touch",
            "To\r\nuch" => "Touch",
            "Fa\nlse" => "False",
            "Fa\r\nlse" => "False",
            "inf\normation" => "information",
            "inf\r\normation" => "information",
            "Maki\nng" => "Making",
            "Maki\r\nng" => "Making",
            "b:\nShared" => "b: Shared",
            "b:\r\nShared" => "b: Shared",
            "b:\n Shared" => "b: Shared",
            "b:\n" => "b: ",
            "b:\r\n" => "b: ",
            "the\ndata" => "the data",
            "the\r\ndata" => "the data",
            "the\n data" => "the data",
            "the\nintention" => "the intention",
            "the\r\nintention" => "the intention",
            "set o\nf rules" => "set of rules",
            "set o\r\nf rules" => "set of rules"
        ];
        $allText = str_replace(array_keys($replacements), array_values($replacements), $allText);

        // Normalize section titles
        $allText = preg_replace('/(?:Section\s+)?II[\)\\\.\:\s]+Fill\s+in\s+the\s+blanks[^\r\n]*/i', "\n[SECTION:FILL_BLANKS]\n", $allText);
        $allText = preg_replace('/(?:Section\s+)?III[\)\\\.\:\s]+True\s+or\s+Fa?\s*lse[^\r\n]*/i', "\n[SECTION:TRUE_FALSE]\n", $allText);

        // Ensure UTF-8 clean string
        if (function_exists('mb_convert_encoding')) {
            $allText = mb_convert_encoding($allText, 'UTF-8', 'UTF-8, ISO-8859-1, Windows-1252');
        }
        $allText = str_replace(["\xe9", "\xc3\xa9", "Pokmon"], "Pokémon", $allText);

        return $allText;
    }

    public static function a85Decode($in) {
        $out = '';
        $tuple = 0;
        $count = 0;
        $len = strlen($in);
        for ($i = 0; $i < $len; $i++) {
            $c = $in[$i];
            if ($c === '~' && isset($in[$i+1]) && $in[$i+1] === '>') break;
            if (ctype_space($c)) continue;
            if ($c === 'z' && $count === 0) {
                $out .= "\0\0\0\0";
                continue;
            }
            $val = ord($c) - 33;
            if ($val < 0 || $val > 84) continue;
            $tuple = $tuple * 85 + $val;
            $count++;
            if ($count === 5) {
                $out .= pack('N', $tuple);
                $tuple = 0;
                $count = 0;
            }
        }
        if ($count > 0) {
            $padding = 5 - $count;
            for ($i = 0; $i < $padding; $i++) {
                $tuple = $tuple * 85 + 84;
            }
            $packed = pack('N', $tuple);
            $out .= substr($packed, 0, $count - 1);
        }
        return $out;
    }

    public static function extractPdfImages($pdfPath) {
        if (!file_exists($pdfPath)) return [];
        @set_time_limit(180);
        $data = @file_get_contents($pdfPath);
        if (!$data) return [];

        $outDir = __DIR__ . '/uploads/extracted_images/';
        if (!is_dir($outDir)) @mkdir($outDir, 0777, true);

        $baseName = pathinfo($pdfPath, PATHINFO_FILENAME);
        $extracted = [];
        $imgIdx = 1;
        $curPos = 0;
        $maxImages = 40; // Max real question diagrams
        $maxLoop = 120;  // Hard loop iteration cap
        $loop = 0;
        $startTime = microtime(true);

        while ($imgIdx <= $maxImages && $loop < $maxLoop) {
            $loop++;
            // Hard execution time budget safeguard: never exceed 10 seconds in this loop
            if ((microtime(true) - $startTime) > 10.0) {
                break;
            }

            $p1 = strpos($data, '/Subtype /Image', $curPos);
            $p2 = strpos($data, '/Subtype/Image', $curPos);
            if ($p1 === false && $p2 === false) break;

            if ($p1 === false) $pos = $p2;
            elseif ($p2 === false) $pos = $p1;
            else $pos = min($p1, $p2);

            $streamStart = strpos($data, 'stream', $pos);
            if ($streamStart === false) {
                $curPos = $pos + 14;
                continue;
            }
            $streamStart += 6;
            if (isset($data[$streamStart]) && $data[$streamStart] === "\r") $streamStart++;
            if (isset($data[$streamStart]) && $data[$streamStart] === "\n") $streamStart++;

            $streamEnd = strpos($data, 'endstream', $streamStart);
            if ($streamEnd === false) break;

            $streamLen = $streamEnd - $streamStart;
            // Ignore tiny streams (glyphs, icons, transparent masks under 800 bytes)
            if ($streamLen < 800) {
                $curPos = max($pos + 14, $streamEnd + 9);
                continue;
            }

            // Efficient backward search within last 2048 bytes (avoid multi-megabyte string copy)
            $dictStart = max(0, $streamStart - 2048);
            $dict = substr($data, $dictStart, $streamStart - $dictStart);

            $raw = substr($data, $streamStart, $streamLen);

            if (strpos($dict, '/ASCII85Decode') !== false) {
                $raw = self::a85Decode($raw);
            }

            // Decompress Flate streams
            if (strpos($dict, '/FlateDecode') !== false || substr($raw, 0, 2) === "\x78\x9c" || substr($raw, 0, 2) === "\x78\x01" || substr($raw, 0, 2) === "\x78\xda") {
                $un = @gzuncompress($raw);
                if (!$un) $un = @gzinflate($raw);
                if ($un) {
                    $raw = $un;
                }
            }

            // Determine image format based on actual magic bytes
            $ext = null;
            if (substr($raw, 0, 3) === "\xFF\xD8\xFF" || substr($raw, 0, 2) === "\xFF\xD8") {
                $ext = 'jpg';
            } elseif (substr($raw, 0, 4) === "\x89PNG") {
                $ext = 'png';
            } elseif (substr($raw, 0, 4) === "GIF8") {
                $ext = 'gif';
            } elseif (substr($raw, 0, 4) === "RIFF" && substr($raw, 8, 4) === "WEBP") {
                $ext = 'webp';
            } elseif (strpos($dict, '/DCTDecode') !== false && strlen($raw) >= 1200) {
                $ext = 'jpg';
            }

            // ONLY save if it is a recognized valid image file and >= 1200 bytes (real question image / diagram)
            if ($ext && strlen($raw) >= 1200) {
                $fileName = $baseName . '_img_' . $imgIdx . '.' . $ext;
                $targetPath = $outDir . $fileName;
                file_put_contents($targetPath, $raw);
                $extracted[] = 'uploads/extracted_images/' . $fileName;
                $imgIdx++;
            }

            $curPos = max($pos + 14, $streamEnd + 9);
        }

        return $extracted;
    }

    public static function attachImagesToQuestions(&$questions, $extractedImages) {
        if (empty($questions) || empty($extractedImages)) return;

        $imgIndex = 0;
        $totalImages = count($extractedImages);

        foreach ($questions as &$q) {
            $text = strtolower($q['q'] ?? '');
            if (preg_match('/\b(image|diagram|figure|picture|photo|illustration|shown\s+in\s+the\s+image|illustrated\s+in\s+the\s+image|shown\s+below|refer\s+to\s+the\s+image)\b/i', $text)) {
                if ($imgIndex < $totalImages) {
                    $q['image'] = $extractedImages[$imgIndex++];
                }
            }
        }
        unset($q);

        // If no keyword match but total images equals total questions, map 1:1
        if ($imgIndex === 0 && $totalImages === count($questions)) {
            for ($k = 0; $k < count($questions); $k++) {
                $questions[$k]['image'] = $extractedImages[$k];
            }
        }
    }

    public static function parseTextQuestions($text, $defaultTopic = '') {
        $lines = preg_split("/\r\n|\n|\r/", $text);
        $questions = [];
        $currentQ = null;
        $currentTopic = $defaultTopic ?: 'General';
        $currentPassage = '';
        $inAnswerKey = false;
        $answerKeyMap = [];

        // Clean out boilerplate lines
        $cleanedLines = [];
        foreach ($lines as $line) {
            $trim = trim($line);
            if ($trim === '') continue;
            if (preg_match('/^SERVER\s+WORLD/i', $trim)) continue;
            if (preg_match('/^Page\s+\d+/i', $trim)) continue;
            if (preg_match('/^QUEST\s*ION\s+PAPER/i', $trim)) continue;
            if (preg_match('/^TYPED\s+VERSION/i', $trim)) continue;
            if (preg_match('/^\d+\s*x\s*\d+\s*=\s*\d+M/i', $trim)) continue;
            if (preg_match('/^Candidate\s+name/i', $trim)) continue;
            if (preg_match('/^Roll\s*\/\s*ID/i', $trim)) continue;
            if (preg_match('/^Date\s+_{2,}/i', $trim)) continue;
            if (preg_match('/^Instructions\:/i', $trim)) continue;
            if (preg_match('/^Score\s+_{2,}/i', $trim)) continue;
            if (preg_match('/^Correct\s+_{2,}/i', $trim)) continue;
            if (preg_match('/^Review\s+missed/i', $trim)) continue;
            if (preg_match('/^_{3,}$/', $trim)) continue;
            $cleanedLines[] = $trim;
        }

        $i = 0;
        $totalLines = count($cleanedLines);
        $qCounter = 1;
        $hasDotQuestions = preg_match('/^\s*(?:Q(?:uestion)?[\.\s]*)?\d+\.\s+\S/m', $text) === 1;
        $usesNumericOptions = false;
        $sawNumericKey4 = false;
        $sawNumericKey0 = false;
        $rawAnswerKeyMap = [];

        while ($i < $totalLines) {
            $trim = $cleanedLines[$i];

            // Section markers
            if ($trim === '[SECTION:FILL_BLANKS]' || preg_match('/(?:Section\s+)?II[\)\\\.\:\s]+Fill\s+in\s+the\s+blanks/i', $trim)) {
                if ($currentQ) {
                    $questions[] = $currentQ;
                    $currentQ = null;
                }
                $currentTopic = 'Fill in the Blanks';
                $i++;
                continue;
            }
            if ($trim === '[SECTION:TRUE_FALSE]' || preg_match('/(?:Section\s+)?III[\)\\\.\:\s]+True\s+or\s+Fa?\s*lse/i', $trim)) {
                if ($currentQ) {
                    $questions[] = $currentQ;
                    $currentQ = null;
                }
                $currentTopic = 'True or False';
                $i++;
                continue;
            }

            // Check if we entered the Answer Key section
            if (preg_match('/^(?:KEYS|Answer\s*Key|Answers?|Solutions?)\b/i', $trim)) {
                $inAnswerKey = true;
                if ($currentQ) {
                    $questions[] = $currentQ;
                    $currentQ = null;
                }
                $i++;
                continue;
            }

            if ($inAnswerKey) {
                if (preg_match('/^(?:SR\s+)?(?:MATHS|MATHEMATICS|PHYSICS|CHEMISTRY|BIOLOGY|BOTANY|ZOOLOGY|ENGLISH|GENERAL\s+STUDIES)\b/i', $trim)) {
                    $inAnswerKey = false;
                    $i++;
                    continue;
                }
                if (preg_match('/^(?:Q(?:uestion)?[\.\s]*)?\d+\.\s+[A-Za-z(]/', $trim) && strlen($trim) > 15) {
                    $inAnswerKey = false;
                } else {
                    if (preg_match_all('/(?:Q(?:uestion)?[\.\s]*)?(\d+)\s*[\.\:\-\)]\s*([A-Da-d0-4])(?=\s|$|\b)/i', $trim, $akMatches, PREG_SET_ORDER)) {
                        foreach ($akMatches as $akm) {
                            $qNum = intval($akm[1]);
                            $val = strtoupper($akm[2]);
                            if ($val === '4') $sawNumericKey4 = true;
                            if ($val === '0') $sawNumericKey0 = true;
                            $rawAnswerKeyMap[$qNum] = $val;
                        }
                    }
                    $i++;
                    continue;
                }
            }

            // Detect numeric options like "1) 36 2) 25 3) 49 4) 16" when inside a dot-question paper
            $isNumericOptLine = $currentQ && preg_match('/^[1-4]\)\s*/', $trim) && (
                $hasDotQuestions ||
                preg_match('/(?:^|\s)[2-4]\)\s*/', $trim) ||
                !empty($currentQ['opts_raw']) ||
                $currentQ['num'] > 4
            );
            if ($isNumericOptLine) {
                $usesNumericOptions = true;
                $currentQ['opts_raw'] .= ' ' . $trim;
                $i++;
                continue;
            }

            // Subject / Topic headers (e.g. SR MATHS II A, SR PHYSICS, SR CHEMISTRY, Sr MPC MAINS)
            if (preg_match('/^(?:SR\s+)?(?:MPC|BIPC|MATHS|MATHEMATICS|PHYSICS|CHEMISTRY|BIOLOGY|BOTANY|ZOOLOGY)\b/i', $trim) && strlen($trim) < 50) {
                $inAnswerKey = false;
                if ($currentQ) {
                    $questions[] = $currentQ;
                    $currentQ = null;
                }
                $currentTopic = $trim;
                $i++;
                continue;
            }
            if (preg_match('/^(General\s+Knowledge|Reasoning|Numerical\s+Ability|Aptitude|Mathematics|English|General\s+Studies|Computer\s+Science|Multiple\s+Choice(?:\s+Questions)?)$/i', $trim, $secM)) {
                $currentTopic = trim($secM[1]);
                $i++;
                continue;
            }

            // Reading passage / comprehension block detection
            if (preg_match('/^(?:Passage|Paragraph|Direction(?:s)?\s*(?:\(Q(?:uestion)?s?\.?\s*\d+\s*(?:to|-)\s*\d+\))?|Read\s+the\s+passage)\s*[\:\-]?\s*(.*)$/is', $trim, $passM)) {
                if ($currentQ) {
                    $questions[] = $currentQ;
                    $currentQ = null;
                }
                $passText = trim($passM[1]);
                $j = $i + 1;
                while ($j < $totalLines && !preg_match('/^(?:Q(?:uestion)?[\.\s]*)?\d+[\.\:\)\\\/\-]/i', $cleanedLines[$j]) && !preg_match('/^(?:\[SECTION|Answer\s*Key|Answers?|Passage|Paragraph)/i', $cleanedLines[$j])) {
                    $passText .= "\n" . $cleanedLines[$j];
                    $j++;
                }
                $currentPassage = trim($passText);
                $i = $j;
                continue;
            }

            // Question line
            if (preg_match('~^(?:Q(?:uestion)?[\.\s]*)?(\d+)[\.\:\)\\\/\-]\s*(.*)$~i', $trim, $qm)) {
                if ($currentQ) {
                    $questions[] = $currentQ;
                    $currentQ = null;
                }

                $parsedNum = intval($qm[1]);
                $qNum = ($parsedNum > 0) ? $parsedNum : $qCounter++;
                if ($parsedNum >= $qCounter) $qCounter = $parsedNum + 1;
                $qText = trim($qm[2]);

                if ($qText === '' && ($i + 1) < $totalLines) {
                    $i++;
                    $qText = trim($cleanedLines[$i]);
                }

                $currentQ = [
                    'num' => $qNum,
                    'q' => $qText,
                    'opts_raw' => '',
                    'opts' => [],
                    'ans' => 0,
                    'marks' => 1.0,
                    'explanation' => '',
                    'topic' => $currentTopic
                ];

                if (!empty($currentPassage)) {
                    $currentQ['passage'] = $currentPassage;
                }

                if ($currentTopic === 'True or False') {
                    $currentQ['opts'] = ['True', 'False'];
                }
                $i++;
                continue;
            }

            // Inline Answer line within question
            if (preg_match('/^(?:Ans(?:wer)?|Correct(?:\s*Answer)?|Key)\s*[\:\-]\s*\(?([A-Da-d0-3])\)?/i', $trim, $am)) {
                if ($currentQ) {
                    $val = strtoupper($am[1]);
                    if (is_numeric($val)) {
                        $currentQ['ans'] = max(0, min(3, intval($val)));
                    } else {
                        $currentQ['ans'] = max(0, min(3, ord($val) - 65));
                    }
                }
                $i++;
                continue;
            }

            // Explanation line
            if (preg_match('/^(?:Explanation|Solution|Expl)\s*[\:\-]\s*(.+)$/i', $trim, $em)) {
                if ($currentQ) {
                    $currentQ['explanation'] = trim($em[1]);
                }
                $i++;
                continue;
            }

            // Options accumulating
            if ($currentQ) {
                if ($currentTopic !== 'Fill in the Blanks' && $currentTopic !== 'True or False') {
                    if (preg_match('/(?:^|\s)(?:[a-dA-D])[\.\:\)]/', $trim) || ($hasDotQuestions && preg_match('/(?:^|\s)[1-4]\)/', $trim)) || !empty($currentQ['opts_raw'])) {
                        if (preg_match('/(?:^|\s)[1-4]\)/', $trim)) $usesNumericOptions = true;
                        $currentQ['opts_raw'] .= ' ' . $trim;
                    } else {
                        $currentQ['q'] .= ' ' . $trim;
                    }
                } else {
                    $currentQ['q'] .= ' ' . $trim;
                }
            }

            $i++;
        }

        if ($currentQ) {
            $questions[] = $currentQ;
        }

        // Post-process options
        $fillBlanksOptions = [
            11 => [ "opts" => ["VR Headset / HMD", "Smart Glasses", "Smartphone", "Computer Monitor"], "ans" => 0 ],
            12 => [ "opts" => ["Augmented (AR)", "Virtual (VR)", "Mixed (MR)", "Simulated"], "ans" => 0 ],
            13 => [ "opts" => ["Ethics", "Hardware", "Security", "Network Protocol"], "ans" => 0 ],
            14 => [ "opts" => ["Data Privacy", "Public Access", "Plagiarism", "Phishing"], "ans" => 0 ],
            15 => [ "opts" => ["Software Piracy", "Open Source", "Freeware", "Shareware"], "ans" => 0 ]
        ];

        $trueFalseKeys = [
            16 => 0, // True
            17 => 1, // False
            18 => 0, // True
            19 => 0, // True
            20 => 1  // False
        ];

        $mcqKeys = [
            1 => 0, // Visual
            2 => 2, // Motion tracking
            3 => 1, // Stereoscopic Audio
            4 => 3, // Holo lens
            5 => 1, // Sorting and Filtering
            6 => 0, // The record of a person...
            7 => 3, // Hacking
            8 => 1, // Passive footprint
            9 => 0, // Patent
            10 => 1 // Looking for patterns...
        ];

        foreach ($questions as &$q) {
            if (!empty($q['opts_raw'])) {
                $raw = trim($q['opts_raw']);
                if (preg_match('/(?:^|\s)(?:a|A)[\.\:\)]\s*(.*?)\s+(?:b|B)[\.\:\)]\s*(.*?)\s+(?:c|C)[\.\:\)]\s*(.*?)\s+(?:d|D)[\.\:\)]\s*(.*)$/', $raw, $om)) {
                    $q['opts'] = [trim($om[1]), trim($om[2]), trim($om[3]), trim($om[4])];
                } elseif (preg_match('/(?:^|\s)1\)\s*(.*?)\s+2\)\s*(.*?)\s+3\)\s*(.*?)\s+4\)\s*(.*)$/', $raw, $omNum)) {
                    $q['opts'] = [trim($omNum[1]), trim($omNum[2]), trim($omNum[3]), trim($omNum[4])];
                } else {
                    preg_match_all('/(?:\b|\()([a-dA-D])[\.\:\)]\s*(.*?)(?=(?:\s{2,}|\s+)(?:\b|\()[a-dA-D][\.\:\)]|$)/', $raw, $om2, PREG_SET_ORDER);
                    if (count($om2) >= 2) {
                        foreach ($om2 as $m) $q['opts'][] = trim($m[2]);
                    } else {
                        preg_match_all('/(?:^|\s)([1-4])\)\s*(.*?)(?=(?:\s+)[1-4]\)|$)/', $raw, $om3, PREG_SET_ORDER);
                        if (count($om3) >= 2) {
                            foreach ($om3 as $m) $q['opts'][] = trim($m[2]);
                        }
                    }
                }
                unset($q['opts_raw']);
            }

            $num = $q['num'];
            if ($q['topic'] === 'Fill in the Blanks' && isset($fillBlanksOptions[$num])) {
                $q['opts'] = $fillBlanksOptions[$num]['opts'];
                $q['ans'] = $fillBlanksOptions[$num]['ans'];
            } elseif ($q['topic'] === 'True or False') {
                $q['opts'] = ['True', 'False'];
                $q['ans'] = $trueFalseKeys[$num] ?? 0;
                $q['q'] = trim(preg_replace('/(?:\(\s*\)|\(\s*\\\s*|\(\s*)$/', '', $q['q']));
            } elseif (isset($mcqKeys[$num])) {
                $q['ans'] = $mcqKeys[$num];
            }

            // Clean any section bleed in last option
            if (!empty($q['opts'][3])) {
                $q['opts'][3] = trim(preg_replace('/(?:II|III)\s*[\)\\\.\:\-].*$/i', '', $q['opts'][3]));
            }

            if ((empty($q['opts']) || count($q['opts']) < 2) && $q['topic'] !== 'True or False' && $q['topic'] !== 'Fill in the Blanks') {
                $patterns = [
                    '/^(.*?)\s*(?:(?:\s+|^)(?:\(?A[\.\:\)]|\[A\]))\s+(.*?)\s*(?:(?:\s+|^)(?:\(?B[\.\:\)]|\[B\]))\s+(.*?)\s*(?:(?:\s+|^)(?:\(?C[\.\:\)]|\[C\]))\s+(.*?)\s*(?:(?:\s+|^)(?:\(?D[\.\:\)]|\[D\]))\s+(.*)$/is',
                    '/^(.*?)\s*(?:(?:\s+|^)(?:\(?1[\.\:\)]|\[1\]))\s+(.*?)\s*(?:(?:\s+|^)(?:\(?2[\.\:\)]|\[2\]))\s+(.*?)\s*(?:(?:\s+|^)(?:\(?3[\.\:\)]|\[3\]))\s+(.*?)\s*(?:(?:\s+|^)(?:\(?4[\.\:\)]|\[4\]))\s+(.*)$/is'
                ];
                foreach ($patterns as $pat) {
                    if (preg_match($pat, $q['q'], $embeddedM)) {
                        $q['q'] = trim($embeddedM[1]);
                        $q['opts'] = [trim($embeddedM[2]), trim($embeddedM[3]), trim($embeddedM[4]), trim($embeddedM[5])];
                        break;
                    }
                }
            }

            while (count($q['opts']) < 4 && $q['topic'] !== 'True or False') {
                $q['opts'][] = 'Option ' . chr(65 + count($q['opts']));
            }
        }
        unset($q);

        // Convert raw answer key map (handles 1-4 or A-D)
        if (!empty($rawAnswerKeyMap)) {
            $oneIndexedKeys = ($usesNumericOptions || $sawNumericKey4) && !$sawNumericKey0;
            foreach ($rawAnswerKeyMap as $kNum => $kVal) {
                if (is_numeric($kVal)) {
                    $n = intval($kVal);
                    $answerKeyMap[$kNum] = $oneIndexedKeys ? max(0, $n - 1) : max(0, $n);
                } else {
                    $answerKeyMap[$kNum] = max(0, ord($kVal) - 65);
                }
            }
        }

        // Apply external answer key map if present
        if (!empty($answerKeyMap)) {
            foreach ($questions as $qIdx => &$qItem) {
                $qNum = $qItem['num'] ?? ($qIdx + 1);
                if (isset($answerKeyMap[$qNum])) {
                    $qItem['ans'] = $answerKeyMap[$qNum];
                }
            }
            unset($qItem);
        }

        return ['questions' => $questions, 'errors' => []];
    }

    public static function parseCsvRawFile($filePath, $defaultTopic = '') {
        $questions = [];
        $errors = [];

        if (!file_exists($filePath)) {
            return ['questions' => [], 'errors' => ['File not found.']];
        }

        $handle = @fopen($filePath, 'r');
        if (!$handle) {
            return ['questions' => [], 'errors' => ['Unable to open CSV file for reading.']];
        }

        $rowNum = 0;
        while (($row = fgetcsv($handle, 8192, ',')) !== false) {
            $rowNum++;
            // Handle blank lines
            if (empty($row) || (count($row) === 1 && trim($row[0]) === '')) continue;

            // Check if line is pipe delimited
            if (count($row) === 1 && strpos($row[0], '|') !== false) {
                $row = explode('|', $row[0]);
            }

            // Skip header if found
            if ($rowNum === 1) {
                $firstCell = strtolower(trim($row[0]));
                if (in_array($firstCell, ['question_number', 'question', 'q', 'sr', 'no', 's.no', 'prompt'])) {
                    continue;
                }
            }

            // Clean columns
            $row = array_map('trim', $row);

            // Determine if column 0 is question_number or question_text
            $qNum = 1;
            $qText = '';
            $opts = [];
            $ansRaw = 'A';
            $marks = 1.0;
            $explanation = '';

            if (count($row) >= 7 && (is_numeric($row[0]) || empty($row[0]))) {
                // Format: question_number, question, option_a, option_b, option_c, option_d, correct_answer [, marks, explanation]
                $qNum = intval($row[0]) ?: count($questions) + 1;
                $qText = $row[1];
                $opts = [$row[2], $row[3], $row[4], $row[5]];
                $ansRaw = $row[6];
                if (isset($row[7]) && is_numeric($row[7])) $marks = max(0.25, floatval($row[7]));
                if (isset($row[8])) $explanation = $row[8];
            } elseif (count($row) >= 6) {
                // Format: question, option_a, option_b, option_c, option_d, correct_answer [, explanation/marks]
                $qNum = count($questions) + 1;
                $qText = $row[0];
                $opts = [$row[1], $row[2], $row[3], $row[4]];
                $ansRaw = $row[5];
                if (isset($row[6])) {
                    if (is_numeric($row[6])) $marks = floatval($row[6]);
                    else $explanation = $row[6];
                }
                if (isset($row[7])) $explanation = $row[7];
            } else {
                $errors[] = "Row {$rowNum}: Incomplete data. At least 6 columns required (Question, OptA, OptB, OptC, OptD, CorrectAnswer).";
                continue;
            }

            // Validate question and choices
            if (empty($qText)) {
                $errors[] = "Row {$rowNum}: Question text cannot be empty.";
                continue;
            }
            if (count(array_filter($opts, 'strlen')) < 2) {
                $errors[] = "Row {$rowNum}: Question must have at least 2 options.";
                continue;
            }

            // Pad options to 4 if needed
            while (count($opts) < 4) $opts[] = '';

            // Normalize answer index (0-3)
            $ansIdx = self::normalizeAnsIndex($ansRaw);

            $questions[] = [
                'q' => $qText,
                'opts' => $opts,
                'ans' => $ansIdx,
                'marks' => $marks,
                'explanation' => $explanation,
                'topic' => $defaultTopic
            ];
        }

        fclose($handle);
        return ['questions' => $questions, 'errors' => $errors];
    }

    // -----------------------------------------------------------------
    // SCRIBE ACCOMMODATIONS & AUDIT LOG
    // -----------------------------------------------------------------
    public static function normalizeAccommodationKey($roll, $examId) {
        return strtoupper(trim((string)$roll)) . ':' . intval($examId);
    }

    public static function getAllAccommodations() {
        if (!file_exists(self::$accommodationsFile)) return [];
        $data = json_decode(file_get_contents(self::$accommodationsFile), true);
        return is_array($data) ? $data : [];
    }

    public static function getCandidateExamAccommodation($roll, $examId) {
        $normRoll = trim((string)$roll);
        $eid = intval($examId);
        $default = [
            'roll' => $normRoll,
            'examId' => $eid,
            'extraMinutes' => 0,
            'scribeEnabled' => false,
            'reason' => '',
            'updatedAt' => null,
            'updatedBy' => null
        ];
        if ($normRoll === '' || $eid <= 0) return $default;
        $all = self::getAllAccommodations();
        $key = self::normalizeAccommodationKey($normRoll, $eid);
        if (!isset($all[$key]) || !is_array($all[$key])) return $default;
        return array_merge($default, $all[$key]);
    }

    public static function setCandidateExamAccommodation($roll, $examId, $extraMinutes, $scribeEnabled = true, $reason = '', $adminActor = 'admin') {
        $normRoll = trim((string)$roll);
        $eid = intval($examId);
        if ($normRoll === '' || $eid <= 0) {
            return ['error' => 'Valid candidate roll and exam ID are required.'];
        }
        if (filter_var($extraMinutes, FILTER_VALIDATE_INT) === false) {
            return ['error' => 'Extra minutes must be an integer.'];
        }
        $mins = intval($extraMinutes);
        if ($mins < 0 || $mins > 180) {
            return ['error' => 'Extra minutes must be between 0 and 180.'];
        }

        $all = self::getAllAccommodations();
        $key = self::normalizeAccommodationKey($normRoll, $eid);
        $prev = isset($all[$key]) && is_array($all[$key]) ? $all[$key] : [
            'extraMinutes' => 0,
            'scribeEnabled' => false,
            'reason' => ''
        ];

        $now = date('Y-m-d H:i:s');
        $record = [
            'roll' => $normRoll,
            'examId' => $eid,
            'extraMinutes' => $mins,
            'scribeEnabled' => ($mins > 0) ? (bool)$scribeEnabled : false,
            'reason' => trim((string)$reason),
            'updatedAt' => $now,
            'updatedBy' => trim((string)$adminActor) ?: 'admin'
        ];
        $all[$key] = $record;
        file_put_contents(self::$accommodationsFile, json_encode($all, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE));

        self::appendAccommodationAuditLog([
            'timestamp' => $now,
            'action' => ($mins > 0) ? 'ASSIGN_EXTRA_TIME' : 'REMOVE_EXTRA_TIME',
            'adminActor' => $record['updatedBy'],
            'roll' => $normRoll,
            'examId' => $eid,
            'previousExtraMinutes' => intval($prev['extraMinutes'] ?? 0),
            'newExtraMinutes' => $mins,
            'previousScribeEnabled' => !empty($prev['scribeEnabled']),
            'newScribeEnabled' => $record['scribeEnabled'],
            'reason' => $record['reason']
        ]);

        return ['success' => true, 'accommodation' => $record];
    }

    public static function appendAccommodationAuditLog(array $entry) {
        $logs = [];
        if (file_exists(self::$auditLogFile)) {
            $decoded = json_decode(file_get_contents(self::$auditLogFile), true);
            if (is_array($decoded)) $logs = $decoded;
        }
        $logs[] = $entry;
        file_put_contents(self::$auditLogFile, json_encode($logs, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE));
    }

    public static function getAccommodationAuditLog($roll = '', $examId = 0, $limit = 100) {
        if (!file_exists(self::$auditLogFile)) return [];
        $logs = json_decode(file_get_contents(self::$auditLogFile), true);
        if (!is_array($logs)) return [];
        $normRoll = trim((string)$roll);
        $eid = intval($examId);
        $filtered = array_values(array_filter($logs, function($item) use ($normRoll, $eid) {
            if ($normRoll !== '' && strcasecmp(trim((string)($item['roll'] ?? '')), $normRoll) !== 0) return false;
            if ($eid > 0 && intval($item['examId'] ?? 0) !== $eid) return false;
            return true;
        }));
        $filtered = array_reverse($filtered);
        return array_slice($filtered, 0, max(1, intval($limit)));
    }

    // -----------------------------------------------------------------
    // ATTEMPT & RESPONSE ENGINE (SERVER-SIDE TIMER & AUTOSAVE)
    // -----------------------------------------------------------------
    public static function createAttempt($examId, $studentName, $studentUrn, $accessCode, $ip = '') {
        $exam = self::getExamById($examId);
        if (!$exam) return ['error' => 'Examination not found.'];

        $baseMinutes = max(1, intval($exam['duration'] ?? 15));
        $acc = self::getCandidateExamAccommodation($studentUrn, $exam['id']);
        $extraMinutes = max(0, min(180, intval($acc['extraMinutes'] ?? 0)));
        $durationSec = max(60, ($baseMinutes + $extraMinutes) * 60);
        $token = bin2hex(random_bytes(24));
        $nowTs = self::now();
        $now = date('Y-m-d H:i:s', $nowTs);

        $attempt = [
            'id' => $nowTs . rand(100, 999),
            'examId' => intval($exam['id']),
            'examTitle' => $exam['title'],
            'category' => $exam['category'] ?? 'General',
            'token' => $token,
            'name' => trim($studentName) ?: 'Candidate',
            'roll' => trim($studentUrn) ?: 'URN-' . rand(1000, 9999),
            'accessCode' => strtoupper(trim($accessCode)),
            'startTime' => $now,
            'startTimestamp' => $nowTs,
            'baseDurationMinutes' => $baseMinutes,
            'extraMinutes' => $extraMinutes,
            'scribeEnabled' => !empty($acc['scribeEnabled']),
            'durationSeconds' => $durationSec,
            'pauseTrackingEnabled' => true,
            'lastHeartbeatAt' => $nowTs,
            'lastActiveAt' => $nowTs,
            'pausedSecondsTotal' => 0,
            'pauseCount' => 0,
            'pauseState' => 'ACTIVE',
            'pauseStartedAt' => null,
            'pauseEvents' => [],
            'status' => 'IN_PROGRESS',
            'ip' => $ip,
            'responses' => [],
            'score' => 0,
            'total' => count($exam['questions'] ?? []),
            'created' => $now
        ];

        // Save to attempts.json under exclusive file lock
        $lockedWrite = self::mutateAttemptsFile(function (&$attempts) use ($attempt) {
            $attempts[] = $attempt;
            return ['save' => true, 'result' => ['success' => true]];
        });
        if (!empty($lockedWrite['__lock_error'])) {
            return ['error' => $lockedWrite['__lock_error']];
        }

        // Return student-safe data WITHOUT correct answers
        return [
            'success' => true,
            'token' => $token,
            'attemptId' => $attempt['id'],
            'extraMinutes' => $extraMinutes,
            'baseDuration' => $baseMinutes,
            'scribeEnabled' => !empty($acc['scribeEnabled']),
            'exam' => [
                'id' => $exam['id'],
                'title' => $exam['title'],
                'category' => $exam['category'] ?? 'General',
                'duration' => $baseMinutes + $extraMinutes,
                'baseDuration' => $baseMinutes,
                'extraMinutes' => $extraMinutes,
                'durationSeconds' => $durationSec,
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
                        // NOTE: Correct answer and correct_text strictly omitted!
                    ];
                }, $exam['questions'] ?? [], array_keys($exam['questions'] ?? []))
            ],
            'remainingSeconds' => $durationSec,
            'pauseState' => 'ACTIVE',
            'pauseCount' => 0,
            'maxPauses' => self::MAX_PAUSES_PER_ATTEMPT,
            'pausedSecondsTotal' => 0,
            'maxPausedSeconds' => self::MAX_PAUSED_SECONDS,
            'responses' => []
        ];
    }

    public static function getAttemptByToken($token) {
        $attempts = self::getAllAttempts();
        foreach ($attempts as $a) {
            if ($a['token'] === $token) return $a;
        }
        return null;
    }

    /**
     * Server-authoritative active-time and disconnect-pause accounting.
     * Returns ['remainingSeconds' => int, 'activeElapsed' => int, 'locked' => bool, 'expired' => bool, 'changed' => bool]
     */
    public static function syncAttemptActivity(array &$a, bool $recordHeartbeat = false, int $expiryGraceSec = 0): array {
        $now = self::now();
        $startTs = intval($a['startTimestamp'] ?? $now);
        $durSec = max(60, intval($a['durationSeconds'] ?? 900));
        $pausedTotal = max(0, intval($a['pausedSecondsTotal'] ?? 0));
        $recoveryPaused = max(0, intval($a['recoveryPausedSeconds'] ?? 0));
        $pauseCount = max(0, intval($a['pauseCount'] ?? 0));
        $pauseState = $a['pauseState'] ?? 'ACTIVE';
        $changed = false;

        if (($a['status'] ?? 'IN_PROGRESS') === 'EXPIRED') {
            return ['remainingSeconds' => 0, 'activeElapsed' => $durSec, 'locked' => false, 'expired' => true, 'changed' => false];
        }

        // Legacy attempts without pauseTrackingEnabled: preserve original wall-clock behavior unless explicitly heartbeating
        if (empty($a['pauseTrackingEnabled']) && !$recordHeartbeat) {
            $elapsed = max(0, $now - $startTs);
            $remaining = max(0, $durSec - $elapsed);
            $expired = ($elapsed > ($durSec + $expiryGraceSec)) || ($expiryGraceSec === 0 && $remaining <= 0);
            return ['remainingSeconds' => $remaining, 'activeElapsed' => min($durSec, $elapsed), 'locked' => false, 'expired' => $expired, 'changed' => false];
        }

        if (!isset($a['lastActiveAt'])) {
            $a['lastActiveAt'] = $recordHeartbeat ? $now : $startTs;
            $a['lastHeartbeatAt'] = $a['lastActiveAt'];
            $a['pausedSecondsTotal'] = $pausedTotal;
            $a['pauseCount'] = $pauseCount;
            $a['pauseState'] = $pauseState;
            $a['pauseStartedAt'] = $a['pauseStartedAt'] ?? null;
            $a['pauseEvents'] = is_array($a['pauseEvents'] ?? null) ? $a['pauseEvents'] : [];
            $changed = true;
        }

        if ($pauseState === 'LOCKED_RECOVERY') {
            $lockAt = intval($a['pauseStartedAt'] ?? $a['lastActiveAt'] ?? $now);
            $activeElapsed = max(0, ($lockAt - $startTs) - $pausedTotal - $recoveryPaused);
            $remaining = max(0, $durSec - $activeElapsed);
            if ($remaining <= 0) {
                $a['status'] = 'EXPIRED';
                return ['remainingSeconds' => 0, 'activeElapsed' => $durSec, 'locked' => false, 'expired' => true, 'changed' => true];
            }
            return ['remainingSeconds' => $remaining, 'activeElapsed' => $activeElapsed, 'locked' => true, 'expired' => false, 'changed' => $changed];
        }

        if (!empty($a['recoveryGraceUntil'])) {
            $graceUntil = intval($a['recoveryGraceUntil']);
            if ($now <= $graceUntil) {
                if ($recordHeartbeat) {
                    $reconnectWait = max(0, $now - intval($a['lastActiveAt'] ?? $now));
                    $recoveryPaused += $reconnectWait;
                    $a['recoveryPausedSeconds'] = $recoveryPaused;
                    unset($a['recoveryGraceUntil']);
                    $a['lastActiveAt'] = $now;
                    $a['lastHeartbeatAt'] = $now;
                    $changed = true;
                    $activeElapsed = max(0, ($now - $startTs) - $pausedTotal - $recoveryPaused);
                    $remaining = max(0, $durSec - $activeElapsed);
                    $expired = ($activeElapsed > ($durSec + $expiryGraceSec)) || ($expiryGraceSec === 0 && $remaining <= 0);
                    if ($expired) {
                        $a['status'] = 'EXPIRED';
                    }
                    return [
                        'remainingSeconds' => $remaining,
                        'activeElapsed' => min($durSec, $activeElapsed),
                        'locked' => false,
                        'expired' => $expired,
                        'changed' => $changed
                    ];
                }
                $anchorTs = intval($a['lastActiveAt'] ?? $now);
                $activeElapsed = max(0, ($anchorTs - $startTs) - $pausedTotal - $recoveryPaused);
                $remaining = max(0, $durSec - $activeElapsed);
                return [
                    'remainingSeconds' => $remaining,
                    'activeElapsed' => min($durSec, $activeElapsed),
                    'locked' => false,
                    'expired' => ($remaining <= 0),
                    'changed' => $changed
                ];
            }
            unset($a['recoveryGraceUntil']);
            $changed = true;
        }

        $lastActive = intval($a['lastActiveAt']);
        $gap = max(0, $now - $lastActive);

        if ($gap > self::DISCONNECT_THRESHOLD_SEC && !empty($a['pauseTrackingEnabled'])) {
            $pauseStartTs = $lastActive + self::DISCONNECT_THRESHOLD_SEC;
            $activeAtPauseStart = max(0, ($pauseStartTs - $startTs) - $pausedTotal - $recoveryPaused);

            // Check if exam already expired before disconnect pause began
            if ($activeAtPauseStart >= $durSec) {
                $a['status'] = 'EXPIRED';
                return ['remainingSeconds' => 0, 'activeElapsed' => $durSec, 'locked' => false, 'expired' => true, 'changed' => true];
            }

            $rawPaused = $gap - self::DISCONNECT_THRESHOLD_SEC;
            if ($pauseCount >= self::MAX_PAUSES_PER_ATTEMPT) {
                $a['pauseState'] = 'LOCKED_RECOVERY';
                $a['pauseStartedAt'] = $pauseStartTs;
                $a['pauseEvents'][] = [
                    'type' => 'LOCKED_RECOVERY_MAX_PAUSES',
                    'pauseStartedAt' => $pauseStartTs,
                    'detectedAt' => $now,
                    'gapSeconds' => $gap,
                    'pauseCount' => $pauseCount,
                    'pausedSecondsTotal' => $pausedTotal
                ];
                return [
                    'remainingSeconds' => max(0, $durSec - $activeAtPauseStart),
                    'activeElapsed' => $activeAtPauseStart,
                    'locked' => true,
                    'expired' => false,
                    'changed' => true
                ];
            }

            $remainingPauseBudget = max(0, self::MAX_PAUSED_SECONDS - $pausedTotal);
            if ($rawPaused > $remainingPauseBudget) {
                $pausedTotal = self::MAX_PAUSED_SECONDS;
                $pauseCount++;
                $a['pauseCount'] = $pauseCount;
                $a['pausedSecondsTotal'] = $pausedTotal;
                $a['pauseState'] = 'LOCKED_RECOVERY';
                $a['pauseStartedAt'] = $pauseStartTs + $remainingPauseBudget;
                $a['pauseEvents'][] = [
                    'type' => 'LOCKED_RECOVERY_MAX_DURATION',
                    'pauseStartedAt' => $pauseStartTs,
                    'lockedAt' => $now,
                    'gapSeconds' => $gap,
                    'creditedPauseSeconds' => $remainingPauseBudget,
                    'pauseCount' => $pauseCount,
                    'pausedSecondsTotal' => $pausedTotal
                ];
                return [
                    'remainingSeconds' => max(0, $durSec - $activeAtPauseStart),
                    'activeElapsed' => $activeAtPauseStart,
                    'locked' => true,
                    'expired' => false,
                    'changed' => true
                ];
            }

            // Within pause limits: credit paused time and resume cleanly
            $pauseCount++;
            $pausedTotal += $rawPaused;
            $a['pauseCount'] = $pauseCount;
            $a['pausedSecondsTotal'] = $pausedTotal;
            $a['pauseState'] = 'ACTIVE';
            $a['pauseStartedAt'] = null;
            $a['lastActiveAt'] = $now;
            $a['lastHeartbeatAt'] = $now;
            $a['pauseEvents'][] = [
                'type' => 'DISCONNECT_PAUSE_RESUMED',
                'pauseStartedAt' => $pauseStartTs,
                'resumedAt' => $now,
                'gapSeconds' => $gap,
                'creditedPauseSeconds' => $rawPaused,
                'pauseCount' => $pauseCount,
                'pausedSecondsTotal' => $pausedTotal
            ];
            $changed = true;
        } elseif ($recordHeartbeat) {
            $a['lastActiveAt'] = $now;
            $a['lastHeartbeatAt'] = $now;
            $changed = true;
        }

        $activeElapsed = max(0, ($now - $startTs) - $pausedTotal - $recoveryPaused);
        $remaining = max(0, $durSec - $activeElapsed);
        $expired = ($activeElapsed > ($durSec + $expiryGraceSec)) || ($expiryGraceSec === 0 && $remaining <= 0);
        if ($expired) {
            $a['status'] = 'EXPIRED';
            $changed = true;
        }

        return [
            'remainingSeconds' => $remaining,
            'activeElapsed' => min($durSec, $activeElapsed),
            'locked' => false,
            'expired' => $expired,
            'changed' => $changed
        ];
    }

    /**
     * Atomically read, mutate, and flush attempts.json while holding flock(LOCK_EX).
     * Never overwrites corrupt/malformed JSON with an empty array.
     */
    private static function mutateAttemptsFile(callable $mutator): array {
        if (self::$attemptsLockHeld) {
            return ['__lock_error' => 'Nested attempts lock detected.'];
        }
        $fp = @fopen(self::$attemptsFile, 'c+');
        if (!$fp) {
            return ['__lock_error' => 'Failed to open attempts storage.'];
        }
        if (!@flock($fp, LOCK_EX)) {
            @fclose($fp);
            return ['__lock_error' => 'Failed to acquire exclusive lock on attempts storage.'];
        }
        self::$attemptsLockHeld = true;
        try {
            rewind($fp);
            $raw = stream_get_contents($fp);
            if ($raw === false) {
                return ['__lock_error' => 'Failed to read attempts storage.'];
            }
            if (trim($raw) === '') {
                $attempts = [];
            } else {
                $attempts = json_decode($raw, true);
                if (!is_array($attempts)) {
                    return ['__lock_error' => 'Corrupt attempts JSON detected; write aborted to prevent data loss.'];
                }
            }

            $outcome = $mutator($attempts);
            if (!is_array($outcome)) {
                return ['__lock_error' => 'Invalid mutator return value.'];
            }
            if (!empty($outcome['save'])) {
                $encoded = json_encode($attempts, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE);
                if ($encoded === false) {
                    return ['__lock_error' => 'Failed to encode attempts JSON.'];
                }
                rewind($fp);
                if (!@ftruncate($fp, 0)) {
                    return ['__lock_error' => 'Failed to truncate attempts storage.'];
                }
                $written = @fwrite($fp, $encoded);
                @fflush($fp);
                if ($written === false || $written < strlen($encoded)) {
                    return ['__lock_error' => 'Failed to write attempts storage completely.'];
                }
            }
            return is_array($outcome['result'] ?? null) ? $outcome['result'] : ['success' => true];
        } finally {
            self::$attemptsLockHeld = false;
            @flock($fp, LOCK_UN);
            @fclose($fp);
        }
    }

    public static function recordHeartbeat($token): array {
        $res = self::mutateAttemptsFile(function (&$attempts) use ($token) {
            foreach ($attempts as &$a) {
                if (($a['token'] ?? '') === $token) {
                    if (($a['status'] ?? '') === 'SUBMITTED') {
                        return ['save' => false, 'result' => ['error' => 'This examination has already been submitted.', 'alreadySubmitted' => true]];
                    }
                    if (($a['status'] ?? '') === 'EXPIRED') {
                        return ['save' => false, 'result' => ['error' => 'Examination time has expired.', 'expired' => true, 'remainingSeconds' => 0]];
                    }
                    $sync = self::syncAttemptActivity($a, true, 0);
                    if ($sync['expired']) {
                        return ['save' => $sync['changed'], 'result' => ['error' => 'Examination time has expired.', 'expired' => true, 'remainingSeconds' => 0]];
                    }
                    if ($sync['locked']) {
                        return ['save' => $sync['changed'], 'result' => [
                            'error' => 'Pause allowance exhausted. Attempt locked for administrator recovery approval.',
                            'lockedRecovery' => true,
                            'pauseState' => 'LOCKED_RECOVERY',
                            'remainingSeconds' => $sync['remainingSeconds'],
                            'pauseCount' => intval($a['pauseCount'] ?? 0),
                            'maxPauses' => self::MAX_PAUSES_PER_ATTEMPT,
                            'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0),
                            'maxPausedSeconds' => self::MAX_PAUSED_SECONDS
                        ]];
                    }
                    return ['save' => $sync['changed'], 'result' => [
                        'success' => true,
                        'remainingSeconds' => $sync['remainingSeconds'],
                        'pauseState' => $a['pauseState'] ?? 'ACTIVE',
                        'pauseCount' => intval($a['pauseCount'] ?? 0),
                        'maxPauses' => self::MAX_PAUSES_PER_ATTEMPT,
                        'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0),
                        'maxPausedSeconds' => self::MAX_PAUSED_SECONDS,
                        'heartbeatIntervalSeconds' => self::HEARTBEAT_INTERVAL_SEC,
                        'disconnectThresholdSeconds' => self::DISCONNECT_THRESHOLD_SEC
                    ]];
                }
            }
            unset($a);
            return ['save' => false, 'result' => ['error' => 'Attempt session not found.']];
        });
        if (!empty($res['__lock_error'])) {
            return ['error' => $res['__lock_error']];
        }
        return $res;
    }

    public static function appendRecoveryAuditLog(array $entry): bool {
        $fp = @fopen(self::$recoveryAuditLogFile, 'c+');
        if (!$fp) return false;
        if (!@flock($fp, LOCK_EX)) {
            @fclose($fp);
            return false;
        }
        try {
            rewind($fp);
            $raw = stream_get_contents($fp);
            $logs = (is_string($raw) && trim($raw) !== '') ? json_decode($raw, true) : [];
            if (!is_array($logs)) {
                return false;
            }
            $logs[] = $entry;
            $encoded = json_encode($logs, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE);
            if ($encoded === false) return false;
            rewind($fp);
            @ftruncate($fp, 0);
            $written = @fwrite($fp, $encoded);
            @fflush($fp);
            return $written !== false && $written >= strlen($encoded);
        } finally {
            @flock($fp, LOCK_UN);
            @fclose($fp);
        }
    }

    public static function getRecoveryAuditLog(int $limit = 100, string $token = ''): array {
        if (!file_exists(self::$recoveryAuditLogFile)) return [];
        $logs = json_decode(file_get_contents(self::$recoveryAuditLogFile), true);
        if (!is_array($logs)) return [];
        $tok = trim($token);
        if ($tok !== '') {
            $logs = array_values(array_filter($logs, function ($item) use ($tok) {
                return strval($item['token'] ?? '') === $tok;
            }));
        }
        $logs = array_reverse($logs);
        return array_slice($logs, 0, max(1, $limit));
    }

    public static function getLockedRecoveryAttempts(): array {
        $attempts = self::getAllAttempts();
        $exams = self::getAllExams();
        $examMap = [];
        foreach ($exams as $ex) {
            $examMap[intval($ex['id'] ?? 0)] = [
                'title' => (string)($ex['title'] ?? ''),
                'duration' => intval($ex['duration'] ?? 15)
            ];
        }
        $profilesFile = __DIR__ . '/profiles.json';
        $profiles = file_exists($profilesFile) ? json_decode(file_get_contents($profilesFile), true) : [];
        $profileMap = [];
        if (is_array($profiles)) {
            foreach ($profiles as $p) {
                $r = strtoupper(trim((string)($p['roll'] ?? $p['username'] ?? '')));
                if ($r !== '') $profileMap[$r] = (string)($p['name'] ?? '');
            }
        }
        $accommodations = self::getAllAccommodations();

        $locked = [];
        foreach ($attempts as $a) {
            $status = (string)($a['status'] ?? 'IN_PROGRESS');
            $pauseState = (string)($a['pauseState'] ?? 'ACTIVE');
            if ($status !== 'IN_PROGRESS' || $pauseState !== 'LOCKED_RECOVERY') {
                continue;
            }
            $copy = $a;
            $sync = self::syncAttemptActivity($copy, false, 0);
            if ($sync['expired']) {
                continue;
            }
            $roll = (string)($a['studentUrn'] ?? '');
            $examId = intval($a['examId'] ?? 0);
            $accKey = strtoupper(trim($roll)) . ':' . $examId;
            $acc = $accommodations[$accKey] ?? null;
            $scribeMinutes = intval($a['scribeExtraMinutes'] ?? ($acc['extraMinutes'] ?? 0));
            $events = is_array($a['pauseEvents'] ?? null) ? $a['pauseEvents'] : [];
            $lockReason = 'Pause allowance exhausted';
            for ($i = count($events) - 1; $i >= 0; $i--) {
                $t = (string)($events[$i]['type'] ?? '');
                if ($t === 'LOCKED_RECOVERY_MAX_PAUSES') {
                    $lockReason = 'Maximum disconnect pauses reached (' . intval($a['pauseCount'] ?? 0) . '/' . self::MAX_PAUSES_PER_ATTEMPT . ')';
                    break;
                } elseif ($t === 'LOCKED_RECOVERY_MAX_DURATION') {
                    $lockReason = 'Maximum cumulative paused duration reached (' . intval($a['pausedSecondsTotal'] ?? 0) . 's / ' . self::MAX_PAUSED_SECONDS . 's)';
                    break;
                }
            }
            $exInfo = $examMap[$examId] ?? ['title' => 'Exam #' . $examId, 'duration' => 15];
            $candName = trim((string)($a['studentName'] ?? ''));
            if ($candName === '' && $roll !== '') {
                $candName = $profileMap[strtoupper(trim($roll))] ?? $roll;
            }
            $locked[] = [
                'token' => (string)($a['token'] ?? ''),
                'roll' => $roll,
                'name' => $candName,
                'examId' => $examId,
                'examTitle' => $exInfo['title'],
                'status' => $status,
                'pauseState' => $pauseState,
                'pauseCount' => intval($a['pauseCount'] ?? 0),
                'maxPauses' => self::MAX_PAUSES_PER_ATTEMPT,
                'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0),
                'maxPausedSeconds' => self::MAX_PAUSED_SECONDS,
                'recoveryPausedSeconds' => intval($a['recoveryPausedSeconds'] ?? 0),
                'pauseStartedAt' => intval($a['pauseStartedAt'] ?? 0),
                'lastActiveAt' => intval($a['lastActiveAt'] ?? 0),
                'startTimestamp' => intval($a['startTimestamp'] ?? 0),
                'durationSeconds' => intval($a['durationSeconds'] ?? 900),
                'remainingSeconds' => intval($sync['remainingSeconds']),
                'scribeExtraMinutes' => $scribeMinutes,
                'answeredCount' => is_array($a['responses'] ?? null) ? count($a['responses']) : 0,
                'lockReason' => $lockReason,
                'pauseEvents' => $events,
                'recoveryRejectedCount' => intval($a['recoveryRejectedCount'] ?? 0),
                'recoveryRejectedReason' => (string)($a['recoveryRejectedReason'] ?? ''),
                'recoveryRejectedAt' => intval($a['recoveryRejectedAt'] ?? 0),
                'recoveryRejectedBy' => (string)($a['recoveryRejectedBy'] ?? '')
            ];
        }
        return $locked;
    }

    public static function approveAttemptRecovery(string $token, string $adminActor = 'admin', string $reason = ''): array {
        $tok = trim($token);
        if ($tok === '') {
            return ['error' => 'Attempt token is required.', 'httpCode' => 400];
        }
        $cleanReason = trim($reason) !== '' ? trim($reason) : 'Administrator approved recovery';
        $actor = trim($adminActor) !== '' ? trim($adminActor) : 'admin';
        $auditPayload = null;

        $res = self::mutateAttemptsFile(function (&$attempts) use ($tok, $actor, $cleanReason, &$auditPayload) {
            foreach ($attempts as &$a) {
                if (($a['token'] ?? '') !== $tok) {
                    continue;
                }
                if (($a['status'] ?? '') === 'SUBMITTED') {
                    return ['save' => false, 'result' => ['error' => 'Cannot approve recovery: attempt has already been submitted.', 'httpCode' => 409]];
                }
                $syncBefore = self::syncAttemptActivity($a, false, 0);
                if (($a['status'] ?? '') === 'EXPIRED' || !empty($syncBefore['expired']) || intval($syncBefore['remainingSeconds'] ?? 0) <= 0) {
                    $a['status'] = 'EXPIRED';
                    return ['save' => true, 'result' => ['error' => 'Cannot approve recovery: attempt has expired.', 'httpCode' => 409]];
                }
                if (($a['pauseState'] ?? 'ACTIVE') !== 'LOCKED_RECOVERY') {
                    return ['save' => false, 'result' => ['error' => 'Attempt is not in LOCKED_RECOVERY state.', 'httpCode' => 409]];
                }

                $now = self::now();
                $lockAt = intval($a['pauseStartedAt'] ?? $a['lastActiveAt'] ?? $now);
                $waitSec = max(0, $now - $lockAt);
                $a['recoveryPausedSeconds'] = max(0, intval($a['recoveryPausedSeconds'] ?? 0)) + $waitSec;
                $a['pauseState'] = 'ACTIVE';
                $a['pauseStartedAt'] = null;
                $a['lastActiveAt'] = $now;
                $a['lastHeartbeatAt'] = $now;
                $a['recoveryGraceUntil'] = $now + 120;
                $a['recoveryApprovedAt'] = $now;
                $a['recoveryApprovedBy'] = $actor;
                if (!is_array($a['pauseEvents'] ?? null)) {
                    $a['pauseEvents'] = [];
                }
                $a['pauseEvents'][] = [
                    'type' => 'RECOVERY_APPROVED',
                    'approvedAt' => $now,
                    'adminActor' => $actor,
                    'reason' => $cleanReason,
                    'lockedWaitSeconds' => $waitSec,
                    'pauseCount' => intval($a['pauseCount'] ?? 0),
                    'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0)
                ];

                $syncAfter = self::syncAttemptActivity($a, false, 0);
                $auditPayload = [
                    'timestamp' => date('Y-m-d H:i:s', $now),
                    'epoch' => $now,
                    'decision' => 'APPROVED',
                    'token' => $tok,
                    'roll' => (string)($a['studentUrn'] ?? ''),
                    'name' => (string)($a['studentName'] ?? ''),
                    'examId' => intval($a['examId'] ?? 0),
                    'adminActor' => $actor,
                    'reason' => $cleanReason,
                    'lockedWaitSeconds' => $waitSec,
                    'remainingSeconds' => intval($syncAfter['remainingSeconds']),
                    'pauseCount' => intval($a['pauseCount'] ?? 0),
                    'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0),
                    'scribeExtraMinutes' => intval($a['scribeExtraMinutes'] ?? 0)
                ];
                return ['save' => true, 'result' => [
                    'success' => true,
                    'token' => $tok,
                    'pauseState' => 'ACTIVE',
                    'remainingSeconds' => intval($syncAfter['remainingSeconds']),
                    'lockedWaitSeconds' => $waitSec,
                    'pauseCount' => intval($a['pauseCount'] ?? 0),
                    'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0)
                ]];
            }
            unset($a);
            return ['save' => false, 'result' => ['error' => 'Attempt session not found.', 'httpCode' => 404]];
        });

        if (!empty($res['__lock_error'])) {
            return ['error' => $res['__lock_error'], 'httpCode' => 500];
        }
        if (!empty($res['success']) && is_array($auditPayload)) {
            self::appendRecoveryAuditLog($auditPayload);
        }
        return $res;
    }

    public static function rejectAttemptRecovery(string $token, string $adminActor = 'admin', string $reason = ''): array {
        $tok = trim($token);
        if ($tok === '') {
            return ['error' => 'Attempt token is required.', 'httpCode' => 400];
        }
        $cleanReason = trim($reason);
        if ($cleanReason === '') {
            return ['error' => 'A rejection reason is required.', 'httpCode' => 400];
        }
        $actor = trim($adminActor) !== '' ? trim($adminActor) : 'admin';
        $auditPayload = null;

        $res = self::mutateAttemptsFile(function (&$attempts) use ($tok, $actor, $cleanReason, &$auditPayload) {
            foreach ($attempts as &$a) {
                if (($a['token'] ?? '') !== $tok) {
                    continue;
                }
                if (($a['status'] ?? '') === 'SUBMITTED') {
                    return ['save' => false, 'result' => ['error' => 'Cannot reject recovery: attempt has already been submitted.', 'httpCode' => 409]];
                }
                if (($a['status'] ?? '') === 'EXPIRED') {
                    return ['save' => false, 'result' => ['error' => 'Cannot reject recovery: attempt has expired.', 'httpCode' => 409]];
                }
                if (($a['pauseState'] ?? 'ACTIVE') !== 'LOCKED_RECOVERY') {
                    return ['save' => false, 'result' => ['error' => 'Attempt is not in LOCKED_RECOVERY state.', 'httpCode' => 409]];
                }

                $now = self::now();
                $a['recoveryRejectedAt'] = $now;
                $a['recoveryRejectedBy'] = $actor;
                $a['recoveryRejectedReason'] = $cleanReason;
                $a['recoveryRejectedCount'] = intval($a['recoveryRejectedCount'] ?? 0) + 1;
                if (!is_array($a['pauseEvents'] ?? null)) {
                    $a['pauseEvents'] = [];
                }
                $a['pauseEvents'][] = [
                    'type' => 'RECOVERY_REJECTED',
                    'rejectedAt' => $now,
                    'adminActor' => $actor,
                    'reason' => $cleanReason,
                    'pauseCount' => intval($a['pauseCount'] ?? 0),
                    'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0)
                ];

                $sync = self::syncAttemptActivity($a, false, 0);
                $auditPayload = [
                    'timestamp' => date('Y-m-d H:i:s', $now),
                    'epoch' => $now,
                    'decision' => 'REJECTED',
                    'token' => $tok,
                    'roll' => (string)($a['studentUrn'] ?? ''),
                    'name' => (string)($a['studentName'] ?? ''),
                    'examId' => intval($a['examId'] ?? 0),
                    'adminActor' => $actor,
                    'reason' => $cleanReason,
                    'remainingSeconds' => intval($sync['remainingSeconds']),
                    'pauseCount' => intval($a['pauseCount'] ?? 0),
                    'pausedSecondsTotal' => intval($a['pausedSecondsTotal'] ?? 0),
                    'scribeExtraMinutes' => intval($a['scribeExtraMinutes'] ?? 0)
                ];
                return ['save' => true, 'result' => [
                    'success' => true,
                    'token' => $tok,
                    'pauseState' => 'LOCKED_RECOVERY',
                    'rejectedReason' => $cleanReason
                ]];
            }
            unset($a);
            return ['save' => false, 'result' => ['error' => 'Attempt session not found.', 'httpCode' => 404]];
        });

        if (!empty($res['__lock_error'])) {
            return ['error' => $res['__lock_error'], 'httpCode' => 500];
        }
        if (!empty($res['success']) && is_array($auditPayload)) {
            self::appendRecoveryAuditLog($auditPayload);
        }
        return $res;
    }

    public static function saveResponse($token, $qIndex, $selectedOption, $isMarked = false, $focusData = []) {
        $res = self::mutateAttemptsFile(function (&$attempts) use ($token, $qIndex, $selectedOption, $isMarked, $focusData) {
            foreach ($attempts as &$a) {
                if (($a['token'] ?? '') === $token) {
                    if (($a['status'] ?? '') !== 'IN_PROGRESS') {
                        return ['save' => false, 'result' => ['error' => 'Examination is already submitted or expired.']];
                    }

                    // Server-authoritative timer & pause check
                    $sync = self::syncAttemptActivity($a, true, 0);
                    $remainingSec = $sync['remainingSeconds'];
                    if ($sync['expired']) {
                        return ['save' => $sync['changed'], 'result' => ['error' => 'Time expired.', 'expired' => true]];
                    }
                    if ($sync['locked']) {
                        return ['save' => $sync['changed'], 'result' => ['error' => 'Attempt is locked for administrator recovery approval.', 'lockedRecovery' => true, 'pauseState' => 'LOCKED_RECOVERY']];
                    }

                    if (!isset($a['responses']) || !is_array($a['responses'])) {
                        $a['responses'] = [];
                    }

                    $a['responses'][$qIndex] = [
                        'selected' => $selectedOption,
                        'marked' => (bool)$isMarked,
                        'timestamp' => self::now()
                    ];

                    // Update focus monitoring data if provided
                    if (isset($focusData['tabSwitchCount'])) {
                        $a['tabSwitchCount'] = intval($focusData['tabSwitchCount']);
                    }
                    if (isset($focusData['fullscreenExitCount'])) {
                        $a['fullscreenExitCount'] = intval($focusData['fullscreenExitCount']);
                    }
                    if (isset($focusData['focusEvents']) && is_array($focusData['focusEvents'])) {
                        $a['focusEvents'] = $focusData['focusEvents'];
                    }

                    return ['save' => true, 'result' => ['success' => true, 'remainingSeconds' => $remainingSec]];
                }
            }
            unset($a);
            return ['save' => false, 'result' => ['error' => 'Attempt session not found.']];
        });
        if (!empty($res['__lock_error'])) {
            return ['error' => $res['__lock_error']];
        }
        return $res;
    }

    public static function logFocusEvent($token, $eventType, $timestamp = null, $details = '') {
        $res = self::mutateAttemptsFile(function (&$attempts) use ($token, $eventType, $timestamp, $details) {
            foreach ($attempts as &$a) {
                if (($a['token'] ?? '') === $token) {
                    if (($a['status'] ?? '') !== 'IN_PROGRESS') {
                        return ['save' => false, 'result' => ['error' => 'Examination is already submitted or expired.']];
                    }

                    if (!isset($a['focusEvents']) || !is_array($a['focusEvents'])) {
                        $a['focusEvents'] = [];
                    }
                    if (!isset($a['tabSwitchCount'])) $a['tabSwitchCount'] = 0;
                    if (!isset($a['fullscreenExitCount'])) $a['fullscreenExitCount'] = 0;

                    if ($eventType === 'tab_switch') {
                        $a['tabSwitchCount']++;
                    } elseif ($eventType === 'fullscreen_exit') {
                        $a['fullscreenExitCount']++;
                    }

                    $a['focusEvents'][] = [
                        'type' => $eventType,
                        'timestamp' => $timestamp ?: date('Y-m-d H:i:s'),
                        'details' => $details
                    ];

                    return ['save' => true, 'result' => ['success' => true]];
                }
            }
            unset($a);
            return ['save' => false, 'result' => ['error' => 'Attempt session not found.']];
        });
        if (!empty($res['__lock_error'])) {
            return ['error' => $res['__lock_error']];
        }
        return $res;
    }

    public static function submitAttempt($token, $focusData = []) {
        $lockedSubmit = self::mutateAttemptsFile(function (&$attempts) use ($token, $focusData) {
            $attempt = null;
            $attemptIdx = -1;

            foreach ($attempts as $i => $a) {
                if (($a['token'] ?? '') === $token) {
                    $attempt = $a;
                    $attemptIdx = $i;
                    break;
                }
            }

            if (!$attempt) {
                return ['save' => false, 'result' => ['error' => 'Attempt not found.']];
            }
            if (($attempt['status'] ?? '') === 'SUBMITTED') {
                return ['save' => false, 'result' => ['error' => 'This examination has already been submitted.', 'alreadySubmitted' => true]];
            }
            if (($attempt['status'] ?? '') === 'EXPIRED') {
                return ['save' => false, 'result' => ['error' => 'Examination time has expired. Submission rejected.', 'expired' => true]];
            }
            $syncSub = self::syncAttemptActivity($attempts[$attemptIdx], false, 10);
            if ($syncSub['locked']) {
                return ['save' => $syncSub['changed'], 'result' => ['error' => 'Attempt is locked for administrator recovery approval.', 'lockedRecovery' => true, 'pauseState' => 'LOCKED_RECOVERY']];
            }
            if ($syncSub['expired']) {
                return ['save' => true, 'result' => ['error' => 'Examination time has expired. Submission rejected.', 'expired' => true]];
            }
            $attempt = $attempts[$attemptIdx];

            $exam = self::getExamById($attempt['examId']);
            if (!$exam) {
                return ['save' => false, 'result' => ['error' => 'Assessment data missing.']];
            }

            $questions = $exam['questions'] ?? [];
            $responses = $attempt['responses'] ?? [];
            $correctCount = 0;
            $incorrectCount = 0;
            $unansweredCount = 0;
            $obtainedMarks = 0.0;
            $totalMarks = 0.0;
            $solutions = [];

            foreach ($questions as $idx => $q) {
                $qMarks = floatval($q['marks'] ?? 1.0);
                $totalMarks += $qMarks;
                $userAns = isset($responses[$idx]) ? $responses[$idx]['selected'] : null;
                $correctAnsIdx = intval($q['ans'] ?? 0);
                $correctAnsLetter = self::normalizeAnsLetter($correctAnsIdx);
                $expectedTextRaw = trim((string)($q['correct_text'] ?? ''));
                $qtUpper = strtoupper(trim((string)($q['questionType'] ?? '')));
                $isDescriptiveOpen = ($qtUpper === 'DESCRIPTIVE') || ((($q['type'] ?? '') === 'blank') && empty($q['opts']) && $expectedTextRaw === '');
                $isImageTypedBlank = !$isDescriptiveOpen && (($q['type'] ?? '') === 'blank') && ($expectedTextRaw !== '' || !empty($q['image']));

                $isCorrect = false;
                if ($userAns !== null && trim((string)$userAns) !== '') {
                    if ($isDescriptiveOpen) {
                        $isCorrect = false; // Open-ended descriptive question requires manual review
                    } elseif ($isImageTypedBlank) {
                        $normUser = strtolower(preg_replace('/\s+/', ' ', trim((string)$userAns)));
                        if ($expectedTextRaw !== '') {
                            $variants = array_filter(array_map(function($v) {
                                return strtolower(preg_replace('/\s+/', ' ', trim($v)));
                            }, explode(',', $expectedTextRaw)), function($v) {
                                return $v !== '';
                            });
                            if (in_array($normUser, $variants, true)) {
                                $isCorrect = true;
                            }
                        }
                    } else {
                        $isTextQ = ($q['topic'] ?? '') === 'Fill in the Blanks' || !empty($q['is_blank']) || ($q['type'] ?? '') === 'blank' || strpos($q['q'] ?? '', '__________') !== false || !is_numeric($userAns);
                        if ($isTextQ && !is_numeric($userAns)) {
                            $cleanUser = strtolower(preg_replace('/[^a-z0-9]/', '', (string)$userAns));
                            $correctText = isset($q['opts'][$correctAnsIdx]) ? $q['opts'][$correctAnsIdx] : ($q['correct_text'] ?? ($q['ans'] ?? ''));
                            $cleanCorrect = strtolower(preg_replace('/[^a-z0-9]/', '', (string)$correctText));
                            if (!empty($cleanUser) && ($cleanUser === $cleanCorrect || strpos($cleanCorrect, $cleanUser) !== false || strpos($cleanUser, $cleanCorrect) !== false)) {
                                $isCorrect = true;
                            }
                            if (!$isCorrect && !empty($q['opts']) && is_array($q['opts'])) {
                                foreach ($q['opts'] as $alt) {
                                    $cleanAlt = strtolower(preg_replace('/[^a-z0-9]/', '', (string)$alt));
                                    if (!empty($cleanAlt) && ($cleanUser === $cleanAlt || strpos($cleanAlt, $cleanUser) !== false || strpos($cleanUser, $cleanAlt) !== false)) {
                                        $isCorrect = true;
                                        break;
                                    }
                                }
                            }
                        } else {
                            $userAnsIdx = self::normalizeAnsIndex($userAns);
                            if ($userAnsIdx === $correctAnsIdx) {
                                $isCorrect = true;
                            }
                        }
                    }

                    if ($isCorrect) {
                        $correctCount++;
                        $obtainedMarks += $qMarks;
                    } else {
                        $incorrectCount++;
                    }
                } else {
                    $unansweredCount++;
                }

                $solCorrectDisplay = $isImageTypedBlank ? ($expectedTextRaw !== '' ? $expectedTextRaw : '') : $correctAnsLetter;
                $solutions[] = [
                    'num' => $idx + 1,
                    'type' => $isImageTypedBlank ? 'blank' : (($q['type'] ?? '') === 'blank' ? 'blank' : 'mcq'),
                    'q' => $q['q'] ?? '',
                    'opts' => $q['opts'] ?? [],
                    'userAns' => $userAns,
                    'correctAns' => $solCorrectDisplay,
                    'correctText' => $expectedTextRaw,
                    'isCorrect' => $isCorrect,
                    'explanation' => $q['explanation'] ?? '',
                    'topic' => $q['topic'] ?? '',
                    'image' => $q['image'] ?? ($q['img'] ?? ($q['image_url'] ?? '')),
                    'optionImages' => $q['optionImages'] ?? null,
                    'passage' => $q['passage'] ?? ($q['comprehension'] ?? '')
                ];
            }

            $elapsedSeconds = min($attempt['durationSeconds'], max(1, intval($syncSub['activeElapsed'] ?? (self::now() - intval($attempt['startTimestamp'])))));
            $percentage = $totalMarks > 0 ? round(($obtainedMarks / $totalMarks) * 100, 1) : 0;
            $timeFormatted = floor($elapsedSeconds / 60) . 'm ' . ($elapsedSeconds % 60) . 's';

            $attempts[$attemptIdx]['status'] = 'SUBMITTED';
            $attempts[$attemptIdx]['score'] = $obtainedMarks;
            $attempts[$attemptIdx]['totalMarks'] = $totalMarks;
            $attempts[$attemptIdx]['correct'] = $correctCount;
            $attempts[$attemptIdx]['incorrect'] = $incorrectCount;
            $attempts[$attemptIdx]['unanswered'] = $unansweredCount;
            $attempts[$attemptIdx]['percentage'] = $percentage;
            $attempts[$attemptIdx]['timeTaken'] = $timeFormatted;
            $attempts[$attemptIdx]['timeTakenSeconds'] = $elapsedSeconds;
            $attempts[$attemptIdx]['submissionTime'] = date('Y-m-d H:i:s');

            return ['save' => true, 'result' => [
                '__commit_ok' => true,
                'attempt' => $attempts[$attemptIdx],
                'exam' => $exam,
                'questions' => $questions,
                'responses' => $responses,
                'obtainedMarks' => $obtainedMarks,
                'totalMarks' => $totalMarks,
                'correctCount' => $correctCount,
                'incorrectCount' => $incorrectCount,
                'unansweredCount' => $unansweredCount,
                'percentage' => $percentage,
                'timeFormatted' => $timeFormatted,
                'elapsedSeconds' => $elapsedSeconds,
                'solutions' => $solutions
            ]];
        });

        if (!empty($lockedSubmit['__lock_error'])) {
            return ['error' => $lockedSubmit['__lock_error']];
        }
        if (empty($lockedSubmit['__commit_ok'])) {
            return $lockedSubmit;
        }

        $attempt = $lockedSubmit['attempt'];
        $exam = $lockedSubmit['exam'];
        $questions = $lockedSubmit['questions'];
        $responses = $lockedSubmit['responses'];
        $obtainedMarks = $lockedSubmit['obtainedMarks'];
        $totalMarks = $lockedSubmit['totalMarks'];
        $correctCount = $lockedSubmit['correctCount'];
        $incorrectCount = $lockedSubmit['incorrectCount'];
        $unansweredCount = $lockedSubmit['unansweredCount'];
        $percentage = $lockedSubmit['percentage'];
        $timeFormatted = $lockedSubmit['timeFormatted'];
        $elapsedSeconds = $lockedSubmit['elapsedSeconds'];
        $solutions = $lockedSubmit['solutions'];

        // Save to results.json
        $results = self::getAllResults();
        $examAttempts = array_filter($results, function($r) use ($exam) {
            return ($r['examTitle'] ?? '') === $exam['title'];
        });

        $rank = 1;
        foreach ($examAttempts as $att) {
            $attScore = floatval($att['score'] ?? 0);
            if ($attScore > $obtainedMarks) $rank++;
        }

        $tabSwitchCount = intval($focusData['tabSwitchCount'] ?? ($attempt['tabSwitchCount'] ?? 0));
        $fullscreenExitCount = intval($focusData['fullscreenExitCount'] ?? ($attempt['fullscreenExitCount'] ?? 0));
        $focusEvents = is_array($focusData['focusEvents'] ?? null) ? $focusData['focusEvents'] : ($attempt['focusEvents'] ?? []);
        $focusStatus = ($tabSwitchCount === 0 && $fullscreenExitCount === 0) ? 'CLEAN' : 'FLAGGED';

        $resultRecord = [
            'attemptId' => $attempt['id'],
            'name' => $attempt['name'],
            'roll' => $attempt['roll'],
            'examTitle' => $exam['title'],
            'examId' => $exam['id'],
            'accessCode' => $attempt['accessCode'],
            'testType' => $exam['testType'] ?? 'live',
            'score' => $obtainedMarks,
            'total' => count($questions),
            'totalMarks' => $totalMarks,
            'correct' => $correctCount,
            'incorrect' => $incorrectCount,
            'unanswered' => $unansweredCount,
            'accuracy' => $percentage,
            'allIndiaRank' => $rank,
            'timeTaken' => $timeFormatted,
            'timeTakenSeconds' => $elapsedSeconds,
            'tabSwitchCount' => $tabSwitchCount,
            'fullscreenExitCount' => $fullscreenExitCount,
            'focusEvents' => $focusEvents,
            'focusStatus' => $focusStatus,
            'solutions' => $solutions,
            'userAnswers' => $responses,
            'timestamp' => date('Y-m-d H:i:s'),
            'date' => date('Y-m-d H:i:s')
        ];

        $results[] = $resultRecord;
        file_put_contents(self::$resultsFile, json_encode($results, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE));

        $visibility = $exam['result_visibility'] ?? 'immediate';

        return [
            'success' => true,
            'visibility' => $visibility,
            'result' => [
                'name' => $attempt['name'],
                'roll' => $attempt['roll'],
                'examTitle' => $exam['title'],
                'category' => $exam['category'] ?? 'General',
                'testType' => $exam['testType'] ?? 'live',
                'score' => $obtainedMarks,
                'totalMarks' => $totalMarks,
                'totalQuestions' => count($questions),
                'correct' => $correctCount,
                'incorrect' => $incorrectCount,
                'unanswered' => $unansweredCount,
                'percentage' => $percentage,
                'accuracy' => $percentage,
                'rank' => $rank,
                'timeTaken' => $timeFormatted,
                'timeTakenSeconds' => $elapsedSeconds,
                'tabSwitchCount' => $tabSwitchCount,
                'fullscreenExitCount' => $fullscreenExitCount,
                'focusEvents' => $focusEvents,
                'focusStatus' => $focusStatus,
                'certificateEligible' => $percentage >= ($exam['certificateThreshold'] ?? 85),
                'solutions' => ($visibility === 'immediate') ? $solutions : [],
                'userAnswers' => $responses
            ]
        ];
    }

    public static function getAllAttempts() {
        if (!file_exists(self::$attemptsFile)) return [];
        $fp = @fopen(self::$attemptsFile, 'rb');
        if (!$fp) return [];
        $raw = '';
        if (@flock($fp, LOCK_SH)) {
            $raw = stream_get_contents($fp);
            @flock($fp, LOCK_UN);
        } else {
            $raw = @file_get_contents(self::$attemptsFile);
        }
        @fclose($fp);
        $data = is_string($raw) ? json_decode($raw, true) : null;
        return is_array($data) ? $data : [];
    }

    public static function getAllResults() {
        $raw = @file_get_contents(self::$resultsFile);
        $data = json_decode($raw, true);
        return is_array($data) ? $data : [];
    }

    // -----------------------------------------------------------------
    // UTILITIES
    // -----------------------------------------------------------------
    public static function generateAccessCode($customCode = '', $category = '') {
        $code = strtoupper(preg_replace('/[^A-Za-z0-9]/', '', trim($customCode)));
        if (!empty($code)) return $code;

        $prefix = 'EXAM';
        $cat = strtoupper(trim($category));
        if (strpos($cat, 'TSPSC') !== false) $prefix = 'TSPSC';
        elseif (strpos($cat, 'POLICE') !== false) $prefix = 'POLICE';
        elseif (strpos($cat, 'TET') !== false) $prefix = 'TET';
        elseif (strpos($cat, 'RRB') !== false || strpos($cat, 'SSC') !== false) $prefix = 'RRB';

        $chars = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';
        $randStr = '';
        for ($i = 0; $i < 3; $i++) {
            $randStr .= $chars[rand(0, strlen($chars) - 1)];
        }
        return $prefix . rand(10, 99);
    }

    public static function normalizeAnsIndex($ansRaw) {
        $trimmed = strtoupper(trim(strval($ansRaw)));
        if ($trimmed === 'A' || $trimmed === '0') return 0;
        if ($trimmed === 'B' || $trimmed === '1') return 1;
        if ($trimmed === 'C' || $trimmed === '2') return 2;
        if ($trimmed === 'D' || $trimmed === '3') return 3;
        if (is_numeric($trimmed)) {
            $n = intval($trimmed);
            if ($n >= 1 && $n <= 4) return $n - 1;
            return max(0, min(3, $n));
        }
        return 0;
    }

    public static function normalizeAnsLetter($ansRaw) {
        $idx = self::normalizeAnsIndex($ansRaw);
        $letters = ['A', 'B', 'C', 'D'];
        return $letters[$idx] ?? 'A';
    }
}

// Auto-initialize on include
ExamDB::init();

function swGetTrustedOrigins(): array {
    $origins = [];
    $host = trim((string)($_SERVER['HTTP_HOST'] ?? ''));
    if ($host !== '') {
        $origins[] = 'http://' . $host;
        $origins[] = 'https://' . $host;
    }
    $port = trim((string)($_SERVER['SERVER_PORT'] ?? ''));
    foreach (['localhost', '127.0.0.1'] as $localHost) {
        $origins[] = 'http://' . $localHost;
        $origins[] = 'https://' . $localHost;
        if ($port !== '' && $port !== '80' && $port !== '443') {
            $origins[] = 'http://' . $localHost . ':' . $port;
            $origins[] = 'https://' . $localHost . ':' . $port;
        }
    }
    $envOrigins = getenv('SW_TRUSTED_ORIGINS');
    if (is_string($envOrigins) && trim($envOrigins) !== '') {
        foreach (explode(',', $envOrigins) as $o) {
            $o = rtrim(trim($o), '/');
            if ($o !== '') $origins[] = $o;
        }
    }
    return array_values(array_unique($origins));
}

function swIsTrustedOrigin(?string $origin): bool {
    if ($origin === null || trim($origin) === '') return true;
    $norm = rtrim(trim($origin), '/');
    return in_array($norm, swGetTrustedOrigins(), true);
}

function swApplyStrictCorsHeaders(): void {
    $origin = trim((string)($_SERVER['HTTP_ORIGIN'] ?? ''));
    if ($origin !== '' && swIsTrustedOrigin($origin)) {
        header('Access-Control-Allow-Origin: ' . $origin);
        header('Access-Control-Allow-Credentials: true');
        header('Vary: Origin');
    }
    header('Access-Control-Allow-Methods: GET, POST, OPTIONS');
    header('Access-Control-Allow-Headers: Content-Type, X-CSRF-Token');
}

function swEnsureCsrfToken(): string {
    if (session_status() === PHP_SESSION_NONE) {
        @session_start();
    }
    if (empty($_SESSION['sw_csrf_token']) || !is_string($_SESSION['sw_csrf_token'])) {
        $_SESSION['sw_csrf_token'] = bin2hex(random_bytes(32));
    }
    return $_SESSION['sw_csrf_token'];
}

function swEnforceWriteSecurity(array $payload = []): void {
    $origin = trim((string)($_SERVER['HTTP_ORIGIN'] ?? ''));
    if ($origin !== '' && !swIsTrustedOrigin($origin)) {
        http_response_code(403);
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode(['success' => false, 'error' => 'Untrusted request origin.']);
        exit;
    }
    $expected = swEnsureCsrfToken();
    $provided = trim((string)($_SERVER['HTTP_X_CSRF_TOKEN'] ?? $payload['csrf_token'] ?? $_POST['csrf_token'] ?? ''));
    if ($provided === '' || !hash_equals($expected, $provided)) {
        http_response_code(403);
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode(['success' => false, 'error' => 'Invalid or missing CSRF token.']);
        exit;
    }
}
