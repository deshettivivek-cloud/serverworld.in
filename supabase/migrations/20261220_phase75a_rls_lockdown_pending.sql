-- =====================================================================
-- ServerWorld Phase 7.5A — PENDING RLS LOCKDOWN MIGRATION
-- IMPORTANT: DO NOT APPLY THIS FILE UNTIL Phase 7.5B (Frontend Cutover)
-- AND Edge Function deployment are complete and verified!
-- Applying this before admin.html/student_login.html/candidate_portal.html
-- are cut over to Edge Functions will break direct anon Supabase calls.
-- =====================================================================

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.exams ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.results ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.candidate_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.auth_rate_limits ENABLE ROW LEVEL SECURITY;

-- Remove permissive anonymous policies
DROP POLICY IF EXISTS "Allow public read exams" ON public.exams;
DROP POLICY IF EXISTS "Enable read access for all users" ON public.exams;
DROP POLICY IF EXISTS "Allow anon read exams" ON public.exams;
DROP POLICY IF EXISTS "Allow public read profiles" ON public.profiles;
DROP POLICY IF EXISTS "Enable read access for all users" ON public.profiles;
DROP POLICY IF EXISTS "Allow public read results" ON public.results;
DROP POLICY IF EXISTS "Allow public insert results" ON public.results;
DROP POLICY IF EXISTS "Allow anon insert results" ON public.results;
DROP POLICY IF EXISTS "Enable insert for all users" ON public.results;

-- Revoke all direct anon/authenticated table access to sensitive tables
-- (Edge Functions use service_role, which bypasses RLS safely)
REVOKE ALL ON public.profiles FROM anon, authenticated;
REVOKE ALL ON public.exams FROM anon, authenticated;
REVOKE ALL ON public.results FROM anon, authenticated;
REVOKE ALL ON public.admin_settings FROM anon, authenticated;
REVOKE ALL ON public.candidate_attempts FROM anon, authenticated;
REVOKE ALL ON public.auth_rate_limits FROM anon, authenticated;

-- Also revoke legacy Phase 7.3 public RPCs if present
REVOKE ALL ON FUNCTION public.candidate_list_exams(TEXT, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.candidate_submit_attempt(TEXT, TEXT, BIGINT, TEXT, JSONB, INT, INT, INT) FROM PUBLIC, anon, authenticated;
