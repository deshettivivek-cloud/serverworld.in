// Server World - Supabase Edge Function & Cloud Synchronization Layer
const SUPABASE_URL = 'https://twzjornmyouhwiyhqdol.supabase.co';
const SUPABASE_ANON_KEY = 'sb_publishable_ws4prTv9Gics_fZ1N5TxJw_RkaN3sEU';

let supabaseClient = null;
try {
  if (window.supabase && window.supabase.createClient) {
    supabaseClient = window.supabase.createClient(SUPABASE_URL, SUPABASE_ANON_KEY);
  }
} catch (e) {
  console.warn('Supabase init error:', e);
}

const SW_ADMIN_TOKEN_KEY = 'sw_admin_token';
const SW_CANDIDATE_TOKEN_KEY = 'sw_candidate_token';

function swGetSessionToken(tokenKey) {
  try {
    return (typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(tokenKey) : '') || '';
  } catch (e) {
    return '';
  }
}

function swSetSessionToken(tokenKey, token) {
  try {
    if (typeof sessionStorage === 'undefined') return;
    if (token) sessionStorage.setItem(tokenKey, token);
    else sessionStorage.removeItem(tokenKey);
  } catch (e) {}
}

async function swInvokeEdge(fnName, body = {}, tokenKey = null) {
  if (!supabaseClient || !supabaseClient.functions || typeof supabaseClient.functions.invoke !== 'function') {
    return { success: false, backendUnavailable: true, error: 'Supabase Edge Functions client unavailable.' };
  }
  const headers = {};
  if (tokenKey) {
    const tok = swGetSessionToken(tokenKey);
    if (!tok) {
      return { success: false, unauthorized: true, status: 401, error: 'Authentication required.' };
    }
    headers['x-sw-token'] = tok;
  }
  try {
    const { data, error } = await supabaseClient.functions.invoke(fnName, {
      body: body || {},
      headers
    });
    if (error) {
      const status = (error.context && error.context.status) || error.status || 0;
      let errData = data;
      if (!errData && error.context && typeof error.context.json === 'function') {
        try { errData = await error.context.json(); } catch (parseErr) {}
      }
      if (status === 401 || status === 403) {
        if (tokenKey && status === 401) swSetSessionToken(tokenKey, '');
        return {
          ...(errData && typeof errData === 'object' ? errData : {}),
          success: false,
          unauthorized: status === 401,
          status,
          error: (errData && errData.error) || error.message || 'Session expired or unauthorized.'
        };
      }
      if (errData && typeof errData.success === 'boolean') return errData;
      return { success: false, backendUnavailable: status === 404 || status === 0, status, error: (errData && errData.error) || error.message || 'Edge Function error.' };
    }
    if (data && typeof data.success === 'boolean') {
      return data;
    }
    return { success: false, backendUnavailable: true, error: 'Invalid Edge Function response.' };
  } catch (e) {
    return { success: false, backendUnavailable: true, error: (e && e.message) ? e.message : 'Network error.' };
  }
}

// ==================== ADMIN AUTHENTICATION ====================
async function dbAdminLogin(password) {
  const res = await swInvokeEdge('admin-login', { password: String(password || '').trim() }, null);
  if (res && res.success && res.token) {
    swSetSessionToken(SW_ADMIN_TOKEN_KEY, res.token);
    return { success: true, token: res.token, expiresAt: res.expiresAt };
  }
  return res || { success: false, error: 'Invalid administrator credentials.' };
}

async function dbVerifyAdminPassword(pass) {
  const res = await dbAdminLogin(pass);
  if (res && res.success) return true;
  if (res && res.backendUnavailable && supabaseClient) {
    try {
      const { data, error } = await supabaseClient.rpc('verify_admin_password', { p_pass: pass });
      if (!error && typeof data === 'boolean') return data;
    } catch (e) {}
  }
  return false;
}

function dbAdminLogout() {
  swSetSessionToken(SW_ADMIN_TOKEN_KEY, '');
}

// ==================== COURSES (Public/Catalog Metadata) ====================
async function dbGetCourses() {
  try {
    if (supabaseClient) {
      const { data, error } = await supabaseClient
        .from('courses')
        .select('*')
        .order('created_at', { ascending: true });
      if (data && data.length > 0) {
        localStorage.setItem('sw_courses', JSON.stringify(data));
        return data;
      }
    }
  } catch (e) {
    console.warn('Error fetching courses from cloud:', e);
  }
  return JSON.parse(localStorage.getItem('sw_courses') || '[]');
}

async function dbSaveCourse(course) {
  try {
    if (supabaseClient) {
      await supabaseClient.from('courses').upsert(course);
    }
  } catch (e) {
    console.warn('Error saving course to cloud:', e);
  }
}

async function dbDeleteCourse(id) {
  try {
    if (supabaseClient) {
      await supabaseClient.from('courses').delete().eq('id', id);
    }
  } catch (e) {
    console.warn('Error deleting course from cloud:', e);
  }
}

// ==================== EXAMS (Admin Edge Functions + Candidate Stripping) ====================
function swNormalizeExamRow(ex) {
  if (!ex || typeof ex !== 'object') return ex;
  const copy = { ...ex };
  if (!copy.testType && copy.test_type) copy.testType = copy.test_type;
  if (copy.accessCode === undefined && copy.access_code !== undefined) copy.accessCode = copy.access_code || '';
  if (copy.maxMarks === undefined && copy.max_marks !== undefined) copy.maxMarks = copy.max_marks;
  if (copy.certificateThreshold === undefined && copy.certificate_threshold !== undefined) copy.certificateThreshold = copy.certificate_threshold;
  if (!copy.paperType && copy.paper_type) copy.paperType = copy.paper_type;
  return copy;
}

function swStripExamAnswers(exams) {
  if (!Array.isArray(exams)) return [];
  return exams.map(ex => {
    if (!ex || typeof ex !== 'object') return ex;
    const copy = swNormalizeExamRow(ex);
    if (Array.isArray(copy.questions)) {
      copy.questions = copy.questions.map(q => {
        if (!q || typeof q !== 'object') return q;
        const qCopy = { ...q };
        delete qCopy.ans;
        delete qCopy.correct_answer;
        delete qCopy.correct_text;
        delete qCopy.explanation;
        return qCopy;
      });
    }
    return copy;
  });
}

async function dbGetExams(options = {}) {
  const stripAnswers = !!(options && options.stripAnswers) || (typeof window !== 'undefined' && window.SW_CANDIDATE_PORTAL === true);
  if (stripAnswers) {
    const candRes = await dbCandidateListExams();
    return (candRes && candRes.success && Array.isArray(candRes.exams)) ? candRes.exams : [];
  }
  const res = await swInvokeEdge('admin-list-exams', {}, SW_ADMIN_TOKEN_KEY);
  if (res && res.success && Array.isArray(res.exams)) {
    const norm = res.exams.map(swNormalizeExamRow);
    try { localStorage.setItem('sw_exams', JSON.stringify(norm)); } catch (lsErr) {}
    return norm;
  }
  return [];
}

async function dbUploadExamAsset(examId, dataUrl, filenameHint) {
  const bucket = window.SW_SUPABASE_STORAGE_BUCKET || 'exam-assets';
  if (!supabaseClient || !supabaseClient.storage) {
    return { skipped: true, reason: 'Supabase client storage unavailable.' };
  }
  try {
    const m = String(dataUrl || '').match(/^data:(image\/(?:png|jpeg|jpg));base64,(.+)$/i);
    if (!m) return { skipped: true, reason: 'Invalid image data URI.' };
    const mime = m[1].toLowerCase() === 'image/jpg' ? 'image/jpeg' : m[1].toLowerCase();
    const ext = mime === 'image/png' ? 'png' : 'jpg';
    const binStr = atob(m[2].replace(/\s+/g, ''));
    const bytes = new Uint8Array(binStr.length);
    for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
    const blob = new Blob([bytes], { type: mime });
    let hashHex = '';
    if (window.crypto && window.crypto.subtle) {
      const digest = await window.crypto.subtle.digest('SHA-256', bytes);
      hashHex = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
    } else {
      hashHex = String(Date.now());
    }
    const objPath = `exams/${examId}/${filenameHint || (hashHex + '.' + ext)}`;
    const { data, error } = await supabaseClient.storage.from(bucket).upload(objPath, blob, { contentType: mime, upsert: true });
    if (error) {
      return { skipped: true, error: error.message || String(error) };
    }
    const { data: pubData } = supabaseClient.storage.from(bucket).getPublicUrl(data.path || objPath);
    return { ok: true, url: pubData && pubData.publicUrl ? pubData.publicUrl : objPath, path: objPath };
  } catch (e) {
    return { skipped: true, error: e && e.message ? e.message : String(e) };
  }
}

async function dbSaveExam(exam) {
  const res = await swInvokeEdge('admin-save-exam', { exam }, SW_ADMIN_TOKEN_KEY);
  if (res && res.success) return { success: true, exam: res.exam };
  return { error: { message: (res && res.error) || 'Failed to save exam.' }, unauthorized: !!(res && res.unauthorized) };
}

async function dbDeleteExam(id) {
  return await swInvokeEdge('admin-delete-exam', { examId: id }, SW_ADMIN_TOKEN_KEY);
}

// ==================== CANDIDATE PROFILES (Admin Edge Functions) ====================
async function dbGetProfiles() {
  const res = await swInvokeEdge('admin-list-profiles', {}, SW_ADMIN_TOKEN_KEY);
  if (res && res.success && Array.isArray(res.profiles)) {
    try { localStorage.setItem('sw_profiles', JSON.stringify(res.profiles)); } catch (e) {}
    return res.profiles;
  }
  return [];
}

async function dbSaveProfile(p) {
  return await swInvokeEdge('admin-manage-profiles', { action: 'save', profile: p }, SW_ADMIN_TOKEN_KEY);
}

async function dbBulkSaveProfiles(profiles) {
  return await swInvokeEdge('admin-manage-profiles', { action: 'bulk_save', profiles }, SW_ADMIN_TOKEN_KEY);
}

async function dbDeleteProfile(roll) {
  return await swInvokeEdge('admin-manage-profiles', { action: 'delete', roll }, SW_ADMIN_TOKEN_KEY);
}

// ==================== EXAM RESULTS (Admin Edge Functions) ====================
async function dbGetResults() {
  const res = await swInvokeEdge('admin-list-results', {}, SW_ADMIN_TOKEN_KEY);
  if (res && res.success && Array.isArray(res.results)) {
    try { localStorage.setItem('sw_results', JSON.stringify(res.results)); } catch (e) {}
    return res.results;
  }
  return [];
}

async function dbDeleteResult(attemptId) {
  return await swInvokeEdge('admin-delete-result', { attemptId }, SW_ADMIN_TOKEN_KEY);
}

// ==================== CANDIDATE SECURE EDGE FUNCTIONS ====================
async function dbCandidateLogin(username, password) {
  const res = await swInvokeEdge('candidate-login', {
    username: String(username || '').trim(),
    password: String(password || '')
  }, null);
  if (res && res.success && res.token && res.profile) {
    swSetSessionToken(SW_CANDIDATE_TOKEN_KEY, res.token);
    const { password: _pw, password_hash: _ph, ...safeProfile } = res.profile;
    return { success: true, token: res.token, expiresAt: res.expiresAt, profile: safeProfile };
  }
  return res || { success: false, error: 'Invalid candidate credentials.' };
}

function dbCandidateLogout() {
  swSetSessionToken(SW_CANDIDATE_TOKEN_KEY, '');
}

async function dbCandidateListExams() {
  const res = await swInvokeEdge('candidate-list-exams', {}, SW_CANDIDATE_TOKEN_KEY);
  if (res && res.success && Array.isArray(res.exams)) {
    const safe = swStripExamAnswers(res.exams);
    try { localStorage.setItem('sw_exams', JSON.stringify(safe)); } catch (lsErr) {}
    return { success: true, exams: safe };
  }
  return res || { success: false, backendUnavailable: true, error: 'Secure candidate exam service is unavailable.' };
}

async function dbCandidateStartAttempt(examId, accessCode = '') {
  return await swInvokeEdge('candidate-start-attempt', {
    examId: Number(examId),
    accessCode: String(accessCode || '').trim()
  }, SW_CANDIDATE_TOKEN_KEY);
}

async function dbCandidateSubmitAttempt(payload) {
  if (!payload || !payload.examId || !payload.attemptToken) {
    return { success: false, error: 'Valid examId and attemptToken are required.' };
  }
  return await swInvokeEdge('candidate-submit-attempt', {
    examId: Number(payload.examId),
    attemptToken: String(payload.attemptToken),
    answers: (payload.answers && typeof payload.answers === 'object') ? payload.answers : {},
    tabSwitchCount: Math.max(0, Number(payload.tabSwitchCount || 0)),
    fullscreenExitCount: Math.max(0, Number(payload.fullscreenExitCount || 0)),
    timeTakenSeconds: Math.max(0, Number(payload.timeTakenSeconds || 0))
  }, SW_CANDIDATE_TOKEN_KEY);
}

async function dbCandidateListResults() {
  const res = await swInvokeEdge('candidate-list-results', {}, SW_CANDIDATE_TOKEN_KEY);
  if (res && res.success && Array.isArray(res.results)) {
    try { localStorage.setItem('sw_results', JSON.stringify(res.results)); } catch (e) {}
    return { success: true, results: res.results };
  }
  return res || { success: false, backendUnavailable: true, error: 'Candidate results service unavailable.' };
}

// ==================== SERVICE ENQUIRIES & LEADS ====================
async function dbSaveEnquiry(enquiry) {
  try {
    if (supabaseClient) {
      const { data, error } = await supabaseClient.from('enquiries').insert([enquiry]);
      if (error) console.warn('Error inserting enquiry:', error);
      return data;
    }
  } catch (e) {
    console.warn('Error saving enquiry to cloud:', e);
  }
}

async function dbGetEnquiries() {
  try {
    if (supabaseClient) {
      const { data, error } = await supabaseClient
        .from('enquiries')
        .select('*')
        .order('created_at', { ascending: false });
      if (data && data.length > 0) return data;
    }
  } catch (e) {
    console.warn('Error fetching enquiries from cloud:', e);
  }
  return [];
}

async function dbDeleteEnquiry(id) {
  try {
    if (supabaseClient) {
      await supabaseClient.from('enquiries').delete().eq('id', id);
    }
  } catch (e) {
    console.warn('Error deleting enquiry from cloud:', e);
  }
}
