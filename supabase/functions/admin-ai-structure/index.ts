import {
  handleCorsPreflight,
  jsonResponse,
  requireRole,
} from '../_shared/security.ts';
import { routePdfStructuring } from './route.ts';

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

    const cloudUrl = (Deno.env.get('MINERU_CLOUD_URL') || '').trim();
    const cloudSecret = (Deno.env.get('MINERU_CLOUD_SECRET') || '').trim();
    if (!cloudUrl) {
      return jsonResponse(req, 503, {
        success: false,
        worker_available: false,
        error: 'Cloud MinerU VPS endpoint (MINERU_CLOUD_URL) is not configured in Supabase Edge Function secrets.',
      });
    }

    const pdfBase64 = typeof body.pdf_base64 === 'string' ? body.pdf_base64 : '';
    if (!pdfBase64) {
      return jsonResponse(req, 400, { success: false, error: 'Missing pdf_base64 payload.' });
    }

    const result = await routePdfStructuring({
      cloudUrl,
      cloudSecret,
      pdfBase64,
      parser: typeof body.parser === 'string' ? body.parser : undefined,
      pages: typeof body.pages === 'string' ? body.pages : undefined,
      useGemini: !!body.use_gemini,
      model: typeof body.model === 'string' ? body.model : undefined,
    });

    return jsonResponse(req, result.status, result.body);
  } catch (err) {
    const msg = err instanceof Error && err.name === 'AbortError'
      ? 'Cloud MinerU VPS request timed out. Try a smaller page range (e.g. 1-5).'
      : 'Cloud AI structuring proxy error.';
    return jsonResponse(req, 500, { success: false, error: msg });
  }
});
