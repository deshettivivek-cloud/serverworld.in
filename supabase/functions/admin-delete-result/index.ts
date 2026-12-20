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
    const auth = await requireRole(req, 'admin', body);
    if ('errorResponse' in auth) return auth.errorResponse;

    const attemptId = String(body.attemptId || body.id || '').trim();
    if (!attemptId) {
      return jsonResponse(req, 400, { success: false, error: 'attemptId is required.' });
    }

    const adminClient = getAdminSupabaseClient();
    const { error } = await adminClient.from('results').delete().eq('attempt_id', attemptId);
    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to delete result.' });
    }

    return jsonResponse(req, 200, { success: true, deletedAttemptId: attemptId });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Result delete service error.' });
  }
});
