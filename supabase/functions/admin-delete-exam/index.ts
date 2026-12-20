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

    const examId = Number(body.examId || body.id || 0);
    if (!Number.isFinite(examId) || examId <= 0) {
      return jsonResponse(req, 400, { success: false, error: 'Valid examId is required.' });
    }

    const adminClient = getAdminSupabaseClient();
    const { error } = await adminClient.from('exams').delete().eq('id', examId);
    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to delete exam.' });
    }

    return jsonResponse(req, 200, { success: true, deletedId: examId });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Exam delete service error.' });
  }
});
