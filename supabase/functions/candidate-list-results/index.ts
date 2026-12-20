import {
  handleCorsPreflight,
  jsonResponse,
  getAdminSupabaseClient,
  requireRole,
} from '../_shared/security.ts';

Deno.serve(async (req: Request) => {
  const preflight = handleCorsPreflight(req);
  if (preflight) return preflight;
  if (req.method !== 'POST') {
    return jsonResponse(req, 405, { success: false, error: 'Method not allowed.' });
  }

  try {
    const body = await req.json().catch(() => ({}));
    const auth = await requireRole(req, 'candidate', body);
    if ('errorResponse' in auth) return auth.errorResponse;

    const adminClient = getAdminSupabaseClient();
    const { data, error } = await adminClient
      .from('results')
      .select('*')
      .ilike('roll', auth.claims.sub)
      .order('created_at', { ascending: false });

    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to load candidate results.' });
    }

    const mapped = (data || []).map((r) => ({
      ...r,
      attemptId: r.attempt_id || r.id,
      examTitle: r.exam_title,
      examId: r.exam_id,
      accessCode: r.access_code,
      totalMarks: r.total_marks || r.total || 10,
      timeTaken: r.time_taken,
      tabSwitchCount: r.tab_switch_count || 0,
      fullscreenExitCount: r.fullscreen_exit_count || 0,
      solutions: Array.isArray(r.solutions) ? r.solutions : [],
    }));

    return jsonResponse(req, 200, { success: true, results: mapped });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Candidate results service error.' });
  }
});
