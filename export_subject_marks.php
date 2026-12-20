<?php
session_start();
$passFile = __DIR__ . '/admin_pass.txt';
$PASS = file_exists($passFile) ? trim(file_get_contents($passFile)) : 'admin123';
$tryPass = trim($_GET['pass'] ?? $_POST['pass'] ?? '');
if (empty($_SESSION['admin']) && !hash_equals($PASS, $tryPass)) {
    http_response_code(403);
    die('Unauthorized. Open admin.php and log in first, then open this page.');
}

$resultsFile = __DIR__ . '/results.json';
$examsFile = __DIR__ . '/exams.json';
if (!file_exists($resultsFile)) {
    die('results.json not found in ' . __DIR__);
}

$results = json_decode(file_get_contents($resultsFile), true);
if (!is_array($results)) $results = [];
$exams = file_exists($examsFile) ? json_decode(file_get_contents($examsFile), true) : [];
if (!is_array($exams)) $exams = [];

$examMap = [];
foreach ($exams as $ex) {
    $examMap[strval($ex['id'] ?? '')] = $ex;
}

function swDetectSubject($s, $qIdx, $totalQ) {
    $hint = strtoupper(trim(($s['topic'] ?? '') . ' ' . ($s['explanation'] ?? '')));
    if (strpos($hint, 'MATH') !== false) return 'Maths';
    if (strpos($hint, 'PHYS') !== false) return 'Physics';
    if (strpos($hint, 'CHEM') !== false) return 'Chemistry';
    if ($totalQ === 75) {
        $n = intval($s['num'] ?? ($qIdx + 1));
        if ($n >= 1 && $n <= 25) return 'Maths';
        if ($n >= 26 && $n <= 50) return 'Physics';
        if ($n >= 51 && $n <= 75) return 'Chemistry';
    }
    return 'Other';
}

function swComputeSubjectBreakdown($res, $examMap) {
    $sols = $res['solutions'] ?? [];
    $ex = $examMap[strval($res['examId'] ?? '')] ?? null;
    if (empty($sols) && $ex && !empty($ex['questions'])) {
        // Fallback if solutions wasn't stored in result
        $uAnswers = $res['userAnswers'] ?? [];
        foreach ($ex['questions'] as $idx => $q) {
            $rawU = $uAnswers[$idx] ?? ($uAnswers[strval($idx)] ?? null);
            if (is_array($rawU) && array_key_exists('selected', $rawU)) $rawU = $rawU['selected'];
            $cIdx = intval($q['ans'] ?? 0);
            $uIdx = ($rawU !== null && $rawU !== '' && is_numeric($rawU)) ? intval($rawU) : null;
            $sols[] = [
                'num' => $idx + 1,
                'isCorrect' => ($uIdx !== null && $uIdx === $cIdx),
                'userAns' => $uIdx,
                'topic' => $q['topic'] ?? '',
                'explanation' => $q['explanation'] ?? ''
            ];
        }
    }

    $totalQ = count($sols);
    $exMax = floatval($ex['maxMarks'] ?? ($res['totalMarks'] ?? ($res['total'] ?? $totalQ)));
    $defaultQMark = ($totalQ > 0 && $exMax > 0 && abs($exMax - ($totalQ * 4)) < 0.01) ? 4.0 : 1.0;

    $sub = [
        'Maths' => ['correct' => 0, 'marks' => 0.0, 'max' => 0.0],
        'Physics' => ['correct' => 0, 'marks' => 0.0, 'max' => 0.0],
        'Chemistry' => ['correct' => 0, 'marks' => 0.0, 'max' => 0.0]
    ];

    foreach ($sols as $idx => $s) {
        $subj = swDetectSubject($s, $idx, $totalQ);
        if (!isset($sub[$subj])) continue;
        $qMark = $defaultQMark;
        if ($ex && isset($ex['questions'][$idx]['marks'])) {
            $qm = floatval($ex['questions'][$idx]['marks']);
            if (!($exMax == 300 && $qm == 1.0)) $qMark = $qm;
        }
        $sub[$subj]['max'] += $qMark;
        if (!empty($s['isCorrect'])) {
            $sub[$subj]['correct']++;
            $sub[$subj]['marks'] += $qMark;
        }
    }

    return [
        'mathsCorrect' => $sub['Maths']['correct'],
        'mathsMarks' => $sub['Maths']['marks'],
        'mathsMax' => $sub['Maths']['max'],
        'physicsCorrect' => $sub['Physics']['correct'],
        'physicsMarks' => $sub['Physics']['marks'],
        'physicsMax' => $sub['Physics']['max'],
        'chemCorrect' => $sub['Chemistry']['correct'],
        'chemMarks' => $sub['Chemistry']['marks'],
        'chemMax' => $sub['Chemistry']['max'],
        'totalScore' => $sub['Maths']['marks'] + $sub['Physics']['marks'] + $sub['Chemistry']['marks'],
        'totalMax' => $sub['Maths']['max'] + $sub['Physics']['max'] + $sub['Chemistry']['max']
    ];
}

// Gather distinct exam titles
$examTitles = [];
foreach ($results as $r) {
    $t = trim($r['examTitle'] ?? '');
    if ($t !== '' && !in_array($t, $examTitles, true)) {
        $examTitles[] = $t;
    }
}

$selectedExam = trim($_GET['exam'] ?? '');
$download = isset($_GET['download']) && $_GET['download'] === '1';

if ($download) {
    $filtered = array_values(array_filter($results, function ($r) use ($selectedExam) {
        if ($selectedExam === '' || strcasecmp($selectedExam, 'ALL') === 0) return true;
        return strcasecmp(trim($r['examTitle'] ?? ''), $selectedExam) === 0;
    }));
    usort($filtered, function ($a, $b) {
        return ($b['score'] ?? 0) <=> ($a['score'] ?? 0);
    });

    $slug = ($selectedExam !== '' && strcasecmp($selectedExam, 'ALL') !== 0)
        ? preg_replace('/[^A-Za-z0-9_-]/', '_', $selectedExam)
        : 'All_Exams';
    $filename = 'Subject_Wise_Marks_' . $slug . '_' . date('Y-m-d_His') . '.csv';

    header('Content-Type: text/csv; charset=UTF-8');
    header('Content-Disposition: attachment; filename="' . $filename . '"');
    echo "\xEF\xBB\xBF"; // UTF-8 BOM for Excel

    $out = fopen('php://output', 'w');
    fputcsv($out, [
        'Rank', 'Roll Number', 'Student Name', 'Exam Title', 'Exam Date',
        'Maths Correct', 'Maths Marks',
        'Physics Correct', 'Physics Marks',
        'Chemistry Correct', 'Chemistry Marks',
        'Total Correct', 'Incorrect', 'Unanswered',
        'Total Score', 'Max Marks', 'Accuracy %', 'Submitted At'
    ]);

    foreach ($filtered as $rankIdx => $r) {
        $bd = swComputeSubjectBreakdown($r, $examMap);
        $totalScore = $bd['totalMax'] > 0 ? $bd['totalScore'] : floatval($r['score'] ?? 0);
        $maxMarks = $bd['totalMax'] > 0 ? $bd['totalMax'] : floatval($r['totalMarks'] ?? ($r['total'] ?? 0));
        $exRow = $examMap[strval($r['examId'] ?? '')] ?? null;
        $rawTs = trim($r['submissionTime'] ?? $r['timestamp'] ?? $r['date'] ?? $r['submittedAt'] ?? $r['created_at'] ?? ($exRow['created'] ?? ''));
        $examDate = $rawTs !== '' ? substr($rawTs, 0, 10) : '-';
        fputcsv($out, [
            $rankIdx + 1,
            $r['roll'] ?? '',
            $r['name'] ?? '',
            $r['examTitle'] ?? '',
            $examDate,
            $bd['mathsCorrect'],
            $bd['mathsMarks'],
            $bd['physicsCorrect'],
            $bd['physicsMarks'],
            $bd['chemCorrect'],
            $bd['chemMarks'],
            $r['correct'] ?? ($bd['mathsCorrect'] + $bd['physicsCorrect'] + $bd['chemCorrect']),
            $r['incorrect'] ?? 0,
            $r['unanswered'] ?? 0,
            $totalScore,
            $maxMarks,
            $r['accuracy'] ?? ($r['percentage'] ?? 0),
            $rawTs
        ]);
    }
    fclose($out);
    exit;
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Subject-Wise Marks Export</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; background: #f8fafc; color: #0f172a; padding: 32px; }
  .card { max-width: 720px; margin: 0 auto; background: #fff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 24px; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }
  h2 { margin-top: 0; color: #1e3a8a; }
  select, button { padding: 10px 14px; font-size: 14px; border-radius: 8px; border: 1px solid #cbd5e1; }
  button { background: #16a34a; color: #fff; border: none; font-weight: 700; cursor: pointer; }
  button:hover { background: #15803d; }
  .note { font-size: 13px; color: #475569; margin-top: 14px; }
</style>
</head>
<body>
<div class="card">
  <h2>Subject-Wise Marks Export (Maths / Physics / Chemistry)</h2>
  <form method="get">
    <label for="exam"><b>Select Exam:</b></label><br><br>
    <select name="exam" id="exam" style="width:100%;margin-bottom:14px">
      <option value="ALL">All Exams (<?= count($results) ?> submissions)</option>
      <?php foreach ($examTitles as $t): ?>
        <option value="<?= htmlspecialchars($t) ?>" <?= strcasecmp($selectedExam, $t) === 0 ? 'selected' : '' ?>><?= htmlspecialchars($t) ?></option>
      <?php endforeach; ?>
    </select>
    <input type="hidden" name="download" value="1">
    <button type="submit">Download Subject-Wise Excel (.csv)</button>
  </form>
  <p class="note">Read-only export from <code>results.json</code> &amp; <code>exams.json</code> (Maths: Q1–25, Physics: Q26–50, Chemistry: Q51–75). Delete this file after downloading if no longer needed.</p>
</div>
</body>
</html>
