-- =====================================================================
-- ServerWorld Phase 7.3 — Supabase Server-Side Candidate Security
-- Safe migration: creates candidate_attempts, locks down raw answer-key
-- reads and client-side result inserts via RLS, and provides SECURITY
-- DEFINER RPCs for candidate-list-exams and candidate-submit-attempt.
-- =====================================================================

-- 1. Candidate attempts tracking table (prevents duplicate/forged submissions)
CREATE TABLE IF NOT EXISTS public.candidate_attempts (
  id BIGSERIAL PRIMARY KEY,
  attempt_token TEXT NOT NULL UNIQUE,
  exam_id BIGINT NOT NULL,
  candidate_roll TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'IN_PROGRESS' CHECK (status IN ('IN_PROGRESS', 'SUBMITTED')),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  submitted_at TIMESTAMPTZ DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_candidate_attempts_roll_exam
  ON public.candidate_attempts (LOWER(candidate_roll), exam_id);

-- 2. Enable RLS and revoke direct anonymous answer-key / result-write access
ALTER TABLE public.exams ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.results ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.candidate_attempts ENABLE ROW LEVEL SECURITY;

-- Drop overly permissive anonymous SELECT/INSERT policies on exams & results if present
DROP POLICY IF EXISTS "Allow public read exams" ON public.exams;
DROP POLICY IF EXISTS "Enable read access for all users" ON public.exams;
DROP POLICY IF EXISTS "Allow anon read exams" ON public.exams;

DROP POLICY IF EXISTS "Allow public insert results" ON public.results;
DROP POLICY IF EXISTS "Allow anon insert results" ON public.results;
DROP POLICY IF EXISTS "Enable insert for all users" ON public.results;

-- Deny direct anon/authenticated PostgREST reads on raw exams (answer keys inside questions JSON)
-- Service role (used by Edge Functions) and SECURITY DEFINER RPCs bypass RLS safely.
REVOKE SELECT ON public.exams FROM anon;
REVOKE INSERT, UPDATE ON public.results FROM anon;
REVOKE ALL ON public.candidate_attempts FROM anon, authenticated;

-- 3. Helper: strip answer keys and grading fields from exam questions JSONB
CREATE OR REPLACE FUNCTION public.sw_strip_question_answers(p_questions JSONB)
RETURNS JSONB
LANGUAGE sql
IMMUTABLE
AS $$
  SELECT COALESCE(
    (
      SELECT jsonb_agg(
        (q - 'ans' - 'correct_answer' - 'correct_text' - 'explanation')
      )
      FROM jsonb_array_elements(COALESCE(p_questions, '[]'::jsonb)) AS q
    ),
    '[]'::jsonb
  );
$$;

-- 4. Server-side candidate exam listing (LIVE & authorized exams only, zero answer keys)
CREATE OR REPLACE FUNCTION public.candidate_list_exams(
  p_roll TEXT,
  p_password TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_profile RECORD;
  v_exams JSONB;
BEGIN
  SELECT * INTO v_profile
  FROM public.profiles
  WHERE (LOWER(TRIM(roll)) = LOWER(TRIM(COALESCE(p_roll, '')))
      OR LOWER(TRIM(username)) = LOWER(TRIM(COALESCE(p_roll, ''))))
    AND password = COALESCE(p_password, '')
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Unauthorized candidate credentials.');
  END IF;

  SELECT COALESCE(jsonb_agg(
    jsonb_build_object(
      'id', e.id,
      'title', e.title,
      'category', e.category,
      'testType', COALESCE(e.test_type, 'live'),
      'accessCode', COALESCE(e.access_code, ''),
      'duration', COALESCE(e.duration, 15),
      'maxMarks', COALESCE(e.max_marks, 100),
      'result_visibility', COALESCE(e.result_visibility, 'immediate'),
      'certificateThreshold', COALESCE(e.certificate_threshold, 85),
      'single_attempt', COALESCE(e.single_attempt, true),
      'paperType', COALESCE(e.paper_type, 'interactive'),
      'status', e.status,
      'questions', public.sw_strip_question_answers(e.questions)
    )
    ORDER BY e.id DESC
  ), '[]'::jsonb)
  INTO v_exams
  FROM public.exams e
  WHERE UPPER(COALESCE(e.status, 'LIVE')) = 'LIVE'
    AND (
      COALESCE(v_profile.assigned_exam_title, 'All Assessments') = 'All Assessments'
      OR v_profile.assigned_exam_title = e.title
      OR (
        v_profile.assigned_courses IS NOT NULL
        AND (
          'All Assessments' = ANY(v_profile.assigned_courses)
          OR e.category = ANY(v_profile.assigned_courses)
        )
      )
    );

  RETURN jsonb_build_object('success', true, 'exams', v_exams);
END;
$$;

-- 5. Server-side candidate submission & grading (never trusts client scores)
CREATE OR REPLACE FUNCTION public.candidate_submit_attempt(
  p_roll TEXT,
  p_password TEXT,
  p_exam_id BIGINT,
  p_attempt_token TEXT,
  p_answers JSONB,
  p_tab_switch_count INT DEFAULT 0,
  p_fullscreen_exit_count INT DEFAULT 0,
  p_time_taken_seconds INT DEFAULT 0
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_profile RECORD;
  v_exam RECORD;
  v_existing RECORD;
  v_attempt RECORD;
  v_q JSONB;
  v_idx INT := 0;
  v_total_q INT := 0;
  v_correct INT := 0;
  v_incorrect INT := 0;
  v_unanswered INT := 0;
  v_score NUMERIC := 0;
  v_total_marks NUMERIC := 0;
  v_user_ans TEXT;
  v_correct_idx INT;
  v_q_marks NUMERIC;
  v_is_correct BOOLEAN;
  v_solutions JSONB := '[]'::jsonb;
  v_accuracy NUMERIC := 0;
  v_attempt_id TEXT;
  v_time_text TEXT;
  v_is_single_attempt BOOLEAN;
BEGIN
  -- Authenticate candidate
  SELECT * INTO v_profile
  FROM public.profiles
  WHERE (LOWER(TRIM(roll)) = LOWER(TRIM(COALESCE(p_roll, '')))
      OR LOWER(TRIM(username)) = LOWER(TRIM(COALESCE(p_roll, ''))))
    AND password = COALESCE(p_password, '')
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Unauthorized candidate credentials.');
  END IF;

  -- Load authoritative exam
  SELECT * INTO v_exam
  FROM public.exams
  WHERE id = p_exam_id
    AND UPPER(COALESCE(status, 'LIVE')) = 'LIVE'
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Examination not found or not LIVE.');
  END IF;

  -- Enforce candidate eligibility
  IF NOT (
    COALESCE(v_profile.assigned_exam_title, 'All Assessments') = 'All Assessments'
    OR v_profile.assigned_exam_title = v_exam.title
    OR (
      v_profile.assigned_courses IS NOT NULL
      AND (
        'All Assessments' = ANY(v_profile.assigned_courses)
        OR v_exam.category = ANY(v_profile.assigned_courses)
      )
    )
  ) THEN
    RETURN jsonb_build_object('success', false, 'error', 'Candidate is not authorized for this examination.');
  END IF;

  -- Enforce attempt token ownership if provided
  IF NULLIF(TRIM(COALESCE(p_attempt_token, '')), '') IS NOT NULL THEN
    SELECT * INTO v_attempt
    FROM public.candidate_attempts
    WHERE attempt_token = p_attempt_token
    LIMIT 1;

    IF FOUND THEN
      IF LOWER(TRIM(v_attempt.candidate_roll)) <> LOWER(TRIM(v_profile.roll))
         OR v_attempt.exam_id <> p_exam_id THEN
        RETURN jsonb_build_object('success', false, 'error', 'Attempt does not belong to this candidate or exam.');
      END IF;
      IF v_attempt.status = 'SUBMITTED' THEN
        RETURN jsonb_build_object('success', false, 'alreadySubmitted', true, 'error', 'Attempt has already been submitted.');
      END IF;
    END IF;
  END IF;

  -- Enforce single-attempt rule
  v_is_single_attempt := (COALESCE(v_exam.test_type, 'live') = 'live') OR COALESCE(v_exam.single_attempt, false);
  IF v_is_single_attempt THEN
    SELECT * INTO v_existing
    FROM public.results
    WHERE exam_id = p_exam_id
      AND LOWER(TRIM(roll)) = LOWER(TRIM(v_profile.roll))
    LIMIT 1;

    IF FOUND THEN
      RETURN jsonb_build_object('success', false, 'alreadySubmitted', true, 'error', 'Duplicate submission rejected for single-attempt examination.');
    END IF;
  END IF;

  -- Server-side grading using stored answer keys
  v_total_q := jsonb_array_length(COALESCE(v_exam.questions, '[]'::jsonb));
  FOR v_idx IN 0..(GREATEST(v_total_q - 1, -1)) LOOP
    v_q := v_exam.questions -> v_idx;
    v_q_marks := COALESCE((v_q->>'marks')::NUMERIC, 1);
    v_total_marks := v_total_marks + v_q_marks;
    v_correct_idx := COALESCE((v_q->>'ans')::INT, 0);
    v_user_ans := p_answers ->> (v_idx::TEXT);

    IF v_user_ans IS NULL OR TRIM(v_user_ans) = '' THEN
      v_unanswered := v_unanswered + 1;
      v_is_correct := false;
    ELSE
      IF v_user_ans ~ '^-?\d+$' AND (v_user_ans::INT) = v_correct_idx THEN
        v_correct := v_correct + 1;
        v_score := v_score + v_q_marks;
        v_is_correct := true;
      ELSE
        v_incorrect := v_incorrect + 1;
        v_is_correct := false;
      END IF;
    END IF;

    v_solutions := v_solutions || jsonb_build_array(
      jsonb_build_object(
        'num', v_idx + 1,
        'q', COALESCE(v_q->>'q', ''),
        'opts', COALESCE(v_q->'opts', '[]'::jsonb),
        'userAns', CASE WHEN v_user_ans IS NULL OR TRIM(v_user_ans) = '' THEN NULL ELSE to_jsonb(v_user_ans) END,
        'correctAns', COALESCE((v_q->'opts'->>v_correct_idx), ''),
        'isCorrect', v_is_correct,
        'explanation', COALESCE(v_q->>'explanation', '')
      )
    );
  END LOOP;

  IF v_total_marks > 0 THEN
    v_accuracy := ROUND((v_score / v_total_marks) * 100, 2);
  END IF;

  v_attempt_id := COALESCE(NULLIF(TRIM(COALESCE(p_attempt_token, '')), ''), 'sb_' || extract(epoch from now())::BIGINT || '_' || substr(md5(random()::text), 1, 6));
  v_time_text := (GREATEST(0, COALESCE(p_time_taken_seconds, 0)) / 60)::TEXT || 'm ' || (GREATEST(0, COALESCE(p_time_taken_seconds, 0)) % 60)::TEXT || 's';

  INSERT INTO public.candidate_attempts (attempt_token, exam_id, candidate_roll, status, submitted_at)
  VALUES (v_attempt_id, p_exam_id, v_profile.roll, 'SUBMITTED', NOW())
  ON CONFLICT (attempt_token) DO UPDATE
    SET status = 'SUBMITTED', submitted_at = NOW();

  INSERT INTO public.results (
    id, attempt_id, name, roll, exam_title, exam_id, access_code,
    score, total, total_marks, accuracy, time_taken,
    tab_switch_count, fullscreen_exit_count, solutions, photo, timestamp
  ) VALUES (
    v_attempt_id, v_attempt_id, v_profile.name, v_profile.roll, v_exam.title, v_exam.id, COALESCE(v_exam.access_code, ''),
    v_score, v_total_q, v_total_marks, v_accuracy, v_time_text,
    GREATEST(0, COALESCE(p_tab_switch_count, 0)), GREATEST(0, COALESCE(p_fullscreen_exit_count, 0)),
    CASE WHEN COALESCE(v_exam.result_visibility, 'immediate') = 'hidden' THEN '[]'::jsonb ELSE v_solutions END,
    COALESCE(v_profile.photo, ''),
    to_char(NOW(), 'YYYY-MM-DD HH24:MI:SS')
  );

  RETURN jsonb_build_object(
    'success', true,
    'visibility', COALESCE(v_exam.result_visibility, 'immediate'),
    'result', jsonb_build_object(
      'attemptId', v_attempt_id,
      'name', v_profile.name,
      'roll', v_profile.roll,
      'examTitle', v_exam.title,
      'examId', v_exam.id,
      'score', v_score,
      'total', v_total_q,
      'totalMarks', v_total_marks,
      'correct', v_correct,
      'incorrect', v_incorrect,
      'unanswered', v_unanswered,
      'accuracy', v_accuracy,
      'timeTaken', v_time_text,
      'solutions', CASE WHEN COALESCE(v_exam.result_visibility, 'immediate') = 'hidden' THEN '[]'::jsonb ELSE v_solutions END
    )
  );
END;
$$;

GRANT EXECUTE ON FUNCTION public.candidate_list_exams(TEXT, TEXT) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.candidate_submit_attempt(TEXT, TEXT, BIGINT, TEXT, JSONB, INT, INT, INT) TO anon, authenticated;
