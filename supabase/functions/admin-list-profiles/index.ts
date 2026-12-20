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

    const adminClient = getAdminSupabaseClient();
    const { data, error } = await adminClient
      .from('profiles')
      .select('id, name, roll, username, assigned_exam_title, assigned_courses, photo, created, created_at')
      .order('created_at', { ascending: false });

    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to load candidate profiles.' });
    }

    const mapped = (data || []).map((p) => {
      const { password: _pw, password_hash: _ph, ...safe } = p as Record<string, unknown>;
      return {
        ...safe,
        assigned_exam_title: safe.assigned_exam_title || 'All Assessments',
        assigned_courses: safe.assigned_courses || ['All Assessments'],
      };
    });

    return jsonResponse(req, 200, { success: true, profiles: mapped });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Profile list service error.' });
  }
});
