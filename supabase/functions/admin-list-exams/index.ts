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
      .from('exams')
      .select('*')
      .order('id', { ascending: false });

    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to load exams.' });
    }

    const mapped = (data || []).map((e) => ({
      ...e,
      testType: e.test_type || e.testType || 'live',
      accessCode: e.access_code || e.accessCode || '',
      maxMarks: e.max_marks || e.maxMarks || 100,
      result_visibility: e.result_visibility || 'immediate',
      certificateThreshold: e.certificate_threshold || e.certificateThreshold || 85,
      paperType: e.paper_type || e.paperType || 'interactive',
      questions: Array.isArray(e.questions) ? e.questions : [],
    }));

    return jsonResponse(req, 200, { success: true, exams: mapped });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Exam service error.' });
  }
});
