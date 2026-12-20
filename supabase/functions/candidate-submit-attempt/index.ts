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

    const examId = Number(body.examId || 0);
    const attemptToken = String(body.attemptToken || '').trim();
    const answers = (body.answers && typeof body.answers === 'object') ? body.answers as Record<string, unknown> : {};
    const tabSwitchCount = Math.max(0, Number(body.tabSwitchCount || 0));
    const fullscreenExitCount = Math.max(0, Number(body.fullscreenExitCount || 0));
    const timeTakenSeconds = Math.max(0, Number(body.timeTakenSeconds || 0));

    if (!Number.isFinite(examId) || examId <= 0 || !attemptToken) {
      return jsonResponse(req, 400, { success: false, error: 'Valid examId and attemptToken are required.' });
    }

    const adminClient = getAdminSupabaseClient();
    const { data, error } = await adminClient.rpc('sw_candidate_submit_attempt_v2', {
      p_roll: auth.claims.sub,
      p_exam_id: examId,
      p_attempt_token: attemptToken,
      p_answers: answers,
      p_tab_switch_count: tabSwitchCount,
      p_fullscreen_exit_count: fullscreenExitCount,
      p_time_taken_seconds: timeTakenSeconds,
    });

    if (error || !data) {
      return jsonResponse(req, 500, { success: false, error: 'Submission service error.' });
    }

    const status = data.success ? 200 : (data.alreadySubmitted ? 409 : 403);
    return jsonResponse(req, status, data as Record<string, unknown>);
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Submission service error.' });
  }
});
