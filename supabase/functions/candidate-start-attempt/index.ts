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
    const accessCode = String(body.accessCode || body.code || '').trim();
    if (!Number.isFinite(examId) || examId <= 0) {
      return jsonResponse(req, 400, { success: false, error: 'Valid examId is required.' });
    }

    const adminClient = getAdminSupabaseClient();
    const { data, error } = await adminClient.rpc('sw_candidate_start_attempt', {
      p_roll: auth.claims.sub,
      p_exam_id: examId,
      p_access_code: accessCode,
    });

    if (error || !data) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to start examination attempt.' });
    }

    const status = data.success ? 200 : (data.alreadySubmitted ? 409 : 403);
    return jsonResponse(req, status, data as Record<string, unknown>);
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Attempt initialization service error.' });
  }
});
