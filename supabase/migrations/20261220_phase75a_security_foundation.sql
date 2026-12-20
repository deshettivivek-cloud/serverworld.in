-- =====================================================================
-- ServerWorld Phase 7.5A — Secure Supabase Backend Foundation
-- Safe to apply alongside existing frontend; does NOT revoke anon RLS
-- yet (see 20261220_phase75a_rls_lockdown_pending.sql for Phase 7.5B).
-- =====================================================================

-- 1. Login rate-limiting table & helpers
CREATE TABLE IF NOT EXISTS public.auth_rate_limits (
  scope_key TEXT PRIMARY KEY,
  fail_count INT NOT NULL DEFAULT 0,
  window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE FUNCTION public.sw_check_auth_rate_limit(
  p_scope_key TEXT,
  p_max_attempts INT DEFAULT 5,
  p_window_seconds INT DEFAULT 900
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_row RECORD;
  v_elapsed INT;
BEGIN
  SELECT * INTO v_row FROM public.auth_rate_limits WHERE scope_key = p_scope_key;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('allowed', true);
  END IF;
  v_elapsed := EXTRACT(EPOCH FROM (NOW() - v_row.window_started_at))::INT;
  IF v_elapsed >= p_window_seconds THEN
    DELETE FROM public.auth_rate_limits WHERE scope_key = p_scope_key;
    RETURN jsonb_build_object('allowed', true);
  END IF;
  IF v_row.fail_count >= p_max_attempts THEN
    RETURN jsonb_build_object('allowed', false, 'retry_after_seconds', GREATEST(1, p_window_seconds - v_elapsed));
  END IF;
  RETURN jsonb_build_object('allowed', true);
END;
$$;

CREATE OR REPLACE FUNCTION public.sw_record_auth_failure(
  p_scope_key TEXT,
  p_window_seconds INT DEFAULT 900
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  INSERT INTO public.auth_rate_limits (scope_key, fail_count, window_started_at, updated_at)
  VALUES (p_scope_key, 1, NOW(), NOW())
  ON CONFLICT (scope_key) DO UPDATE
    SET fail_count = CASE
      WHEN EXTRACT(EPOCH FROM (NOW() - public.auth_rate_limits.window_started_at)) >= p_window_seconds THEN 1
      ELSE public.auth_rate_limits.fail_count + 1
    END,
    window_started_at = CASE
      WHEN EXTRACT(EPOCH FROM (NOW() - public.auth_rate_limits.window_started_at)) >= p_window_seconds THEN NOW()
      ELSE public.auth_rate_limits.window_started_at
    END,
    updated_at = NOW();
END;
$$;

CREATE OR REPLACE FUNCTION public.sw_clear_auth_rate_limit(p_scope_key TEXT)
RETURNS VOID
LANGUAGE sql
SECURITY DEFINER
SET search_path = public
AS $$
  DELETE FROM public.auth_rate_limits WHERE scope_key = p_scope_key;
$$;

-- 2. Extend candidate_attempts with expires_at
ALTER TABLE public.candidate_attempts
  ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ DEFAULT NULL;

-- 3. Candidate credential verification (Edge Function / service_role only)
CREATE OR REPLACE FUNCTION public.sw_verify_candidate_login(
  p_identifier TEXT,
  p_password TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_profile RECORD;
BEGIN
  SELECT id, name, roll, username, assigned_exam_title, assigned_courses, photo, created, password
  INTO v_profile
  FROM public.profiles
  WHERE LOWER(TRIM(roll)) = LOWER(TRIM(COALESCE(p_identifier, '')))
     OR LOWER(TRIM(username)) = LOWER(TRIM(COALESCE(p_identifier, '')))
  LIMIT 1;

  IF NOT FOUND OR v_profile.password IS DISTINCT FROM COALESCE(p_password, '') THEN
    RETURN jsonb_build_object('success', false, 'error', 'Invalid credentials.');
  END IF;

  RETURN jsonb_build_object(
    'success', true,
    'profile', jsonb_build_object(
      'id', v_profile.id,
      'name', v_profile.name,
      'roll', v_profile.roll,
      'username', v_profile.username,
      'assigned_exam_title', COALESCE(v_profile.assigned_exam_title, 'All Assessments'),
      'assigned_courses', COALESCE(v_profile.assigned_courses, ARRAY['All Assessments']::TEXT[]),
      'photo', COALESCE(v_profile.photo, ''),
      'created', v_profile.created
    )
  );
END;
$$;

-- 4. Candidate exam listing by verified roll (Edge Function / service_role only)
CREATE OR REPLACE FUNCTION public.sw_candidate_list_exams_by_roll(p_roll TEXT)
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
  WHERE LOWER(TRIM(roll)) = LOWER(TRIM(COALESCE(p_roll, '')))
     OR LOWER(TRIM(username)) = LOWER(TRIM(COALESCE(p_roll, '')))
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Candidate profile not found.');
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

-- 5. Server-side attempt initialization (enforces access_code, eligibility, single_attempt)
CREATE OR REPLACE FUNCTION public.sw_candidate_start_attempt(
  p_roll TEXT,
  p_exam_id BIGINT,
  p_access_code TEXT DEFAULT ''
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
  v_in_prog RECORD;
  v_token TEXT;
  v_is_single_attempt BOOLEAN;
  v_dur_mins INT;
BEGIN
  SELECT * INTO v_profile
  FROM public.profiles
  WHERE LOWER(TRIM(roll)) = LOWER(TRIM(COALESCE(p_roll, '')))
     OR LOWER(TRIM(username)) = LOWER(TRIM(COALESCE(p_roll, '')))
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Candidate not found.');
  END IF;

  SELECT * INTO v_exam
  FROM public.exams
  WHERE id = p_exam_id AND UPPER(COALESCE(status, 'LIVE')) = 'LIVE'
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Examination not found or not LIVE.');
  END IF;

  IF NOT (
    COALESCE(v_profile.assigned_exam_title, 'All Assessments') = 'All Assessments'
    OR v_profile.assigned_exam_title = v_exam.title
    OR (v_profile.assigned_courses IS NOT NULL AND ('All Assessments' = ANY(v_profile.assigned_courses) OR v_exam.category = ANY(v_profile.assigned_courses)))
  ) THEN
    RETURN jsonb_build_object('success', false, 'error', 'Candidate is not authorized for this examination.');
  END IF;

  IF COALESCE(NULLIF(TRIM(v_exam.access_code), ''), 'OPEN') <> 'OPEN'
     AND UPPER(TRIM(COALESCE(p_access_code, ''))) <> UPPER(TRIM(v_exam.access_code)) THEN
    RETURN jsonb_build_object('success', false, 'error', 'Invalid examination access code.');
  END IF;

  v_is_single_attempt := (COALESCE(v_exam.test_type, 'live') = 'live') OR COALESCE(v_exam.single_attempt, false);
  IF v_is_single_attempt THEN
    SELECT * INTO v_existing
    FROM public.results
    WHERE exam_id = p_exam_id AND LOWER(TRIM(roll)) = LOWER(TRIM(v_profile.roll))
    LIMIT 1;
    IF FOUND THEN
      RETURN jsonb_build_object('success', false, 'alreadySubmitted', true, 'error', 'You have already submitted this examination.');
    END IF;
  END IF;

  SELECT * INTO v_in_prog
  FROM public.candidate_attempts
  WHERE exam_id = p_exam_id
    AND LOWER(TRIM(candidate_roll)) = LOWER(TRIM(v_profile.roll))
    AND status = 'IN_PROGRESS'
  ORDER BY started_at DESC
  LIMIT 1;

  v_dur_mins := GREATEST(1, COALESCE(v_exam.duration, 15));
  IF FOUND THEN
    v_token := v_in_prog.attempt_token;
  ELSE
    v_token := 'sb_' || extract(epoch from now())::BIGINT || '_' || substr(md5(random()::text), 1, 12);
    INSERT INTO public.candidate_attempts (attempt_token, exam_id, candidate_roll, status, started_at, expires_at)
    VALUES (v_token, p_exam_id, v_profile.roll, 'IN_PROGRESS', NOW(), NOW() + (v_dur_mins || ' minutes')::INTERVAL);
  END IF;

  RETURN jsonb_build_object(
    'success', true,
    'token', v_token,
    'remainingSeconds', v_dur_mins * 60
  );
END;
$$;

-- 6. Server-side attempt submission v2 (requires valid IN_PROGRESS attempt_token + numeric/text grading)
CREATE OR REPLACE FUNCTION public.sw_candidate_submit_attempt_v2(
  p_roll TEXT,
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
  v_attempt RECORD;
  v_existing RECORD;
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
  v_correct_text TEXT;
  v_q_marks NUMERIC;
  v_is_correct BOOLEAN;
  v_solutions JSONB := '[]'::jsonb;
  v_accuracy NUMERIC := 0;
  v_time_text TEXT;
  v_is_single_attempt BOOLEAN;
BEGIN
  SELECT * INTO v_profile
  FROM public.profiles
  WHERE LOWER(TRIM(roll)) = LOWER(TRIM(COALESCE(p_roll, '')))
     OR LOWER(TRIM(username)) = LOWER(TRIM(COALESCE(p_roll, '')))
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Candidate not found.');
  END IF;

  SELECT * INTO v_attempt
  FROM public.candidate_attempts
  WHERE attempt_token = p_attempt_token
  FOR UPDATE;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Invalid or unknown attempt token.');
  END IF;

  IF LOWER(TRIM(v_attempt.candidate_roll)) <> LOWER(TRIM(v_profile.roll))
     OR v_attempt.exam_id <> p_exam_id THEN
    RETURN jsonb_build_object('success', false, 'error', 'Attempt does not belong to this candidate or exam.');
  END IF;

  IF v_attempt.status = 'SUBMITTED' THEN
    RETURN jsonb_build_object('success', false, 'alreadySubmitted', true, 'error', 'Attempt has already been submitted.');
  END IF;

  SELECT * INTO v_exam
  FROM public.exams
  WHERE id = p_exam_id AND UPPER(COALESCE(status, 'LIVE')) = 'LIVE'
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('success', false, 'error', 'Examination not found or not LIVE.');
  END IF;

  v_is_single_attempt := (COALESCE(v_exam.test_type, 'live') = 'live') OR COALESCE(v_exam.single_attempt, false);
  IF v_is_single_attempt THEN
    SELECT * INTO v_existing
    FROM public.results
    WHERE exam_id = p_exam_id AND LOWER(TRIM(roll)) = LOWER(TRIM(v_profile.roll))
    LIMIT 1;
    IF FOUND THEN
      RETURN jsonb_build_object('success', false, 'alreadySubmitted', true, 'error', 'Duplicate submission rejected.');
    END IF;
  END IF;

  v_total_q := jsonb_array_length(COALESCE(v_exam.questions, '[]'::jsonb));
  FOR v_idx IN 0..(GREATEST(v_total_q - 1, -1)) LOOP
    v_q := v_exam.questions -> v_idx;
    v_q_marks := COALESCE((v_q->>'marks')::NUMERIC, 1);
    v_total_marks := v_total_marks + v_q_marks;
    v_correct_idx := COALESCE((v_q->>'ans')::INT, 0);
    v_correct_text := COALESCE(NULLIF(v_q->>'correct_text', ''), v_q->'opts'->>v_correct_idx, '');
    v_user_ans := p_answers ->> (v_idx::TEXT);

    IF v_user_ans IS NULL OR TRIM(v_user_ans) = '' THEN
      v_unanswered := v_unanswered + 1;
      v_is_correct := false;
    ELSIF v_user_ans ~ '^-?\d+$' THEN
      IF (v_user_ans::INT) = v_correct_idx THEN
        v_correct := v_correct + 1;
        v_score := v_score + v_q_marks;
        v_is_correct := true;
      ELSE
        v_incorrect := v_incorrect + 1;
        v_is_correct := false;
      END IF;
    ELSE
      IF regexp_replace(LOWER(TRIM(v_user_ans)), '[^a-z0-9]', '', 'g') = regexp_replace(LOWER(TRIM(v_correct_text)), '[^a-z0-9]', '', 'g')
         AND regexp_replace(LOWER(TRIM(v_user_ans)), '[^a-z0-9]', '', 'g') <> '' THEN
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
        'correctAns', v_correct_text,
        'isCorrect', v_is_correct,
        'explanation', COALESCE(v_q->>'explanation', '')
      )
    );
  END LOOP;

  IF v_total_marks > 0 THEN
    v_accuracy := ROUND((v_score / v_total_marks) * 100, 2);
  END IF;

  v_time_text := (GREATEST(0, COALESCE(p_time_taken_seconds, 0)) / 60)::TEXT || 'm ' || (GREATEST(0, COALESCE(p_time_taken_seconds, 0)) % 60)::TEXT || 's';

  UPDATE public.candidate_attempts
  SET status = 'SUBMITTED', submitted_at = NOW()
  WHERE attempt_token = p_attempt_token;

  INSERT INTO public.results (
    id, attempt_id, name, roll, exam_title, exam_id, access_code,
    score, total, total_marks, accuracy, time_taken,
    tab_switch_count, fullscreen_exit_count, solutions, photo, timestamp
  ) VALUES (
    p_attempt_token, p_attempt_token, v_profile.name, v_profile.roll, v_exam.title, v_exam.id, COALESCE(v_exam.access_code, ''),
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
      'attemptId', p_attempt_token,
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

-- Restrict service-only RPCs so anon/authenticated cannot invoke them directly
REVOKE ALL ON FUNCTION public.sw_check_auth_rate_limit(TEXT, INT, INT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.sw_record_auth_failure(TEXT, INT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.sw_clear_auth_rate_limit(TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.sw_verify_candidate_login(TEXT, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.sw_candidate_list_exams_by_roll(TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.sw_candidate_start_attempt(TEXT, BIGINT, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.sw_candidate_submit_attempt_v2(TEXT, BIGINT, TEXT, JSONB, INT, INT, INT) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.sw_check_auth_rate_limit(TEXT, INT, INT) TO service_role;
GRANT EXECUTE ON FUNCTION public.sw_record_auth_failure(TEXT, INT) TO service_role;
GRANT EXECUTE ON FUNCTION public.sw_clear_auth_rate_limit(TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.sw_verify_candidate_login(TEXT, TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.sw_candidate_list_exams_by_roll(TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.sw_candidate_start_attempt(TEXT, BIGINT, TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.sw_candidate_submit_attempt_v2(TEXT, BIGINT, TEXT, JSONB, INT, INT, INT) TO service_role;
