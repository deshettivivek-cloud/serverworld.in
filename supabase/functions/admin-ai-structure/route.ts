export const GEOMETRY_TIMEOUT_MS = 60_000;
export const STRUCTURE_TIMEOUT_MS = 140_000;

export interface RoutePdfInput {
  cloudUrl: string;
  cloudSecret?: string;
  pdfBase64: string;
  parser?: string;
  pages?: string;
  useGemini?: boolean;
  model?: string;
  fetchFn?: typeof fetch;
  geometryTimeoutMs?: number;
  structureTimeoutMs?: number;
}

export interface RoutePdfResult {
  status: number;
  body: Record<string, unknown>;
}

export function buildGeometryUrl(cloudUrl: string): string {
  try {
    const u = new URL(cloudUrl);
    u.pathname = '/parse-geometry';
    return u.toString();
  } catch {
    return cloudUrl.replace(/\/[^/?#]*([?#].*)?$/, '/parse-geometry$1');
  }
}

export function getGeometryRejectionReason(summary: unknown, questionsLength: number): string | null {
  if (!summary || typeof summary !== 'object') {
    return 'missing_summary';
  }
  const s = summary as Record<string, unknown>;
  const qCount = typeof s.question_count === 'number' ? s.question_count : 0;
  const answersParsed = typeof s.answers_parsed === 'number' ? s.answers_parsed : -1;
  const answerKey = typeof s.answer_key === 'string' ? s.answer_key : 'present';
  const missing = Array.isArray(s.missing_numbers) ? s.missing_numbers : null;
  const flagged = Array.isArray(s.flagged_question_numbers) ? s.flagged_question_numbers : null;

  if (qCount < 2) {
    return `too_few_questions (${qCount})`;
  }
  if (questionsLength !== qCount) {
    return `question_count_mismatch (${questionsLength}/${qCount})`;
  }
  if (!missing || missing.length > 0) {
    return `missing_numbers (${missing ? missing.length : 'invalid'})`;
  }
  if (!((answersParsed === 0 && answerKey === 'absent') || (answerKey === 'present' && answersParsed >= 0.5 * qCount) || answersParsed === qCount)) {
    return `answers_parsed_mismatch (${answersParsed}/${qCount})`;
  }
  if (!flagged || flagged.length > 0.50 * qCount) {
    return `flagged_exceeds_50pct (${flagged ? flagged.length : 'invalid'}/${qCount})`;
  }
  return null;
}

export function normalizeGeometryQuestion(q: Record<string, unknown>, idx: number): Record<string, unknown> {
  const num = q.num ?? (idx + 1);
  const rawFlags = q.flags as { info?: unknown[]; review?: unknown[] } | unknown[] | undefined;
  const reviewFlags = Array.isArray(rawFlags)
    ? rawFlags.map((f) => String(f))
    : (rawFlags && Array.isArray(rawFlags.review) ? rawFlags.review.map((f) => String(f)) : []);

  const hasReview = reviewFlags.length > 0;
  const existingUnc = (q.uncertainty && typeof q.uncertainty === 'object')
    ? (q.uncertainty as Record<string, unknown>)
    : {};
  const existingSignals = Array.isArray(existingUnc.signals) ? existingUnc.signals : [];
  const signals = existingSignals.length > 0
    ? existingSignals
    : reviewFlags.map((f) => ({
        severity: 'WARNING',
        code: f.toUpperCase(),
        message: f,
      }));

  const baseLevel = typeof existingUnc.level === 'string' ? existingUnc.level : 'OK';
  return {
    ...q,
    num,
    review_status: 'needs_review',
    uncertainty: {
      questionNumber: existingUnc.questionNumber ?? num,
      level: baseLevel === 'CRITICAL' ? 'CRITICAL' : (hasReview ? 'WARNING' : baseLevel),
      needsVisualFallback: hasReview ? true : Boolean(existingUnc.needsVisualFallback),
      signals,
    },
  };
}

export async function routePdfStructuring(input: RoutePdfInput): Promise<RoutePdfResult> {
  const fetchImpl = input.fetchFn ?? fetch;
  const geomTimeoutMs = input.useGemini
    ? Math.max(input.geometryTimeoutMs ?? GEOMETRY_TIMEOUT_MS, 110_000)
    : (input.geometryTimeoutMs ?? GEOMETRY_TIMEOUT_MS);
  const maxStructureTimeoutMs = input.structureTimeoutMs ?? STRUCTURE_TIMEOUT_MS;

  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (input.cloudSecret) {
    headers['Authorization'] = `Bearer ${input.cloudSecret}`;
  }

  // 1. Try geometry-first endpoint (/parse-geometry) with timeout; never call Gemini here.
  const geometryUrl = buildGeometryUrl(input.cloudUrl);
  let fallbackToStructure = false;
  let geometryRejectedReason: string | null = null;
  const geomStartMs = Date.now();
  const geomController = new AbortController();
  const geomTimeoutId = setTimeout(() => geomController.abort(), geomTimeoutMs);
  try {
    const geomRes = await fetchImpl(geometryUrl, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        pdf_base64: input.pdfBase64,
        use_gemini: !!input.useGemini,
        model: input.model || undefined,
      }),
      signal: geomController.signal,
    });

    if (geomRes.status === 401 || geomRes.status === 403) {
      const authText = await geomRes.text().catch(() => '');
      let authParsed: Record<string, unknown> | null = null;
      try {
        authParsed = JSON.parse(authText);
      } catch {
        authParsed = null;
      }
      const detail = authParsed && (authParsed.error || authParsed.detail);
      return {
        status: geomRes.status,
        body: {
          success: false,
          error: typeof detail === 'string'
            ? detail
            : (detail ? JSON.stringify(detail) : `Cloud Geometry VPS auth error (HTTP ${geomRes.status}).`),
        },
      };
    }

    if (geomRes.status === 422) {
      geometryRejectedReason = 'no_text_layer';
      fallbackToStructure = true;
    } else if (geomRes.status !== 200) {
      geometryRejectedReason = `geometry_http_${geomRes.status}`;
      fallbackToStructure = true;
    } else {
      const geomText = await geomRes.text();
      let geomParsed: Record<string, unknown> | null = null;
      try {
        geomParsed = JSON.parse(geomText);
      } catch {
        geomParsed = null;
      }

      if (!geomParsed) {
        geometryRejectedReason = 'geometry_bad_json';
        fallbackToStructure = true;
      } else if (geomParsed.success !== true) {
        geometryRejectedReason = `geometry_http_${geomRes.status}`;
        fallbackToStructure = true;
      } else {
        const rawQuestions = Array.isArray(geomParsed.questions)
          ? (geomParsed.questions as Record<string, unknown>[])
          : [];
        const rejection = getGeometryRejectionReason(geomParsed.summary, rawQuestions.length);
        if (rejection) {
          geometryRejectedReason = rejection;
          fallbackToStructure = true;
        } else {
          const questions = rawQuestions.map((q, idx) => normalizeGeometryQuestion(q, idx));
          return {
            status: 200,
            body: {
              ...geomParsed,
              success: true,
              parser: 'geometry',
              requestedEngine: input.parser || 'mineru',
              actualEngine: 'geometry',
              fallbackReason: 'none',
              extractionVersion: (typeof geomParsed.extractionVersion === 'string' && geomParsed.extractionVersion) ? geomParsed.extractionVersion : '2.1.0-hybrid-page-aware',
              summary: geomParsed.summary ?? null,
              questions,
            },
          };
        }
      }
    }
  } catch (err) {
    geometryRejectedReason = (err instanceof Error && err.name === 'AbortError')
      ? 'geometry_timeout'
      : 'geometry_network_error';
    fallbackToStructure = true;
  } finally {
    clearTimeout(geomTimeoutId);
  }

  // 2. Fallback to existing /structure call (MinerU + optional Gemini behaviour unchanged).
  if (!fallbackToStructure) {
    return { status: 502, body: { success: false, error: 'Unexpected geometry routing state.' } };
  }

  const elapsedGeometryMs = Date.now() - geomStartMs;
  const structureTimeoutMs = Math.min(
    maxStructureTimeoutMs,
    Math.max(30_000, maxStructureTimeoutMs - elapsedGeometryMs),
  );
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), structureTimeoutMs);
  let upstream: Response;
  try {
    upstream = await fetchImpl(input.cloudUrl, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        pdf_base64: input.pdfBase64,
        parser: input.parser || 'mineru',
        pages: input.pages || 'all',
        use_gemini: !!input.useGemini,
        model: input.model || undefined,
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
    const errBody: Record<string, unknown> = {
      success: false,
      error: `Cloud MinerU VPS returned non-JSON response (HTTP ${upstream.status}).`,
    };
    if (geometryRejectedReason) errBody.geometry_rejected_reason = geometryRejectedReason;
    return { status: 502, body: errBody };
  }

  if (!upstream.ok && !parsed.error) {
    const detail = parsed.detail;
    parsed.success = false;
    parsed.error = typeof detail === 'string'
      ? detail
      : (detail ? JSON.stringify(detail) : `Cloud MinerU VPS error (HTTP ${upstream.status}).`);
  }

  if (geometryRejectedReason) {
    parsed.geometry_rejected_reason = geometryRejectedReason;
  }
  parsed.requestedEngine = input.parser || 'mineru';
  parsed.actualEngine = (typeof parsed.actualEngine === 'string' && parsed.actualEngine) ? parsed.actualEngine : (typeof parsed.parser === 'string' ? parsed.parser : 'mineru');
  parsed.fallbackReason = geometryRejectedReason || 'geometry_skipped';
  parsed.extractionVersion = (typeof parsed.extractionVersion === 'string' && parsed.extractionVersion) ? parsed.extractionVersion : '2.1.0-hybrid-page-aware';

  return { status: upstream.status, body: parsed };
}
