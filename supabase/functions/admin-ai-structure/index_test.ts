import { routePdfStructuring } from './route.ts';

function assertEquals<T>(actual: T, expected: T, msg = ''): void {
  if (actual !== expected) {
    throw new Error(`Expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}. ${msg}`);
  }
}

function assert(cond: unknown, msg: string): void {
  if (!cond) throw new Error(msg);
}

function makeQuestions(count: number, flaggedNums: number[] = []) {
  return Array.from({ length: count }, (_, idx) => {
    const num = idx + 1;
    const isFlagged = flaggedNums.includes(num);
    return {
      num,
      q: `Question ${num}`,
      opts: ['1', '2', '3', '4'],
      ans: 0,
      answer: 1,
      flags: { info: [], review: isFlagged ? ['boundary_fallback'] : [] },
    };
  });
}

function structureSuccessResponse() {
  return new Response(
    JSON.stringify({
      success: true,
      parser: 'mineru',
      questions: [{ num: 1, q: 'Fallback Q1', opts: ['A', 'B', 'C', 'D'], ans: 0 }],
    }),
    { status: 200, headers: { 'Content-Type': 'application/json' } },
  );
}

const BASE_INPUT = {
  cloudUrl: 'https://ai.serverworld.in/structure',
  cloudSecret: 'test-secret',
  pdfBase64: 'JVBERi0xLjQ=',
  parser: 'mineru',
  pages: 'all',
  useGemini: false,
};

Deno.test('1. Geometry 200 valid -> parser geometry, no fallback call', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      return new Response(
        JSON.stringify({
          success: true,
          parser: 'geometry',
          summary: {
            question_count: 4,
            answers_parsed: 4,
            missing_numbers: [],
            flagged_question_numbers: [2],
          },
          questions: makeQuestions(4, [2]),
        }),
        { status: 200 },
      );
    },
  });
  assertEquals(calls.length, 1);
  assert(calls[0].endsWith('/parse-geometry'), `Unexpected URL: ${calls[0]}`);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'geometry');
  assertEquals(res.body.geometry_rejected_reason, undefined);
});

Deno.test('2. Geometry 422 -> fallback, reason no_text_layer', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return new Response(JSON.stringify({ detail: 'No text layer' }), { status: 422 });
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assertEquals(res.body.geometry_rejected_reason, 'no_text_layer');
});

Deno.test('3. Geometry 500 -> fallback, geometry_http_500', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return new Response('Internal Server Error', { status: 500 });
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assertEquals(res.body.geometry_rejected_reason, 'geometry_http_500');
});

Deno.test('4. Geometry 404 with JSON -> fallback, geometry_http_404', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return new Response(JSON.stringify({ detail: 'Not Found' }), { status: 404 });
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assertEquals(res.body.geometry_rejected_reason, 'geometry_http_404');
});

Deno.test('5. Geometry 200 missing_numbers [5] -> fallback with gate reason', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return new Response(
          JSON.stringify({
            success: true,
            summary: {
              question_count: 4,
              answers_parsed: 4,
              missing_numbers: [5],
              flagged_question_numbers: [],
            },
            questions: makeQuestions(4),
          }),
          { status: 200 },
        );
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assert(
    String(res.body.geometry_rejected_reason || '').startsWith('missing_numbers'),
    `Unexpected reason: ${res.body.geometry_rejected_reason}`,
  );
});

Deno.test('6. Geometry 200 flagged_question_numbers > 25% -> fallback', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return new Response(
          JSON.stringify({
            success: true,
            summary: {
              question_count: 4,
              answers_parsed: 4,
              missing_numbers: [],
              flagged_question_numbers: [1, 2],
            },
            questions: makeQuestions(4, [1, 2]),
          }),
          { status: 200 },
        );
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assert(
    String(res.body.geometry_rejected_reason || '').startsWith('flagged_exceeds_25pct'),
    `Unexpected reason: ${res.body.geometry_rejected_reason}`,
  );
});

Deno.test('7. Geometry 200 questions.length != summary.question_count -> fallback', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return new Response(
          JSON.stringify({
            success: true,
            summary: {
              question_count: 4,
              answers_parsed: 4,
              missing_numbers: [],
              flagged_question_numbers: [],
            },
            questions: makeQuestions(3),
          }),
          { status: 200 },
        );
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assert(
    String(res.body.geometry_rejected_reason || '').startsWith('question_count_mismatch'),
    `Unexpected reason: ${res.body.geometry_rejected_reason}`,
  );
});

Deno.test('8. Geometry 401 -> returns 401 and /structure is never called', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      return new Response(JSON.stringify({ detail: 'Missing Bearer token' }), { status: 401 });
    },
  });
  assertEquals(calls.length, 1);
  assertEquals(res.status, 401);
  assertEquals(res.body.success, false);
  assertEquals(res.body.parser, undefined);
});

Deno.test('9. Geometry fetch throws network error -> fallback, geometry_network_error', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    fetchFn: async (url) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        throw new TypeError('Failed to fetch');
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assertEquals(res.body.geometry_rejected_reason, 'geometry_network_error');
});

Deno.test('10. Geometry aborted by timeout -> fallback, geometry_timeout', async () => {
  const calls: string[] = [];
  const res = await routePdfStructuring({
    ...BASE_INPUT,
    geometryTimeoutMs: 25,
    fetchFn: async (url, init) => {
      calls.push(String(url));
      if (String(url).endsWith('/parse-geometry')) {
        return await new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new DOMException('The operation was aborted.', 'AbortError'));
          });
        });
      }
      return structureSuccessResponse();
    },
  });
  assertEquals(calls.length, 2);
  assertEquals(res.status, 200);
  assertEquals(res.body.parser, 'mineru');
  assertEquals(res.body.geometry_rejected_reason, 'geometry_timeout');
});
