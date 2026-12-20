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

    const exam = body.exam;
    if (!exam || typeof exam !== 'object') {
      return jsonResponse(req, 400, { success: false, error: 'Valid exam payload is required.' });
    }
    const title = String(exam.title || '').trim();
    if (!title) {
      return jsonResponse(req, 400, { success: false, error: 'Exam title is required.' });
    }
    if (!Array.isArray(exam.questions)) {
      return jsonResponse(req, 400, { success: false, error: 'Exam questions array is required.' });
    }

    // Preserve all rich question fields (image, content_blocks, options_structured, review_status, subject, passage, visual fallback, OCR metadata)
    const preservedQuestions = exam.questions.map((q: Record<string, unknown>) => ({ ...q }));

    const dbRow = {
      id: exam.id ? Number(exam.id) : Date.now(),
      title,
      category: String(exam.category || 'General'),
      test_type: String(exam.testType || exam.test_type || 'live'),
      access_code: String(exam.accessCode || exam.access_code || ''),
      duration: Number(exam.duration || 15),
      max_marks: Number(exam.maxMarks || exam.max_marks || 100),
      result_visibility: String(exam.result_visibility || 'immediate'),
      certificate_threshold: Number(exam.certificateThreshold || exam.certificate_threshold || 85),
      single_attempt: exam.single_attempt !== false,
      paper_type: String(exam.paperType || exam.paper_type || 'interactive'),
      status: ['LIVE', 'DRAFT', 'CLOSED'].includes(String(exam.status || 'LIVE').toUpperCase())
        ? String(exam.status || 'LIVE').toUpperCase()
        : 'DRAFT',
      questions: preservedQuestions,
    };

    const adminClient = getAdminSupabaseClient();
    const { data, error } = await adminClient
      .from('exams')
      .upsert(dbRow)
      .select()
      .single();

    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to save exam.' });
    }

    return jsonResponse(req, 200, { success: true, exam: data || dbRow });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Exam save service error.' });
  }
});
