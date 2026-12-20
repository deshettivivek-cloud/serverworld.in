import {
  handleCorsPreflight,
  jsonResponse,
  getAdminSupabaseClient,
  signSessionToken,
  checkRateLimit,
  recordRateLimitFailure,
  clearRateLimit,
} from '../_shared/security.ts';

Deno.serve(async (req: Request) => {
  const preflight = handleCorsPreflight(req);
  if (preflight) return preflight;
  if (req.method !== 'POST') {
    return jsonResponse(req, 405, { success: false, error: 'Method not allowed.' });
  }

  try {
    const body = await req.json().catch(() => ({}));
    const password = typeof body.password === 'string' ? body.password.trim() : '';
    if (!password) {
      return jsonResponse(req, 400, { success: false, error: 'Password is required.' });
    }

    const adminClient = getAdminSupabaseClient();
    const clientIp = (req.headers.get('x-forwarded-for') || 'unknown').split(',')[0].trim();
    const scopeKey = `admin_login:${clientIp}`;

    const rl = await checkRateLimit(adminClient, scopeKey, 5, 900);
    if (!rl.allowed) {
      return jsonResponse(req, 429, {
        success: false,
        error: 'Too many failed login attempts. Please try again later.',
        retryAfterSeconds: rl.retryAfterSeconds || 900,
      });
    }

    let isValid = false;
    const { data: rpcValid, error: rpcErr } = await adminClient.rpc('verify_admin_password', { p_pass: password });
    if (!rpcErr && typeof rpcValid === 'boolean') {
      isValid = rpcValid;
    } else {
      const { data: row } = await adminClient
        .from('admin_settings')
        .select('value')
        .eq('key', 'admin_password')
        .single();
      if (row && typeof row.value === 'string' && row.value.length > 0) {
        isValid = row.value === password;
      }
    }

    if (!isValid) {
      await recordRateLimitFailure(adminClient, scopeKey, 900);
      return jsonResponse(req, 401, { success: false, error: 'Invalid administrator credentials.' });
    }

    await clearRateLimit(adminClient, scopeKey);
    const { token, expiresAt } = await signSessionToken('admin', 'admin', 7200);
    return jsonResponse(req, 200, {
      success: true,
      role: 'admin',
      token,
      expiresAt,
    });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Authentication service error.' });
  }
});
