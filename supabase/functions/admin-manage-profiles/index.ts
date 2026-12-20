import {
  handleCorsPreflight,
  jsonResponse,
  getAdminSupabaseClient,
  requireRole,
} from '../_shared/security.ts';

function sanitizeProfile(p: Record<string, unknown>): Record<string, unknown> {
  const { password: _pw, password_hash: _ph, ...safe } = p;
  return safe;
}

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

    const op = String(body.action || 'save').toLowerCase();
    const adminClient = getAdminSupabaseClient();

    if (op === 'delete') {
      const roll = String(body.roll || '').trim();
      if (!roll) {
        return jsonResponse(req, 400, { success: false, error: 'Candidate roll is required.' });
      }
      const { error } = await adminClient.from('profiles').delete().eq('roll', roll);
      if (error) {
        return jsonResponse(req, 500, { success: false, error: 'Failed to delete candidate profile.' });
      }
      return jsonResponse(req, 200, { success: true, deletedRoll: roll });
    }

    const candidates: Record<string, unknown>[] = op === 'bulk_save' && Array.isArray(body.profiles)
      ? body.profiles
      : (body.profile && typeof body.profile === 'object' ? [body.profile] : []);

    if (candidates.length === 0) {
      return jsonResponse(req, 400, { success: false, error: 'Candidate profile data is required.' });
    }

    const rows = [];
    for (const p of candidates) {
      const roll = String(p.roll || p.username || '').trim();
      const name = String(p.name || '').trim();
      if (!roll || !name) {
        return jsonResponse(req, 400, { success: false, error: 'Each candidate requires name and roll.' });
      }
      const row: Record<string, unknown> = {
        id: String(p.id || `cand_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
        name,
        roll,
        username: String(p.username || roll).trim(),
        assigned_exam_title: String(p.assigned_exam_title || 'All Assessments'),
        assigned_courses: Array.isArray(p.assigned_courses) ? p.assigned_courses : ['All Assessments'],
        photo: String(p.photo || ''),
        created: String(p.created || new Date().toISOString().replace('T', ' ').slice(0, 19)),
      };
      if (typeof p.password === 'string' && p.password.length > 0) {
        row.password = p.password;
      }
      rows.push(row);
    }

    const { data, error } = await adminClient
      .from('profiles')
      .upsert(rows, { onConflict: 'roll' })
      .select('id, name, roll, username, assigned_exam_title, assigned_courses, photo, created, created_at');

    if (error) {
      return jsonResponse(req, 500, { success: false, error: 'Failed to save candidate profile(s).' });
    }

    return jsonResponse(req, 200, {
      success: true,
      profiles: (data || []).map((r) => sanitizeProfile(r as Record<string, unknown>)),
    });
  } catch {
    return jsonResponse(req, 500, { success: false, error: 'Profile management service error.' });
  }
});
