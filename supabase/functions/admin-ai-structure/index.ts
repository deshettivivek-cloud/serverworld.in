import {
  handleCorsPreflight,
  jsonResponse,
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

    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
    };
    if (cloudSecret) {
      headers['Authorization'] = `Bearer ${cloudSecret}`;
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 140_000);
    let upstream: Response;
    try {
      upstream = await fetch(cloudUrl, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          pdf_base64: pdfBase64,
          parser: body.parser || 'mineru',
          pages: body.pages || 'all',
          use_gemini: !!body.use_gemini,
          model: body.model || undefined,
        }),
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timeoutId);
    }

    const upstreamText = await upstream.text();
    let parsed: Record<string, unknown> | null = null;
    try {
      parsed = JSON.parse(upstreamText);
    } catch {
      parsed = null;
    }

    if (!parsed) {
      return jsonResponse(req, 502, {
        success: false,
        error: `Cloud MinerU VPS returned non-JSON response (HTTP ${upstream.status}).`,
      });
    }

    if (!upstream.ok && !parsed.error) {
      const detail = parsed.detail;
      parsed.success = false;
      parsed.error = typeof detail === 'string'
        ? detail
        : (detail ? JSON.stringify(detail) : `Cloud MinerU VPS error (HTTP ${upstream.status}).`);
    }

    return jsonResponse(req, upstream.status, parsed);
  } catch (err) {
    const msg = err instanceof Error && err.name === 'AbortError'
      ? 'Cloud MinerU VPS request timed out. Try a smaller page range (e.g. 1-5).'
      : 'Cloud AI structuring proxy error.';
    return jsonResponse(req, 500, { success: false, error: msg });
  }
});
