/**
 * Synthetic assertion scaling benchmark across sizes 1, 5, 10, 25, 50, 100, 250.
 * Compares strictly sequential execution against Pinball's default two-phase
 * concurrent verify() (and PR #20-style nested-state barriered waves for nested_state).
 *
 * Usage:
 *   ASSERT_BENCH_SAMPLES=5 ASSERT_BENCH_LATENCY_MS=5 \
 *   ASSERT_BENCH_OUT=perf/runs/.../synthetic_scaling.json \
 *     pnpm exec playwright test perf/scripts/bench_assertions.spec.mjs
 */
import { createServer } from 'node:http';
import { writeFileSync, mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { performance } from 'node:perf_hooks';
import { chromium } from '@playwright/test';
import { test, observe, verify, sequence } from 'pinball-runtime';

const samples = Number(process.env.ASSERT_BENCH_SAMPLES ?? '5');
const latencyMs = Number(process.env.ASSERT_BENCH_LATENCY_MS ?? '5');
const useBrowser = process.env.ASSERT_BENCH_NO_BROWSER !== '1';
const outPath = process.env.ASSERT_BENCH_OUT ?? '';
const counts = [1, 5, 10, 25, 50, 100, 250];
const maxCount = Math.max(...counts);

function summarize(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  const median = sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  const p95Idx = Math.min(sorted.length - 1, Math.floor(0.95 * (sorted.length - 1)));
  return {
    samples: sorted.length,
    min_ms: +sorted[0].toFixed(2),
    median_ms: +median.toFixed(2),
    p95_ms: +sorted[p95Idx].toFixed(2),
    max_ms: +sorted[sorted.length - 1].toFixed(2),
  };
}

function meta(id) {
  return {
    id,
    phrase: id,
    origin: { file: 'bench.pinball', line: 1, column: 1 },
    source: { file: 'bench.toml', line: 1, column: 1 },
  };
}

async function timeFn(fn, warmups = 1) {
  for (let i = 0; i < warmups; i += 1) await fn();
  const times = [];
  for (let i = 0; i < samples; i += 1) {
    const t0 = performance.now();
    await fn();
    times.push(performance.now() - t0);
  }
  return summarize(times);
}

// Emulates PR #20's barriered wave executor (polled wave -> opaque mixed nested state -> unpolled wave)
// purely for apples-to-apples comparison inside the benchmark.
async function runBarrieredLegacy(specs, fn) {
  const t0 = performance.now();
  await fn(specs);
  return performance.now() - t0;
}

test('synthetic assertion scaling benchmark (1, 5, 10, 25, 50, 100, 250)', async () => {
  test.setTimeout(300000);
  const suiteStart = performance.now();
  const server = createServer((req, res) => {
    if (req.url === '/bench') {
      const items = Array.from({ length: maxCount }, (_, i) =>
        `<button type="button" data-testid="item-${i}" aria-label="Item ${i}">Item ${i}</button>`
      ).join('\n');
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(`<!doctype html><html><head><title>Assertion Bench</title></head><body><h1>Dashboard</h1><main>${items}</main></body></html>`);
      return;
    }
    setTimeout(() => {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ ok: true, path: req.url, label: 'value' }));
    }, latencyMs);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const baseURL = 'http://127.0.0.1:' + server.address().port;

  let browser;
  let page;
  if (useBrowser) {
    try {
      browser = await chromium.launch({ headless: true });
      page = await browser.newPage();
      await page.goto(baseURL + '/bench');
    } catch (err) {
      console.error('Browser benchmark skipped:', err.message);
      page = undefined;
    }
  }

  let totalSeqMedianMs = 0;
  let totalParMedianMs = 0;
  const results = {
    config: {
      samples,
      http_latency_ms: latencyMs,
      browser: Boolean(page),
      counts,
      node_version: process.version,
    },
    http_distinct: {},
    http_mixed_state: {},
    http_nested_state: {},
    http_failing_immediate: {},
    http_failing_polled: {},
    browser_visible_role: {},
    browser_visible_testid: {},
    browser_mixed_state: {},
    browser_nested_state: {},
    totals: {},
  };

  const recordPair = (bucket, n, seq, par, extra = {}) => {
    totalSeqMedianMs += seq.median_ms;
    totalParMedianMs += par.median_ms;
    bucket[n] = {
      sequential: seq,
      concurrent: par,
      speedup: +(seq.median_ms / par.median_ms).toFixed(2),
      concurrent_ms_per_check: +(par.median_ms / n).toFixed(2),
      ...extra,
    };
  };

  const runExpectFail = (fn) => fn().then(
    () => { throw new Error('expected failure'); },
    () => undefined,
  );

  try {
    const httpCtx = { baseURL, httpURL: baseURL };
    for (const n of counts) {
      // 1. Distinct HTTP reads (unpolled, passing)
      const httpSpecs = Array.from({ length: n }, (_, i) => ({
        ...meta(`http-${i}`),
        read: { op: 'http.read', path: `/item/${i}`, field: '/ok' },
        compare: { equals: true },
      }));
      const seqHttp = await timeFn(() => sequence('seq-http', httpSpecs.map(spec => () => observe(httpCtx, spec))));
      const parHttp = await timeFn(() => verify('par-http', httpSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) }))));
      recordPair(results.http_distinct, n, seqHttp, parHttp);

      // 2. Mixed HTTP expect ([A, B, C1(wait), C2(wait), D..N]):
      // Under the [A, B, C(wait), D] rule: wave 1 runs [A, B, C1, C2] at t=0, wave 2 runs [D..N].
      // Compare against sequential AND PR #20's 3-wave split ([A, B] -> [C1, C2] -> [D..N]).
      if (n >= 5) {
        const leadSpecs = httpSpecs.slice(0, 2);
        const waitSpecs = httpSpecs.slice(2, 4).map(s => ({ ...s, compare: { equals: true, timeout: 5000 } }));
        const trailSpecs = httpSpecs.slice(4);
        const orderedMix = [...leadSpecs, ...waitSpecs, ...trailSpecs];
        const seqMix = await timeFn(() => sequence('seq-http-mix', orderedMix.map(spec => () => observe(httpCtx, spec))));
        const pr20Mix = await timeFn(async () => {
          await verify('pr20-lead', leadSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })));
          await verify('pr20-wait', waitSpecs.map(spec => ({ mode: 'polled', run: () => observe(httpCtx, spec) })));
          if (trailSpecs.length) {
            await verify('pr20-trail', trailSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })));
          }
        });
        const parMix = await timeFn(() => verify('par-http-mix', [
          ...leadSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })),
          ...waitSpecs.map(spec => ({ mode: 'polled', run: () => observe(httpCtx, spec) })),
          ...trailSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })),
        ]));
        recordPair(results.http_mixed_state, n, seqMix, parMix, {
          pr20_three_wave: pr20Mix,
          speedup_vs_pr20: +(pr20Mix.median_ms / parMix.median_ms).toFixed(2),
        });
      }

      // 3. Nested HTTP state (strictly instant, flat t=0 parallel across parent + child states).
      if (n >= 5) {
        const half = Math.floor(n / 2);
        const childSpecs = httpSpecs.slice(0, half);
        const parentSpecs = httpSpecs.slice(half);
        const seqNested = await timeFn(() => sequence('seq-nested', httpSpecs.map(spec => () => observe(httpCtx, spec))));
        const parNested = await timeFn(() => verify('par-nested', [
          {
            state: 'nested-shell',
            entries: childSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })),
          },
          ...parentSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })),
        ]));
        recordPair(results.http_nested_state, n, seqNested, parNested);
      }

      // 4. Failing immediate HTTP checks (all n fail simultaneously)
      const failImmSpecs = Array.from({ length: n }, (_, i) => ({
        ...meta(`fail-imm-${i}`),
        read: { op: 'http.read', path: `/fail-imm/${i}`, field: '/ok' },
        compare: { equals: false },
      }));
      const seqFailImm = await timeFn(() => runExpectFail(() => sequence('seq-fail-imm', failImmSpecs.map(spec => () => observe(httpCtx, spec)))));
      const parFailImm = await timeFn(() => runExpectFail(() => verify('par-fail-imm', failImmSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(httpCtx, spec) })))));
      recordPair(results.http_failing_immediate, n, seqFailImm, parFailImm);

      // 5. Failing polled HTTP checks (timeout 120ms; cap sequential at n <= 25 so benchmark finishes promptly)
      if (n <= 50) {
        const failPollSpecs = Array.from({ length: n }, (_, i) => ({
          ...meta(`fail-poll-${i}`),
          read: { op: 'http.read', path: `/fail-poll/${i}`, field: '/ok' },
          compare: { equals: false, timeout: 120 },
        }));
        const parFailPoll = await timeFn(
          () => runExpectFail(() => verify('par-fail-poll', failPollSpecs.map(spec => ({ mode: 'polled', run: () => observe(httpCtx, spec) })))),
          0,
        );
        if (n <= 10) {
          const seqFailPoll = await timeFn(
            () => runExpectFail(async () => {
              const errs = [];
              for (const spec of failPollSpecs) {
                try { await observe(httpCtx, spec); } catch (e) { errs.push(e.message); }
              }
              if (errs.length) throw new Error(errs.join('\n'));
            }),
            0,
          );
          recordPair(results.http_failing_polled, n, seqFailPoll, parFailPoll);
        } else {
          results.http_failing_polled[n] = {
            sequential: null,
            concurrent: parFailPoll,
            note: 'Sequential skipped above n=10 (would exceed ~3-6s per sample)',
            concurrent_ms_per_check: +(parFailPoll.median_ms / n).toFixed(2),
          };
        }
      }

      // 6. Real Playwright browser checks
      if (page) {
        const brCtx = { baseURL, httpURL: baseURL, page };
        const roleSpecs = Array.from({ length: n }, (_, i) => ({
          ...meta(`role-${i}`),
          read: { op: 'browser.visible', locator: { role: 'button', name: `Item ${i}` } },
          compare: { equals: true },
        }));
        const seqRole = await timeFn(() => sequence('seq-role', roleSpecs.map(spec => () => observe(brCtx, spec))));
        const parRole = await timeFn(() => verify('par-role', roleSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(brCtx, spec) }))));
        recordPair(results.browser_visible_role, n, seqRole, parRole);

        const tidSpecs = Array.from({ length: n }, (_, i) => ({
          ...meta(`tid-${i}`),
          read: { op: 'browser.visible', locator: { testid: `item-${i}` } },
          compare: { equals: true },
        }));
        const seqTid = await timeFn(() => sequence('seq-tid', tidSpecs.map(spec => () => observe(brCtx, spec))));
        const parTid = await timeFn(() => verify('par-tid', tidSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(brCtx, spec) }))));
        recordPair(results.browser_visible_testid, n, seqTid, parTid);

        if (n >= 5) {
          const titleSpec = { ...meta('title'), read: { op: 'browser.title' }, compare: { contains: 'Assertion Bench', timeout: 5000 } };
          const urlSpec = { ...meta('url'), read: { op: 'browser.url', part: 'pathname' }, compare: { equals: '/bench', timeout: 5000 } };
          const restSpecs = Array.from({ length: n - 2 }, (_, i) => ({
            ...meta(`dom-${i}`),
            read: { op: i % 4 === 0 ? 'browser.enabled' : 'browser.visible', locator: { testid: `item-${i}` } },
            compare: { equals: true },
          }));
          const seqState = await timeFn(() => sequence('seq-br-mix', [titleSpec, urlSpec, ...restSpecs].map(spec => () => observe(brCtx, spec))));
          const parState = await timeFn(() => verify('par-br-mix', [
            { mode: 'polled', run: () => observe(brCtx, titleSpec) },
            { mode: 'polled', run: () => observe(brCtx, urlSpec) },
            ...restSpecs.map(spec => ({ mode: 'unpolled', run: () => observe(brCtx, spec) })),
          ]));
          recordPair(results.browser_mixed_state, n, seqState, parState);

          // Nested browser state (strictly instant, flat t=0 parallel across parent + child states).
          const q = Math.max(1, Math.floor(n / 2));
          const childImm = Array.from({ length: q }, (_, i) => ({ ...meta(`ci-br-${i}`), read: { op: 'browser.visible', locator: { testid: `item-${i}` } }, compare: { equals: true } }));
          const parentImm = Array.from({ length: n - q }, (_, i) => ({ ...meta(`pi-br-${i}`), read: { op: 'browser.visible', locator: { testid: `item-${q + i}` } }, compare: { equals: true } }));
          const allBrNested = [...childImm, ...parentImm];
          const seqBrNested = await timeFn(() => sequence('seq-br-nested', allBrNested.map(spec => () => observe(brCtx, spec))));
          const parBrNested = await timeFn(() => verify('par-br-nested', [
            {
              state: 'signed-in-shell',
              entries: childImm.map(spec => ({ mode: 'unpolled', run: () => observe(brCtx, spec) })),
            },
            ...parentImm.map(spec => ({ mode: 'unpolled', run: () => observe(brCtx, spec) })),
          ]));
          recordPair(results.browser_nested_state, n, seqBrNested, parBrNested);
        }
      }
    }
  } finally {
    if (browser) await browser.close();
    server.close();
  }

  results.totals = {
    sum_sequential_median_ms: +totalSeqMedianMs.toFixed(2),
    sum_concurrent_median_ms: +totalParMedianMs.toFixed(2),
    aggregate_speedup: +(totalSeqMedianMs / totalParMedianMs).toFixed(2),
    benchmark_wall_ms: +(performance.now() - suiteStart).toFixed(2),
  };

  const text = JSON.stringify(results, null, 2);
  if (outPath) {
    mkdirSync(dirname(outPath), { recursive: true });
    writeFileSync(outPath, text + '\n');
  }
  console.log(text);
});
