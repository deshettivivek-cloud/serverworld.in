import { createClient, SupabaseClient } from 'https://esm.sh/@supabase/supabase-js@2';

export interface SessionClaims {
  sub: string;
  role: 'admin' | 'candidate';
  iat: number;
  exp: number;
  jti: string;
}

const DEFAULT_ORIGINS = [
  'https://www.serverworld.in',
  'https://serverworld.in',
];

function getEnv(name: string): string {
  try {
    return (typeof Deno !== 'undefined' && Deno.env ? Deno.env.get(name) : '') ?? '';
  } catch {
    return '';
  }
}

export function isTrustedOrigin(origin: string | null): boolean {
  if (!origin) return true; // same-origin / non-browser curl/server calls
  if (/^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(origin)) return true;
  const extra = getEnv('SW_ALLOWED_ORIGINS')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  const allowed = new Set([...DEFAULT_ORIGINS, ...extra]);
  return allowed.has(origin);
}

export function buildCorsHeaders(req: Request): Record<string, string> {
  const origin = req.headers.get('origin');
  const headers: Record<string, string> = {
    'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type, x-sw-token',
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
    'Vary': 'Origin',
  };
  if (origin && isTrustedOrigin(origin)) {
    headers['Access-Control-Allow-Origin'] = origin;
  }
  return headers;
}

export function handleCorsPreflight(req: Request): Response | null {
  const origin = req.headers.get('origin');
  if (origin && !isTrustedOrigin(origin)) {
    return new Response(JSON.stringify({ success: false, error: 'Untrusted origin.' }), {
      status: 403,
      headers: { 'Content-Type': 'application/json' },
    });
  }
  if (req.method === 'OPTIONS') {
    return new Response('ok', { headers: buildCorsHeaders(req) });
  }
  return null;
}

export function jsonResponse(req: Request, status: number, body: Record<string, unknown>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...buildCorsHeaders(req), 'Content-Type': 'application/json' },
  });
}

export function getAdminSupabaseClient(): SupabaseClient {
  const url = getEnv('SUPABASE_URL');
  const key = getEnv('SUPABASE_SERVICE_ROLE_KEY');
  if (!url || !key) {
    throw new Error('Server configuration missing.');
  }
  return createClient(url, key);
}

function getHmacSecret(): string {
  const secret = getEnv('SW_SESSION_SECRET') || getEnv('SUPABASE_SERVICE_ROLE_KEY');
  if (!secret) throw new Error('Session signing secret unavailable.');
  return secret;
}

function toBase64Url(bytes: Uint8Array): string {
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function fromBase64Url(str: string): Uint8Array {
  const b64 = str.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((str.length + 3) % 4);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

async function importHmacKey(secret: string): Promise<CryptoKey> {
  return await crypto.subtle.importKey(
    'raw',
    new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign', 'verify']
  );
}

export async function signSessionToken(
  sub: string,
  role: 'admin' | 'candidate',
  ttlSeconds = role === 'admin' ? 7200 : 14400
): Promise<{ token: string; expiresAt: number }> {
  const now = Math.floor(Date.now() / 1000);
  const claims: SessionClaims = {
    sub,
    role,
    iat: now,
    exp: now + ttlSeconds,
    jti: crypto.randomUUID(),
  };
  const payloadB64 = toBase64Url(new TextEncoder().encode(JSON.stringify(claims)));
  const key = await importHmacKey(getHmacSecret());
  const sigBuf = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(payloadB64));
  const sigB64 = toBase64Url(new Uint8Array(sigBuf));
  return { token: `${payloadB64}.${sigB64}`, expiresAt: claims.exp };
}

export async function verifySessionToken(
  token: string,
  expectedRole?: 'admin' | 'candidate'
): Promise<SessionClaims | null> {
  if (!token || typeof token !== 'string' || !token.includes('.')) return null;
  const parts = token.split('.');
  if (parts.length !== 2) return null;
  const [payloadB64, sigB64] = parts;
  try {
    const key = await importHmacKey(getHmacSecret());
    const sigBytes = fromBase64Url(sigB64);
    const ok = await crypto.subtle.verify('HMAC', key, sigBytes, new TextEncoder().encode(payloadB64));
    if (!ok) return null;
    const claims = JSON.parse(new TextDecoder().decode(fromBase64Url(payloadB64))) as SessionClaims;
    const now = Math.floor(Date.now() / 1000);
    if (!claims || typeof claims.exp !== 'number' || claims.exp <= now) return null;
    if (claims.role !== 'admin' && claims.role !== 'candidate') return null;
    if (expectedRole && claims.role !== expectedRole) return null;
    return claims;
  } catch {
    return null;
  }
}

export function extractSessionToken(req: Request, body?: Record<string, unknown>): string {
  const swHdr = req.headers.get('x-sw-token') || '';
  if (swHdr.trim()) return swHdr.trim();
  const auth = req.headers.get('authorization') || '';
  if (/^Bearer\s+/i.test(auth)) {
    const tok = auth.replace(/^Bearer\s+/i, '').trim();
    if (tok.includes('.') && tok.split('.').length === 2) return tok;
  }
  if (body && typeof body.sessionToken === 'string' && body.sessionToken.trim()) {
    return body.sessionToken.trim();
  }
  return '';
}

export async function requireRole(
  req: Request,
  role: 'admin' | 'candidate',
  body?: Record<string, unknown>
): Promise<{ claims: SessionClaims } | { errorResponse: Response }> {
  const token = extractSessionToken(req, body);
  if (!token) {
    return { errorResponse: jsonResponse(req, 401, { success: false, error: 'Authentication required.' }) };
  }
  const claims = await verifySessionToken(token);
  if (!claims) {
    return { errorResponse: jsonResponse(req, 401, { success: false, error: 'Invalid or expired session token.' }) };
  }
  if (claims.role !== role) {
    return { errorResponse: jsonResponse(req, 403, { success: false, error: 'Forbidden: insufficient privileges.' }) };
  }
  return { claims };
}

// In-memory fallback rate limiter (complemented by DB RPC when deployed)
const memRateLimits = new Map<string, { count: number; resetAt: number }>();

export async function checkRateLimit(
  adminClient: SupabaseClient,
  scopeKey: string,
  maxAttempts = 5,
  windowSeconds = 900
): Promise<{ allowed: boolean; retryAfterSeconds?: number }> {
  try {
    const { data, error } = await adminClient.rpc('sw_check_auth_rate_limit', {
      p_scope_key: scopeKey,
      p_max_attempts: maxAttempts,
      p_window_seconds: windowSeconds,
    });
    if (!error && data && typeof data.allowed === 'boolean') {
      return { allowed: data.allowed, retryAfterSeconds: data.retry_after_seconds };
    }
  } catch {
    // Fallback to in-memory limiter if RPC is not yet deployed
  }
  const now = Date.now();
  const entry = memRateLimits.get(scopeKey);
  if (entry && entry.resetAt > now) {
    if (entry.count >= maxAttempts) {
      return { allowed: false, retryAfterSeconds: Math.ceil((entry.resetAt - now) / 1000) };
    }
    return { allowed: true };
  }
  memRateLimits.delete(scopeKey);
  return { allowed: true };
}

export async function recordRateLimitFailure(
  adminClient: SupabaseClient,
  scopeKey: string,
  windowSeconds = 900
): Promise<void> {
  try {
    await adminClient.rpc('sw_record_auth_failure', {
      p_scope_key: scopeKey,
      p_window_seconds: windowSeconds,
    });
  } catch {
    // ignore if RPC not deployed
  }
  const now = Date.now();
  const entry = memRateLimits.get(scopeKey);
  if (entry && entry.resetAt > now) {
    entry.count += 1;
  } else {
    memRateLimits.set(scopeKey, { count: 1, resetAt: now + windowSeconds * 1000 });
  }
}

export async function clearRateLimit(adminClient: SupabaseClient, scopeKey: string): Promise<void> {
  try {
    await adminClient.rpc('sw_clear_auth_rate_limit', { p_scope_key: scopeKey });
  } catch {
    // ignore
  }
  memRateLimits.delete(scopeKey);
}
