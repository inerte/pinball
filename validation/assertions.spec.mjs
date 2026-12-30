import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { performance } from 'node:perf_hooks';
import { chromium } from '@playwright/test';
import { test, observe, verify, sequence } from 'pinball-runtime';

function meta(id, line = 1, file = 'test.pinball', semFile = 'sem.toml') {
  return {
    id,
    phrase: id,
    origin: { file, line, column: 3 },
    source: { file: semFile, line, column: 1 },
  };
}

function listen(server) {
  return new Promise(resolve => server.listen(0, '127.0.0.1', () => {
    resolve('http://127.0.0.1:' + server.address().port);
  }));
}

function close(server) {
  return new Promise(resolve => server.close(() => resolve()));
}

test('bare Check[] arrays execute concurrently by default and report failures in source order', async () => {
  let inFlight = 0;
  let maxInFlight = 0;
  const delayCheck = (ms, failMsg) => async () => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise(resolve => setTimeout(resolve, ms));
    inFlight -= 1;
    if (failMsg) throw new Error(failMsg);
  };

  const t0 = performance.now();
  await assert.rejects(
    verify('bare-concurrent', [
      delayCheck(120, 'PINBALL_FAILURE: first at a.pinball:1:1 (a.toml:1:1)'),
      delayCheck(10),
      delayCheck(80, 'PINBALL_FAILURE: third at a.pinball:3:1 (a.toml:3:1)'),
      async () => { throw new Error('PINBALL_FAILURE: fourth-sync at a.pinball:4:1 (a.toml:4:1)'); },
      () => { throw new Error('PINBALL_FAILURE: fifth-immediate-throw at a.pinball:5:1 (a.toml:5:1)'); },
    ]),
    error => {
      const idx = [
        error.message.indexOf('PINBALL_FAILURE: first'),
        error.message.indexOf('PINBALL_FAILURE: third'),
        error.message.indexOf('PINBALL_FAILURE: fourth-sync'),
        error.message.indexOf('PINBALL_FAILURE: fifth-immediate-throw'),
      ];
      assert.ok(idx[0] >= 0 && idx[0] < idx[1] && idx[1] < idx[2] && idx[2] < idx[3], error.message);
      return true;
    },
  );
  const elapsed = performance.now() - t0;
  assert.equal(maxInFlight, 3, `expected all 3 async checks in flight concurrently, got maxInFlight=${maxInFlight}`);
  assert.ok(elapsed < 260, `expected concurrent completion (<260ms), got ${elapsed.toFixed(1)}ms`);
});

test('eventual assertions becoming true at different times settle concurrently', async () => {
  const start = Date.now();
  const readyAt = new Map([['/a', 40], ['/b', 90], ['/c', 140]]);
  const server = createServer((req, res) => {
    const ready = Date.now() - start >= (readyAt.get(req.url) ?? 0);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ready }));
  });
  const baseURL = await listen(server);
  try {
    const ctx = { baseURL, httpURL: baseURL };
    const t0 = performance.now();
    await verify('staggered-eventual', [
      { mode: 'polled', run: () => observe(ctx, { ...meta('a', 1), read: { op: 'http.read', path: '/a', field: '/ready' }, compare: { equals: true, timeout: 1500 } }) },
      { mode: 'polled', run: () => observe(ctx, { ...meta('b', 2), read: { op: 'http.read', path: '/b', field: '/ready' }, compare: { equals: true, timeout: 1500 } }) },
      { mode: 'polled', run: () => observe(ctx, { ...meta('c', 3), read: { op: 'http.read', path: '/c', field: '/ready' }, compare: { equals: true, timeout: 1500 } }) },
    ]);
    const elapsed = performance.now() - t0;
    assert.ok(elapsed < 600, `expected staggered concurrent polling (<600ms), got ${elapsed.toFixed(1)}ms`);
  } finally {
    await close(server);
  }
});

test('expect uses [A, B, C(wait), D] waves: leading instant + waits at t=0, trailing instant after wait', async () => {
  const makeNavApp = (injectAlert) => {
    let settled = false;
    const trigger = () => setTimeout(() => { settled = true; }, 80);
    const page = {
      title: async () => (settled ? 'Onboarding' : 'Sign in'),
      url: () => (settled ? 'http://127.0.0.1:8080/relationship/onboarding' : 'http://127.0.0.1:8080/signin'),
      getByText: text => ({
        isVisible: async () => {
          if (text === 'Submitting...') return !settled; // transient, gone after navigation
          if (text === 'Step 1 of 2') return settled;
          return false;
        },
      }),
      locator: css => ({
        isVisible: async () => {
          if (css === '[role="alert"]') return settled && injectAlert;
          return false;
        },
      }),
    };
    return { ctx: { baseURL: 'http://127.0.0.1:8080', httpURL: 'http://127.0.0.1:8080', page }, trigger };
  };

  // [A(instant), B(instant), C(wait), D(instant), E(instant)]:
  // A & B run at t=0 WITH C(wait) (so A catches "Submitting..." before redirect).
  // D & E run in wave 2 AFTER C(wait) settles (so D sees "Step 1 of 2" on the new page).
  const okApp = makeNavApp(false);
  okApp.trigger();
  await verify('expect-a-b-cwait-d', [
    { mode: 'unpolled', run: () => observe(okApp.ctx, { ...meta('flash-a', 1), read: { op: 'browser.visible', locator: { text: 'Submitting...' } }, compare: { equals: true } }) },
    { mode: 'unpolled', run: () => observe(okApp.ctx, { ...meta('old-title-b', 2), read: { op: 'browser.title' }, compare: { equals: 'Sign in' } }) },
    { mode: 'polled', run: () => observe(okApp.ctx, { ...meta('wait-c', 3), read: { op: 'browser.title' }, compare: { contains: 'Onboarding', timeout: 1500 } }) },
    { mode: 'unpolled', run: () => observe(okApp.ctx, { ...meta('step-one-d', 4), read: { op: 'browser.visible', locator: { text: 'Step 1 of 2' } }, compare: { equals: true } }) },
    { mode: 'unpolled', run: () => observe(okApp.ctx, { ...meta('no-alert-e', 5), read: { op: 'browser.visible', locator: { css: '[role="alert"]' } }, compare: { equals: false } }) },
  ]);

  // Deliberately broken app: alert banner appears ONLY on the destination page.
  // Wave 2 trailing instant check must catch it instead of passing vacuously on /signin!
  const badApp = makeNavApp(true);
  badApp.trigger();
  await assert.rejects(
    verify('expect-alert-defect', [
      { mode: 'polled', run: () => observe(badApp.ctx, { ...meta('page-title', 10), read: { op: 'browser.title' }, compare: { contains: 'Onboarding', timeout: 1500 } }) },
      { mode: 'unpolled', run: () => observe(badApp.ctx, { ...meta('no-alert', 11), read: { op: 'browser.visible', locator: { css: '[role="alert"]' } }, compare: { equals: false } }) },
    ]),
    error => {
      assert.match(error.message, /PINBALL_FAILURE: no-alert at test\.pinball:11:3/);
      assert.match(error.message, /Expected equals false/);
      assert.match(error.message, /Observed true/);
      return true;
    },
  );

  // Multi-wave [A, C1(wait), D, C2(wait), E] executes in 3 waves and reports failures in source order.
  const events = [];
  const mark = (name, ms, fail = false) => async () => {
    events.push(`start:${name}`);
    await new Promise(resolve => setTimeout(resolve, ms));
    events.push(`end:${name}`);
    if (fail) throw new Error(`PINBALL_FAILURE: ${name} at test.pinball:1:1`);
  };
  await assert.rejects(
    verify('three-waves', [
      { mode: 'unpolled', run: mark('A', 20, true) },
      { mode: 'polled', run: mark('C1', 50, true) },
      { mode: 'unpolled', run: mark('D', 20, false) },
      { mode: 'polled', run: mark('C2', 40, true) },
      { mode: 'unpolled', run: mark('E', 10, true) },
    ]),
    error => {
      const idxs = ['A', 'C1', 'C2', 'E'].map(k => error.message.indexOf(`PINBALL_FAILURE: ${k} at`));
      assert.ok(idxs[0] >= 0 && idxs[0] < idxs[1] && idxs[1] < idxs[2] && idxs[2] < idxs[3], error.message);
      return true;
    },
  );
  // Wave 1 (A, C1) finishes before Wave 2 (D, C2) starts; Wave 2 finishes before Wave 3 (E) starts.
  assert.ok(events.indexOf('start:A') < events.indexOf('end:C1'));
  assert.ok(events.indexOf('start:C1') < events.indexOf('end:A'));
  assert.ok(events.indexOf('end:C1') < events.indexOf('start:D'));
  assert.ok(events.indexOf('end:C1') < events.indexOf('start:C2'));
  assert.ok(events.indexOf('end:C2') < events.indexOf('start:E'));

  // 10 consecutive waiting checks run in 1 single parallel wave.
  let maxPolled = 0;
  let inFlight = 0;
  await verify('ten-waits-one-wave', Array.from({ length: 10 }, (_, i) => ({
    mode: 'polled',
    run: async () => {
      inFlight += 1;
      maxPolled = Math.max(maxPolled, inFlight);
      await new Promise(resolve => setTimeout(resolve, 40));
      inFlight -= 1;
    },
  })));
  assert.equal(maxPolled, 10, `expected all 10 consecutive waits in 1 parallel wave, got ${maxPolled}`);
});

test('state is strictly flat t=0 parallel across nested reusable states and reports failures in source order', async () => {
  let inFlight = 0;
  let maxInFlight = 0;
  const track = (ms = 60, failMsg) => async () => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise(resolve => setTimeout(resolve, ms));
    inFlight -= 1;
    if (failMsg) throw new Error(failMsg);
  };

  // Models a 3-level instant state: all 8 leaves start concurrently at t=0.
  await assert.rejects(
    verify('I am on Chat', [
      { mode: 'unpolled', run: track(60) },
      { mode: 'unpolled', run: track(70, 'PINBALL_FAILURE: parent-first at t.pinball:2:1') },
      {
        state: 'signed-in-shell',
        entries: [
          {
            state: 'auth-core',
            entries: [
              { mode: 'unpolled', run: track(60) },
              { mode: 'unpolled', run: track(40, 'PINBALL_FAILURE: grandchild at t.pinball:4:1') },
            ],
          },
          { mode: 'unpolled', run: track(60) },
          { mode: 'unpolled', run: track(50, 'PINBALL_FAILURE: child at t.pinball:6:1') },
        ],
      },
      { mode: 'unpolled', run: track(60) },
      { mode: 'unpolled', run: track(20, 'PINBALL_FAILURE: parent-last at t.pinball:8:1') },
    ]),
    error => {
      const i1 = error.message.indexOf('PINBALL_FAILURE: parent-first');
      const i2 = error.message.indexOf('PINBALL_FAILURE: grandchild');
      const i3 = error.message.indexOf('PINBALL_FAILURE: child');
      const i4 = error.message.indexOf('PINBALL_FAILURE: parent-last');
      assert.ok(i1 >= 0 && i2 > i1 && i3 > i2 && i4 > i3, error.message);
      return true;
    },
  );
  assert.equal(maxInFlight, 8, `expected all 8 checks across 3 levels to run concurrently at t=0, got ${maxInFlight}`);
});

test('transient and disappearing elements obey eventual and immediate semantics', async () => {
  let stage = 'transient';
  const page = {
    getByTestId: id => ({
      isVisible: async () => {
        if (id === 'flash') return stage === 'transient';
        if (id === 'gone') return false;
        return stage === 'settled';
      },
    }),
  };
  const ctx = { baseURL: 'http://127.0.0.1:8080', httpURL: 'http://127.0.0.1:8080', page };

  // Pure immediate check catches transient element while it is still present.
  await verify('transient-immediate', [
    { mode: 'unpolled', run: () => observe(ctx, { ...meta('flash-now', 1), read: { op: 'browser.visible', locator: { testid: 'flash' } }, compare: { equals: true } }) },
  ]);

  // Eventual check waiting for disappearance succeeds once transient element vanishes.
  const vanishTimer = setTimeout(() => { stage = 'settled'; }, 70);
  try {
    await verify('disappearing-eventual', [
      { mode: 'polled', run: () => observe(ctx, { ...meta('flash-gone', 2), read: { op: 'browser.visible', locator: { testid: 'flash' } }, compare: { equals: false, timeout: 1000 } }) },
      { mode: 'polled', run: () => observe(ctx, { ...meta('settled-in', 3), read: { op: 'browser.visible', locator: { testid: 'settled' } }, compare: { equals: true, timeout: 1000 } }) },
    ]);
  } finally {
    clearTimeout(vanishTimer);
  }

  // Element that disappeared permanently fails eventual visibility check.
  await assert.rejects(
    verify('permanently-gone', [
      { mode: 'polled', run: () => observe(ctx, { ...meta('gone', 4), read: { op: 'browser.visible', locator: { testid: 'gone' } }, compare: { equals: true, timeout: 120 } }) },
    ]),
    /PINBALL_FAILURE: gone at test\.pinball:4:3/,
  );
});

test('timeout aborts in-flight HTTP, guest adapter, and mock reads and leaks zero observations', async () => {
  let httpCalls = 0;
  let guestCalls = 0;
  let mockCalls = 0;
  const server = createServer((req, res) => {
    if (req.url === '/slow') httpCalls += 1;
    else if (req.url === '/operation') guestCalls += 1;
    else if (req.url === '/query') mockCalls += 1;
    const t = setTimeout(() => {
      if (!res.writableEnded) {
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end(JSON.stringify(req.url === '/query' ? { requests: [] } : { value: true, ok: true }));
      }
    }, 900);
    res.on('close', () => clearTimeout(t));
  });
  const baseURL = await listen(server);
  try {
    const ctx = { baseURL, httpURL: baseURL, guestAdapter: baseURL, mockControl: baseURL };
    const t0 = performance.now();
    await assert.rejects(
      verify('timeout-abort', [
        { mode: 'polled', run: () => observe(ctx, { ...meta('slow-http', 1), read: { op: 'http.read', path: '/slow', field: '/ok', timeout: 2000 }, compare: { equals: true, timeout: 150 } }) },
        { mode: 'polled', run: () => observe(ctx, { ...meta('slow-sqlite', 2), read: { op: 'sqlite.read', sql: 'SELECT 1', timeout: 2000 }, compare: { equals: true, timeout: 150 } }) },
        { mode: 'polled', run: () => observe(ctx, { ...meta('slow-mock', 3), read: { op: 'mock.count', service: 'api', path: '/x' }, compare: { equals: 1, timeout: 150 } }) },
      ]),
      error => {
        assert.match(error.message, /PINBALL_FAILURE: slow-http/);
        assert.match(error.message, /PINBALL_FAILURE: slow-sqlite/);
        assert.match(error.message, /PINBALL_FAILURE: slow-mock/);
        return true;
      },
    );
    const elapsed = performance.now() - t0;
    assert.ok(elapsed < 450, `expected prompt abort near 150ms, got ${elapsed.toFixed(1)}ms`);
    const snapshot = { httpCalls, guestCalls, mockCalls };
    await new Promise(resolve => setTimeout(resolve, 250));
    assert.deepEqual({ httpCalls, guestCalls, mockCalls }, snapshot, 'leaked observation after verify() exited');

    // Sibling settlement: fast failure must NOT allow verify() to return while slow sibling is still running.
    let siblingDone = false;
    await assert.rejects(
      verify('wait-for-sibling', [
        async () => { throw new Error('PINBALL_FAILURE: fast-fail at t.pinball:10:1'); },
        async () => {
          await new Promise(resolve => setTimeout(resolve, 120));
          siblingDone = true;
        },
      ]),
      /fast-fail/,
    );
    assert.equal(siblingDone, true, 'verify() returned before sibling observation finished');
  } finally {
    await close(server);
  }
});

test('http.read honors explicit timeout above 1000ms within a larger compare.timeout', async () => {
  const server = createServer((_req, res) => {
    setTimeout(() => {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok' }));
    }, 1150);
  });
  const baseURL = await listen(server);
  try {
    const ctx = { baseURL, httpURL: baseURL };
    await observe(ctx, {
      ...meta('slow-but-allowed', 1),
      read: { op: 'http.read', path: '/auth', field: '/status', timeout: 3000 },
      compare: { equals: 'ok', timeout: 5000 },
    });
  } finally {
    await close(server);
  }
});

test('repeated identical reads are NOT deduplicated and observe changing values across adapters', async () => {
  let httpSeq = 0;
  let sqliteSeq = 0;
  let fsSeq = 0;
  const server = createServer((req, res) => {
    if (req.url === '/counter') {
      httpSeq += 1;
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ n: httpSeq }));
      return;
    }
    if (req.url === '/operation') {
      let body = '';
      req.on('data', chunk => { body += chunk; });
      req.on('end', () => {
        const op = JSON.parse(body);
        res.writeHead(200, { 'content-type': 'application/json' });
        if (op.op === 'sqlite.read') {
          sqliteSeq += 1;
          res.end(JSON.stringify({ value: sqliteSeq }));
        } else {
          fsSeq += 1;
          res.end(JSON.stringify({ value: `v${fsSeq}` }));
        }
      });
      return;
    }
    res.writeHead(404);
    res.end();
  });
  const baseURL = await listen(server);
  try {
    const ctx = { baseURL, httpURL: baseURL, guestAdapter: baseURL };
    // Identical HTTP reads returning 1 and 2 must BOTH execute (no unsafe dedupe).
    await assert.rejects(
      verify('http-no-dedupe', [
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('http-r1', 1), read: { op: 'http.read', path: '/counter', field: '/n' }, compare: { equals: 1 } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('http-r2', 2), read: { op: 'http.read', path: '/counter', field: '/n' }, compare: { equals: 1 } }) },
      ]),
      error => {
        assert.match(error.message, /Observed 2/);
        return true;
      },
    );
    assert.equal(httpSeq, 2);

    // Identical SQLite reads must BOTH execute.
    await assert.rejects(
      verify('sqlite-no-dedupe', [
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('sql-r1', 3), read: { op: 'sqlite.read', sql: 'SELECT next()' }, compare: { equals: 1 } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('sql-r2', 4), read: { op: 'sqlite.read', sql: 'SELECT next()' }, compare: { equals: 1 } }) },
      ]),
      /Observed 2/,
    );
    assert.equal(sqliteSeq, 2);

    // Identical FS reads must BOTH execute.
    await assert.rejects(
      verify('fs-no-dedupe', [
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('fs-r1', 5), read: { op: 'fs.text', path: 'state.txt' }, compare: { equals: 'v1' } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('fs-r2', 6), read: { op: 'fs.text', path: 'state.txt' }, compare: { equals: 'v1' } }) },
      ]),
      /Observed "v2"/,
    );
    assert.equal(fsSeq, 2);

    // Identical browser.text reads must BOTH execute.
    let domSeq = 0;
    const page = {
      getByTestId: () => ({
        innerText: async () => `count-${++domSeq}`,
      }),
    };
    await assert.rejects(
      verify('dom-no-dedupe', [
        { mode: 'unpolled', run: () => observe({ baseURL, httpURL: baseURL, page }, { ...meta('dom-r1', 7), read: { op: 'browser.text', locator: { testid: 'counter' } }, compare: { equals: 'count-1' } }) },
        { mode: 'unpolled', run: () => observe({ baseURL, httpURL: baseURL, page }, { ...meta('dom-r2', 8), read: { op: 'browser.text', locator: { testid: 'counter' } }, compare: { equals: 'count-1' } }) },
      ]),
      /Observed "count-2"/,
    );
    assert.equal(domSeq, 2);
  } finally {
    await close(server);
  }
});

test('all observation adapters (HTTP, SQLite, FS, mock, multi-read, browser) pass and catch defects', async ({ request }) => {
  const server = createServer((req, res) => {
    if (req.url === '/ok') {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ balance: 1250 }));
      return;
    }
    if (req.url === '/text') {
      res.writeHead(200, { 'content-type': 'text/plain' });
      res.end('hello world');
      return;
    }
    if (req.url === '/operation') {
      let body = '';
      req.on('data', chunk => { body += chunk; });
      req.on('end', () => {
        const op = JSON.parse(body);
        const map = { 'sqlite.read': 42, 'fs.exists': true, 'fs.text': 'receipt', 'fs.size': 128, 'fs.modified': 1700000000 };
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ value: map[op.op] }));
      });
      return;
    }
    if (req.url === '/query') {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({
        requests: [{ status: 200, path: '/v1/chat', headers: { 'Content-Type': 'application/json' }, body_json: { msg: 'hi' } }],
      }));
      return;
    }
    res.writeHead(404);
    res.end();
  });
  const baseURL = await listen(server);
  try {
    const page = {
      request,
      title: async () => 'Dashboard',
      url: () => baseURL + '/home?tab=1',
      getByTestId: id => ({
        innerText: async () => (id === 'bal' ? '$12.50' : 'wrong'),
        inputValue: async () => 'alice',
        getAttribute: async name => (name === 'data-state' ? 'ready' : null),
        isEnabled: async () => true,
        isVisible: async () => true,
      }),
    };
    const ctx = { baseURL, httpURL: baseURL, guestAdapter: baseURL, mockControl: baseURL, page };
    await verify('all-adapters-pass', [
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('http-status'), read: { op: 'http.read', path: '/ok', result: 'status' }, compare: { equals: 200 } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('http-text'), read: { op: 'http.read', path: '/text', result: 'text' }, compare: { contains: 'hello' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('sqlite'), read: { op: 'sqlite.read', sql: 'SELECT 42' }, compare: { equals: 42 } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('fs-exists'), read: { op: 'fs.exists', path: 'a.txt' }, compare: { equals: true } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('fs-text'), read: { op: 'fs.text', path: 'a.txt' }, compare: { equals: 'receipt' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('fs-size'), read: { op: 'fs.size', path: 'a.txt' }, compare: { equals: 128 } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('fs-mod'), read: { op: 'fs.modified', path: 'a.txt' }, compare: { greater_than: 1000 } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('mock-cnt'), read: { op: 'mock.count', service: 'ai', path: '/v1/chat' }, compare: { equals: 1 } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('mock-req'), read: { op: 'mock.request', service: 'ai', part: 'body', field: '/msg' }, compare: { equals: 'hi' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('mock-hdr'), read: { op: 'mock.request', service: 'ai', part: 'headers', field: 'content-type' }, compare: { equals: 'application/json' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('br-title'), read: { op: 'browser.title' }, compare: { equals: 'Dashboard' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('br-url'), read: { op: 'browser.url', part: 'pathname' }, compare: { equals: '/home' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('br-val'), read: { op: 'browser.value', locator: { testid: 'name' } }, compare: { equals: 'alice' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('br-attr'), read: { op: 'browser.attribute', locator: { testid: 'card' }, name: 'data-state' }, compare: { equals: 'ready' } }) },
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('br-en'), read: { op: 'browser.enabled', locator: { testid: 'btn' } }, compare: { equals: true } }) },
      {
        mode: 'unpolled',
        run: () => observe(ctx, {
          ...meta('multi-balance'),
          reads: {
            display: { op: 'browser.text', locator: { testid: 'bal' } },
            server: { op: 'http.read', path: '/ok', field: '/balance' },
          },
          compare: { left: 'display', right: 'server', equals: 0, scale: 2, prefix: '$' },
        }),
      },
    ]);

    // Verify broken app fails across adapters simultaneously.
    await assert.rejects(
      verify('all-adapters-fail', [
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('bad-http', 1), read: { op: 'http.read', path: '/ok', field: '/balance' }, compare: { equals: 999 } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('bad-sql', 2), read: { op: 'sqlite.read', sql: 'SELECT 42' }, compare: { equals: 7 } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('bad-fs', 3), read: { op: 'fs.text', path: 'a.txt' }, compare: { equals: 'missing' } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('bad-mock', 4), read: { op: 'mock.count', service: 'ai' }, compare: { equals: 5 } }) },
      ]),
      error => {
        const ids = ['bad-http', 'bad-sql', 'bad-fs', 'bad-mock'].map(id => error.message.indexOf(`PINBALL_FAILURE: ${id}`));
        assert.ok(ids.every(i => i >= 0) && ids[0] < ids[1] && ids[1] < ids[2] && ids[2] < ids[3], error.message);
        return true;
      },
    );
  } finally {
    await close(server);
  }
});

test('large assertion groups (100 failing-scattered and 250 passing) stay deterministic', async () => {
  const pass250 = Array.from({ length: 250 }, (_, i) => async () => {
    await new Promise(resolve => setTimeout(resolve, i % 5));
  });
  await verify('pass-250', pass250);

  const failingIndices = [3, 17, 29, 44, 51, 63, 72, 85, 91, 99];
  const failSet = new Set(failingIndices);
  const group100 = Array.from({ length: 100 }, (_, i) => async () => {
    // Deliberately reverse delays so late indices finish earliest.
    await new Promise(resolve => setTimeout(resolve, (100 - i) % 17));
    if (failSet.has(i)) throw new Error(`PINBALL_FAILURE: check-${String(i).padStart(2, '0')} at bulk.pinball:${i + 1}:1 (bulk.toml:1:1)`);
  });
  await assert.rejects(
    verify('fail-100', group100),
    error => {
      const positions = failingIndices.map(i => error.message.indexOf(`PINBALL_FAILURE: check-${String(i).padStart(2, '0')}`));
      for (let k = 0; k < positions.length; k += 1) {
        assert.ok(positions[k] >= 0, `missing failure ${failingIndices[k]}`);
        if (k > 0) assert.ok(positions[k] > positions[k - 1], `out of source order at index ${k}: ${error.message}`);
      }
      return true;
    },
  );
});

test('cold n=250 concurrent HTTP burst avoids ECONNRESET and aborts queued guest reads on timeout', async () => {
  // Fresh server with zero warm keep-alive sockets stresses OS listen backlog (macOS somaxconn=128).
  const httpServer = createServer((req, res) => {
    setTimeout(() => {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ ok: true, id: req.url }));
    }, 5);
  });
  const httpURL = await listen(httpServer);
  try {
    const ctx = { baseURL: httpURL, httpURL };
    const checks = Array.from({ length: 250 }, (_, i) => ({
      mode: 'unpolled',
      run: () => observe(ctx, {
        ...meta(`cold-http-${i}`, i + 1),
        read: { op: 'http.read', path: `/cold/${i}`, field: '/ok' },
        compare: { equals: true },
      }),
    }));
    await verify('cold-http-250', checks);
  } finally {
    await close(httpServer);
  }

  // Fill guestAdapter semaphore (limit=16) with slow reads and verify queued items abort cleanly at deadline.
  let seen = 0;
  let inFlight = 0;
  let maxInFlight = 0;
  const guestServer = createServer((_req, res) => {
    seen += 1;
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    let released = false;
    const release = () => {
      if (!released) {
        released = true;
        inFlight -= 1;
      }
    };
    const t = setTimeout(() => {
      if (!res.writableEnded) {
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ value: true }));
      }
      release();
    }, 800);
    res.on('close', () => {
      clearTimeout(t);
      release();
    });
  });
  const guestURL = await listen(guestServer);
  try {
    const ctx = { baseURL: guestURL, httpURL: guestURL, guestAdapter: guestURL };
    const t0 = performance.now();
    // Hold all 16 slots for 250ms while queued waiters (i >= 16) abort deterministically at 80ms.
    await assert.rejects(
      verify('queued-guest-abort-30', Array.from({ length: 30 }, (_, i) => ({
        mode: 'polled',
        run: () => observe(ctx, {
          ...meta(`guest-q-${i}`, i + 1),
          read: { op: 'sqlite.read', sql: 'SELECT 1', timeout: 2000 },
          compare: { equals: true, timeout: i < 16 ? 250 : 80 },
        }),
      }))),
      /PINBALL_FAILURE: guest-q-0/,
    );
    const elapsed = performance.now() - t0;
    assert.ok(elapsed < 600, `expected queued abort near 250ms, got ${elapsed.toFixed(1)}ms`);
    assert.ok(maxInFlight <= 16, `expected peak in-flight <= 16, got ${maxInFlight}`);
    assert.ok(seen <= 16, `expected queued waiters to abort before acquiring a slot, saw ${seen}`);
    const seenAfter = seen;
    await new Promise(resolve => setTimeout(resolve, 150));
    assert.equal(seen, seenAfter, 'expected zero leaked requests after verify() exited');
  } finally {
    await close(guestServer);
  }
});

test('sequence() keeps actions strictly sequential', async () => {
  const order = [];
  await sequence('ordered-actions', [
    async () => { order.push('start-1'); await new Promise(resolve => setTimeout(resolve, 30)); order.push('end-1'); },
    async () => { order.push('start-2'); await new Promise(resolve => setTimeout(resolve, 10)); order.push('end-2'); },
  ]);
  assert.deepEqual(order, ['start-1', 'end-1', 'start-2', 'end-2']);
});

test('real Chromium DOM transitions, transient elements, and broken alerts (skipped if no browser)', async () => {
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
  } catch {
    test.skip(true, 'Chromium binary not installed in this environment');
    return;
  }
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><head><title>Start</title></head><body>
      <div data-testid="flash">Saving...</div>
      <div id="app">Loading</div>
      <script>
        setTimeout(() => {
          document.title = 'Settled';
          const f = document.querySelector('[data-testid="flash"]');
          if (f) f.remove();
          document.querySelector('#app').innerHTML =
            '<h1>Ready</h1><button data-testid="ok-btn">Continue</button><div role="alert">Injected defect</div>';
        }, 90);
      </script>
    </body></html>`);
    const ctx = { baseURL: 'http://127.0.0.1', httpURL: 'http://127.0.0.1', page };

    // Transient element visible immediately while page is still "Start".
    await verify('chromium-transient', [
      { mode: 'unpolled', run: () => observe(ctx, { ...meta('flash'), read: { op: 'browser.visible', locator: { testid: 'flash' } }, compare: { equals: true } }) },
    ]);

    // Mixed block waits for title "Settled" and flash removal, then catches the alert defect on the settled page.
    await assert.rejects(
      verify('chromium-settled-defect', [
        { mode: 'polled', run: () => observe(ctx, { ...meta('title', 1), read: { op: 'browser.title' }, compare: { equals: 'Settled', timeout: 2000 } }) },
        { mode: 'polled', run: () => observe(ctx, { ...meta('flash-gone', 2), read: { op: 'browser.visible', locator: { testid: 'flash' } }, compare: { equals: false, timeout: 2000 } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('ok-btn', 3), read: { op: 'browser.enabled', locator: { testid: 'ok-btn' } }, compare: { equals: true } }) },
        { mode: 'unpolled', run: () => observe(ctx, { ...meta('no-alert', 4), read: { op: 'browser.visible', locator: { css: '[role="alert"]' } }, compare: { equals: false } }) },
      ]),
      error => {
        assert.match(error.message, /PINBALL_FAILURE: no-alert/);
        assert.doesNotMatch(error.message, /PINBALL_FAILURE: ok-btn/);
        assert.doesNotMatch(error.message, /PINBALL_FAILURE: title/);
        return true;
      },
    );
  } finally {
    await browser.close();
  }
});
