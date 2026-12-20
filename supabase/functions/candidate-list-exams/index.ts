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
    const { data, error } = await adminClient.rpc('sw_candidate_list_exams_by_roll', {
      p_roll: auth.claims.sub,
    });

    if (error || !data) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to load exams.' });
    }

    const status = data.success ? 200 : 403;
    return jsonResponse(req, status, data as Record<string, unknown>);
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Exam listing service error.' });
  }
});
