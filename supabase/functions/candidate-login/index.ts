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
    const username = String(body.username || body.roll || '').trim();
    const password = String(body.password || '');
    if (!username || !password) {
      return jsonResponse(req, 400, { success: false, error: 'Roll number and password are required.' });
    }

    const adminClient = getAdminSupabaseClient();
    const clientIp = (req.headers.get('x-forwarded-for') || 'unknown').split(',')[0].trim();
    const scopeKey = `cand_login:${clientIp}:${username.toLowerCase()}`;

    const rl = await checkRateLimit(adminClient, scopeKey, 5, 900);
    if (!rl.allowed) {
      return jsonResponse(req, 429, {
        success: false,
        error: 'Too many failed login attempts. Please try again later.',
        retryAfterSeconds: rl.retryAfterSeconds || 900,
      });
    }

    const { data: authRes, error: authErr } = await adminClient.rpc('sw_verify_candidate_login', {
      p_identifier: username,
      p_password: password,
    });

    if (authErr || !authRes || authRes.success !== true || !authRes.profile) {
      await recordRateLimitFailure(adminClient, scopeKey, 900);
      return jsonResponse(req, 401, { success: false, error: 'Invalid Roll Number or Password.' });
    }

    await clearRateLimit(adminClient, scopeKey);
    const prof = authRes.profile as Record<string, unknown>;
    const roll = String(prof.roll || prof.username || username);
    const { token, expiresAt } = await signSessionToken(roll, 'candidate', 14400);

    // Never return password or password_hash to the browser
    const { password: _pw, password_hash: _ph, ...safeProfile } = prof;

    return jsonResponse(req, 200, {
      success: true,
      role: 'candidate',
      token,
      expiresAt,
      profile: safeProfile,
    });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Candidate authentication service error.' });
  }
});
