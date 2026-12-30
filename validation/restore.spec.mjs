import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createServer } from 'node:http';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test, physicalBranches } from 'pinball-runtime';

function sendWsText(socket, text) {
  if (socket.destroyed || !socket.writable) return;
  const payload = Buffer.from(text, 'utf8');
  let header;
  if (payload.length < 126) {
    header = Buffer.from([0x81, payload.length]);
  } else if (payload.length < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(payload.length, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(payload.length), 2);
  }
  socket.write(Buffer.concat([header, payload]));
}

function listen(server) {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve(server.address().port));
  });
}

function closeServer(server) {
  return new Promise(resolve => {
    server.close(() => resolve());
    server.closeAllConnections?.();
  });
}

async function createFakeEnv(options = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'pb-restore-test-'));
  const sockets = new Set();
  const state = {
    versionRequests: 0,
    wsUpgrades: 0,
    readyRequests: 0,
    readyAborted: false,
    adapterRequests: 0,
    restoreRequests: 0,
    restoreCookies: [],
    emulateMediaStarted: 0,
    emulateMediaDone: 0,
    attachToTargetStarted: 0,
    deviceMetricsStarted: 0,
    requestsAfterAbort: 0,
    abortedAt: null,
    workerCommands: [],
    sockets,
  };

  let cdpPort = 0;
  let appPort = 0;

  const cdpServer = createServer((req, res) => {
    if (req.url === '/json/version') {
      state.versionRequests += 1;
      if (state.abortedAt !== null) state.requestsAfterAbort += 1;
      const decision = options.onVersion?.(req, state, cdpPort) ?? {
        status: 200,
        body: {
          Browser: 'Chrome/130.0.0.0',
          webSocketDebuggerUrl: `ws://127.0.0.1:${cdpPort}/devtools/browser/fake`,
        },
      };
      if (decision.delayMs) {
        const timer = setTimeout(() => {
          if (!res.writableEnded) {
            res.writeHead(decision.status, { 'content-type': 'application/json' });
            res.end(JSON.stringify(decision.body));
          }
        }, decision.delayMs);
        req.on('close', () => clearTimeout(timer));
        return;
      }
      res.writeHead(decision.status, { 'content-type': 'application/json' });
      res.end(JSON.stringify(decision.body));
      return;
    }
    res.writeHead(404);
    res.end('not found');
  });

  cdpServer.on('upgrade', (req, socket) => {
    state.wsUpgrades += 1;
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
    socket.once('error', () => sockets.delete(socket));
    const key = req.headers['sec-websocket-key'];
    const accept = createHash('sha1').update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n'
      + 'Upgrade: websocket\r\n'
      + 'Connection: Upgrade\r\n'
      + `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
    );
    let buffer = Buffer.alloc(0);
    socket.on('data', chunk => {
      buffer = Buffer.concat([buffer, chunk]);
      while (buffer.length >= 2) {
        const opcode = buffer[0] & 0x0f;
        const masked = (buffer[1] & 0x80) !== 0;
        let len = buffer[1] & 0x7f;
        let off = 2;
        if (len === 126) {
          if (buffer.length < 4) return;
          len = buffer.readUInt16BE(2);
          off = 4;
        } else if (len === 127) {
          if (buffer.length < 10) return;
          len = Number(buffer.readBigUInt64BE(2));
          off = 10;
        }
        const maskLen = masked ? 4 : 0;
        if (buffer.length < off + maskLen + len) return;
        const mask = masked ? buffer.subarray(off, off + 4) : null;
        const payload = Buffer.from(buffer.subarray(off + maskLen, off + maskLen + len));
        buffer = buffer.subarray(off + maskLen + len);
        if (mask) {
          for (let i = 0; i < payload.length; i += 1) payload[i] ^= mask[i % 4];
        }
        if (opcode === 8) {
          socket.end();
          return;
        }
        if (opcode !== 1) continue;
        const msg = JSON.parse(payload.toString('utf8'));
        const reply = (result = {}) => sendWsText(socket, JSON.stringify({ id: msg.id, sessionId: msg.sessionId, result }));
        if (msg.method === 'Browser.getVersion') {
          reply({ protocolVersion: '1.3', product: 'Chrome/130.0.0.0', userAgent: 'fake-chrome' });
        } else if (msg.method === 'Target.setAutoAttach' && !msg.sessionId) {
          sendWsText(socket, JSON.stringify({
            method: 'Target.attachedToTarget',
            params: {
              sessionId: 'page-1',
              waitingForDebugger: false,
              targetInfo: {
                targetId: 't1',
                type: 'page',
                title: 'Fake App',
                url: `http://127.0.0.1:${appPort}/`,
                attached: true,
                browserContextId: 'ctx-1',
              },
            },
          }));
          reply({});
        } else if (msg.method === 'Page.getFrameTree') {
          reply({
            frameTree: {
              frame: {
                id: 'f1',
                loaderId: 'l1',
                url: `http://127.0.0.1:${appPort}/`,
                securityOrigin: `http://127.0.0.1:${appPort}`,
                mimeType: 'text/html',
              },
            },
          });
        } else if (msg.method === 'Target.getTargetInfo') {
          reply({
            targetInfo: {
              targetId: 't1',
              type: 'page',
              title: 'Fake App',
              url: `http://127.0.0.1:${appPort}/`,
              attached: true,
              browserContextId: 'ctx-1',
            },
          });
        } else if (msg.method === 'Storage.getCookies' || msg.method === 'Network.getCookies') {
          reply({
            cookies: options.cookies ?? [
              {
                name: 'session',
                value: 'ok-cookie',
                domain: '127.0.0.1',
                path: '/',
                expires: -1,
                httpOnly: true,
                secure: false,
                sameSite: 'Lax',
              },
            ],
          });
        } else if (msg.method === 'Target.attachToBrowserTarget') {
          reply({ sessionId: 'browser-session-1' });
        } else if (msg.method === 'Target.attachToTarget') {
          state.attachToTargetStarted += 1;
          const finish = () => reply({ sessionId: 'cdp-session-1' });
          if (options.onAttachToTarget) {
            options.onAttachToTarget(finish, state, socket);
          } else {
            finish();
          }
        } else if (msg.method === 'Emulation.setDeviceMetricsOverride') {
          state.deviceMetricsStarted += 1;
          const finish = () => reply({});
          if (options.onDeviceMetricsOverride) {
            options.onDeviceMetricsOverride(finish, state, socket);
          } else {
            finish();
          }
        } else if (msg.method === 'Emulation.setEmulatedMedia') {
          state.emulateMediaStarted += 1;
          const finish = () => {
            state.emulateMediaDone += 1;
            reply({});
          };
          if (options.onEmulateMedia) {
            options.onEmulateMedia(finish, state, socket);
          } else {
            finish();
          }
        } else {
          reply({});
        }
      }
    });
  });

  const appServer = createServer((req, res) => {
    const respond = (decision) => {
      if (res.writableEnded || res.destroyed) return;
      res.writeHead(decision.status ?? 200, { 'content-type': 'application/json' });
      res.end(decision.body ?? '{"ok":true}');
    };
    if (req.url === '/ready') {
      state.readyRequests += 1;
      if (state.abortedAt !== null) state.requestsAfterAbort += 1;
      req.on('close', () => {
        if (!res.writableEnded) state.readyAborted = true;
      });
      if (options.onReady) {
        options.onReady(req, res, state, respond);
      } else {
        respond({ status: 200 });
      }
      return;
    }
    if (req.url === '/auth/session') {
      state.restoreRequests += 1;
      state.restoreCookies.push(req.headers.cookie ?? '');
      if (state.abortedAt !== null) state.requestsAfterAbort += 1;
      if (options.onRestore) {
        options.onRestore(req, res, state, respond);
      } else {
        respond({ status: 200, body: '{"user":{"id":"u1"}}' });
      }
      return;
    }
    respond({ status: 404, body: '{"error":"not found"}' });
  });

  const adapterServer = createServer((req, res) => {
    if (req.url === '/health') {
      state.adapterRequests += 1;
      if (state.abortedAt !== null) state.requestsAfterAbort += 1;
      const respond = (decision) => {
        if (res.writableEnded || res.destroyed) return;
        res.writeHead(decision.status ?? 200, { 'content-type': 'application/json' });
        res.end(decision.body ?? '{"ok":true}');
      };
      if (options.onAdapter) {
        options.onAdapter(req, res, state, respond);
      } else {
        respond({ status: 200 });
      }
      return;
    }
    res.writeHead(404);
    res.end('not found');
  });

  cdpPort = await listen(cdpServer);
  appPort = await listen(appServer);
  const adapterPort = await listen(adapterServer);

  const workerPath = join(dir, 'fake-worker.py');
  writeFileSync(
    workerPath,
    `import json, sys
config = json.loads(sys.stdin.readline())
endpoint = {
    "cdp": ${JSON.stringify(`http://127.0.0.1:${cdpPort}`)},
    "http": ${JSON.stringify(`http://127.0.0.1:${appPort}`)},
    "adapter": ${JSON.stringify(`http://127.0.0.1:${adapterPort}`)},
}
lookup_hits = ${options.cacheHit ? 'True' : 'False'}
for line in sys.stdin:
    msg = json.loads(line)
    cmd = msg.get("command")
    if cmd == "lookup":
        hits = [e["key"] for e in msg.get("entries", [])] if lookup_hits else []
        out = {"result": {"hits": hits, "failure": None}}
    elif cmd == "lock_build":
        entry = msg.get("entry", {})
        if entry.get("invalidated"):
            out = {"result": {"status": "miss"}}
        else:
            out = {"result": {"status": "miss"}}
    elif cmd == "boot":
        out = {"result": endpoint}
    elif cmd == "unlock":
        out = {"result": True}
    elif cmd == "guest-exit":
        out = {"result": None}
    elif cmd == "estimate":
        out = {"result": {"estimated_bytes": None, "remaining_quota_bytes": 0, "basis": "none"}}
    elif cmd == "serial-tail":
        out = {"result": ""}
    elif cmd == "stop":
        out = {"result": True}
    else:
        out = {"result": True}
    sys.stdout.write(json.dumps(out) + "\\n")
    sys.stdout.flush()
`,
  );

  const config = {
    program: workerPath,
    timeout_seconds: options.timeoutSeconds ?? 1.5,
    browser_version: '130.0.0.0',
    app_port: appPort,
    cdp_port: cdpPort,
    guest_adapter_port: adapterPort,
    root: dir,
    identity: `fake-restore-${Math.random().toString(36).slice(2)}`,
    kernel_args: 'test',
    memory_mib: 512,
    cpus: 1,
    ready_path: options.readyPath === undefined ? '/ready' : options.readyPath,
    restore_path: options.restorePath,
    quiesce_path: null,
  };
  process.env.PINBALL_QEMU_CONFIG = JSON.stringify(config);

  const cleanup = async () => {
    for (const socket of Array.from(sockets)) {
      socket.destroy();
    }
    await Promise.all([closeServer(cdpServer), closeServer(appServer), closeServer(adapterServer)]);
    rmSync(dir, { recursive: true, force: true });
    delete process.env.PINBALL_QEMU_CONFIG;
  };

  return { state, cleanup, appPort, cdpPort, adapterPort };
}

async function waitForSocketsClosed(sockets, timeoutMs = 500) {
  const deadline = Date.now() + timeoutMs;
  while (sockets.size > 0 && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.equal(sockets.size, 0, `expected zero leaked WebSocket connections, got ${sockets.size}`);
}

const cachedBranch = [{ name: 'Signed in', signature: 'sig-v1', run: async () => { throw new Error('STOP_AFTER_INVALIDATE'); } }];

test('restore: connectBrowser, ready_check, and adapter_check run concurrently', async () => {
  let arrived = 0;
  let release;
  const barrier = new Promise(resolve => { release = resolve; });
  const markArrived = () => {
    arrived += 1;
    if (arrived === 3) release();
  };
  const env = await createFakeEnv({
    onEmulateMedia: (finish) => {
      markArrived();
      void barrier.then(finish);
    },
    onReady: (_req, _res, _state, respond) => {
      markArrived();
      void barrier.then(() => respond({ status: 200 }));
    },
    onAdapter: (_req, _res, _state, respond) => {
      markArrived();
      void barrier.then(() => respond({ status: 200 }));
    },
    timeoutSeconds: 2,
  });
  try {
    let leafRan = false;
    await physicalBranches([], async () => { leafRan = true; }, { name: 'concurrent-barrier' });
    assert.equal(leafRan, true);
    assert.equal(arrived, 3);
    assert.equal(env.state.versionRequests, 1);
    assert.equal(env.state.wsUpgrades, 1);
    assert.equal(env.state.readyRequests, 1);
    assert.equal(env.state.adapterRequests, 1);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: authenticated restore_path overlaps emulate_device, sends cookies, and skips ready_path', async () => {
  let restoreSawEmulateInFlight = false;
  let finishEmulate;
  const env = await createFakeEnv({
    cacheHit: true,
    restorePath: '/auth/session',
    onEmulateMedia: (finish) => {
      finishEmulate = finish;
    },
    onRestore: (_req, _res, state, respond) => {
      if (state.emulateMediaStarted === 1 && state.emulateMediaDone === 0) {
        restoreSawEmulateInFlight = true;
      }
      respond({ status: 200, body: '{"user":{"id":"u1"}}' });
      if (finishEmulate) {
        const done = finishEmulate;
        finishEmulate = undefined;
        done();
      }
    },
    timeoutSeconds: 2,
  });
  try {
    let leafRan = false;
    await physicalBranches(cachedBranch, async () => { leafRan = true; }, { name: 'restore-overlap' });
    assert.equal(leafRan, true);
    assert.equal(restoreSawEmulateInFlight, true, 'expected restore_path to arrive while emulateMedia was in flight');
    assert.equal(env.state.readyRequests, 0, 'cached browser restore with restore_path must skip ready_path');
    assert.ok(env.state.restoreCookies.some(c => c.includes('session=ok-cookie')), `expected restored cookie, got ${JSON.stringify(env.state.restoreCookies)}`);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: dead application with responsive Chromium fails and closes sockets', async () => {
  const env = await createFakeEnv({
    onReady: (_req, _res, _state, respond) => respond({ status: 503 }),
    timeoutSeconds: 0.25,
  });
  try {
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'dead-app' }),
      /Guest application readiness failed/,
    );
    assert.equal(env.state.wsUpgrades, 1, 'healthy Chromium should connect only once');
    assert.ok(env.state.readyRequests >= 2, 'app readiness should retry until deadline');
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: unresponsive Chromium with healthy backend fails with CDP error', async () => {
  const env = await createFakeEnv({
    onVersion: () => ({ status: 503, body: { error: 'down' } }),
    timeoutSeconds: 0.25,
  });
  try {
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'dead-cdp' }),
      /Chromium\/CDP unavailable/,
    );
    assert.equal(env.state.readyRequests, 1, 'healthy backend should be checked only once');
    assert.equal(env.state.wsUpgrades, 0);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

for (const status of [401, 500]) {
  test(`restore: invalid restored session (${status}) invalidates branch and closes sockets`, async () => {
    const env = await createFakeEnv({
      cacheHit: true,
      restorePath: '/auth/session',
      onRestore: (_req, _res, _state, respond) => respond({ status, body: '{"error":"invalid"}' }),
      timeoutSeconds: 0.25,
    });
    try {
      let leafRan = false;
      await assert.rejects(
        () => physicalBranches(cachedBranch, async () => { leafRan = true; }, { name: `invalid-session-${status}` }),
        /STOP_AFTER_INVALIDATE/,
      );
      assert.equal(leafRan, false, 'leaf must never run on an invalid restored session');
      assert.ok(env.state.restoreRequests >= 2, 'restore_path should retry transiently until deadline');
      const failureAttachment = test.info().attachments.find(a => a.name === 'restore failure');
      assert.ok(failureAttachment, 'expected restore failure attachment');
      const detail = JSON.parse(failureAttachment.body.toString('utf8'));
      assert.match(detail.error, /Guest restore validation failed/);
      await waitForSocketsClosed(env.state.sockets);
    } finally {
      await env.cleanup();
    }
  });
}

test('restore: delayed backend (503x3) succeeds without reconnecting healthy Chromium', async () => {
  const env = await createFakeEnv({
    onReady: (_req, _res, state, respond) => {
      respond({ status: state.readyRequests <= 3 ? 503 : 200 });
    },
    timeoutSeconds: 2,
  });
  try {
    let leafRan = false;
    await physicalBranches([], async () => { leafRan = true; }, { name: 'delayed-backend' });
    assert.equal(leafRan, true);
    assert.equal(env.state.readyRequests, 4);
    assert.equal(env.state.versionRequests, 1);
    assert.equal(env.state.wsUpgrades, 1);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: delayed Chromium (503x3) succeeds without re-polling healthy backend', async () => {
  const env = await createFakeEnv({
    onVersion: (_req, state, cdpPort) => (state.versionRequests <= 3
      ? { status: 503, body: { error: 'starting' } }
      : {
          status: 200,
          body: {
            Browser: 'Chrome/130.0.0.0',
            webSocketDebuggerUrl: `ws://127.0.0.1:${cdpPort}/devtools/browser/fake`,
          },
        }),
    timeoutSeconds: 2,
  });
  try {
    let leafRan = false;
    await physicalBranches([], async () => { leafRan = true; }, { name: 'delayed-cdp' });
    assert.equal(leafRan, true);
    assert.equal(env.state.versionRequests, 4);
    assert.equal(env.state.wsUpgrades, 1);
    assert.equal(env.state.readyRequests, 1);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: adapter failure after connectBrowser succeeds leaves zero leaked sockets', async () => {
  const env = await createFakeEnv({
    onAdapter: (_req, _res, _state, respond) => respond({ status: 503 }),
    timeoutSeconds: 0.25,
  });
  try {
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'adapter-fail' }),
      /Guest adapter readiness failed/,
    );
    assert.equal(env.state.wsUpgrades, 1);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: restore_path failure during delayed emulateMedia cleans up and reports restore stage', async () => {
  const env = await createFakeEnv({
    cacheHit: true,
    restorePath: '/auth/session',
    onEmulateMedia: (finish, state) => {
      if (state.emulateMediaStarted === 1) {
        const timer = setTimeout(finish, 180);
        timer.unref?.();
      } else {
        finish();
      }
    },
    onRestore: (_req, _res, _state, respond) => respond({ status: 401, body: '{"error":"expired"}' }),
    timeoutSeconds: 0.1,
  });
  try {
    let leafRan = false;
    await assert.rejects(
      () => physicalBranches(cachedBranch, async () => { leafRan = true; }, { name: 'restore-fail-during-emulate' }),
      /STOP_AFTER_INVALIDATE/,
    );
    assert.equal(leafRan, false);
    const failureAttachment = test.info().attachments.find(a => a.name === 'restore failure');
    assert.ok(failureAttachment, 'expected restore failure attachment');
    const detail = JSON.parse(failureAttachment.body.toString('utf8'));
    assert.match(detail.error, /Guest restore validation failed/);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: fatal version mismatch aborts slow ready_path promptly with zero post-exit requests', async () => {
  let slowTimer;
  const env = await createFakeEnv({
    onVersion: (_req, _state, cdpPort) => ({
      status: 200,
      body: {
        Browser: 'Chrome/129.0.0.0',
        webSocketDebuggerUrl: `ws://127.0.0.1:${cdpPort}/devtools/browser/fake`,
      },
    }),
    onReady: (req, res, state, respond) => {
      slowTimer = setTimeout(() => respond({ status: 200 }), 800);
      req.on('close', () => {
        clearTimeout(slowTimer);
        if (!res.writableEnded) state.readyAborted = true;
      });
    },
    timeoutSeconds: 2,
  });
  try {
    const started = Date.now();
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'fatal-version-mismatch' }),
      /Chromium build does not match/,
    );
    const elapsedMs = Date.now() - started;
    env.state.abortedAt = Date.now();
    await new Promise(resolve => setTimeout(resolve, 60));
    clearTimeout(slowTimer);
    assert.ok(elapsedMs < 300, `expected prompt abort (<300ms), took ${elapsedMs}ms`);
    assert.equal(env.state.readyAborted, true, 'expected slow ready_path request to be aborted');
    assert.equal(env.state.requestsAfterAbort, 0, 'expected zero requests after fatal abort');
    assert.equal(env.state.wsUpgrades, 0);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: recovered CDP transient failure does not mask ready_path timeout', async () => {
  const env = await createFakeEnv({
    cacheHit: true,
    onVersion: (_req, state, cdpPort) => {
      if (state.versionRequests <= 2) {
        return { status: 503, body: { error: 'starting' } };
      }
      return {
        status: 200,
        body: {
          Browser: 'Chrome/130.0.0.0',
          webSocketDebuggerUrl: `ws://127.0.0.1:${cdpPort}/devtools/browser/fake`,
        },
      };
    },
    onReady: (_req, _res, _state, respond) => respond({ status: 503 }),
    timeoutSeconds: 0.35,
  });
  try {
    let leafRan = false;
    await assert.rejects(
      () => physicalBranches(cachedBranch, async () => { leafRan = true; }, { name: 'recovered-cdp-ready-timeout' }),
      err => {
        assert.match(err.message, /Guest application readiness failed/);
        assert.doesNotMatch(err.message, /Chromium\/CDP unavailable/);
        return true;
      },
    );
    assert.equal(leafRan, false, 'leaf must never run when ready_path times out');
    assert.ok(env.state.wsUpgrades >= 1, 'expected CDP to recover and connect');
    const failureAttachment = test.info().attachments.find(a => a.name === 'restore failure');
    assert.ok(failureAttachment, 'expected restore failure attachment');
    const detail = JSON.parse(failureAttachment.body.toString('utf8'));
    assert.match(detail.error, /Guest application readiness failed/);
    assert.doesNotMatch(detail.error, /Chromium\/CDP unavailable/);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: recovered CDP transient failure does not mask restore_path failure', async () => {
  const env = await createFakeEnv({
    cacheHit: true,
    restorePath: '/auth/session',
    onVersion: (_req, state, cdpPort) => {
      if (state.versionRequests <= 1) {
        return { status: 503, body: { error: 'starting' } };
      }
      return {
        status: 200,
        body: {
          Browser: 'Chrome/130.0.0.0',
          webSocketDebuggerUrl: `ws://127.0.0.1:${cdpPort}/devtools/browser/fake`,
        },
      };
    },
    onRestore: (_req, _res, _state, respond) => respond({ status: 401, body: '{"error":"expired"}' }),
    timeoutSeconds: 0.35,
  });
  try {
    let leafRan = false;
    await assert.rejects(
      () => physicalBranches(cachedBranch, async () => { leafRan = true; }, { name: 'recovered-cdp-restore-401' }),
      /STOP_AFTER_INVALIDATE/,
    );
    assert.equal(leafRan, false, 'leaf must never run when restore_path rejects');
    assert.ok(env.state.wsUpgrades >= 1, 'expected CDP to recover and connect');
    const failureAttachment = test.info().attachments.find(a => a.name === 'restore failure');
    assert.ok(failureAttachment, 'expected restore failure attachment');
    const detail = JSON.parse(failureAttachment.body.toString('utf8'));
    assert.match(detail.error, /Guest restore validation failed/);
    assert.doesNotMatch(detail.error, /Chromium\/CDP unavailable/);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: stalled emulateMedia after siblings succeed enforces shared deadline and cleans up', async () => {
  const env = await createFakeEnv({
    onEmulateMedia: () => {
      // Intentionally stall forever.
    },
    timeoutSeconds: 0.25,
  });
  try {
    const started = Date.now();
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'stalled-emulate-media' }),
      /Chromium\/CDP unavailable/,
    );
    const elapsedMs = Date.now() - started;
    env.state.abortedAt = Date.now();
    await new Promise(resolve => setTimeout(resolve, 60));
    assert.ok(elapsedMs < 2000, `expected bounded deadline timeout (<2000ms), took ${elapsedMs}ms`);
    assert.ok(env.state.emulateMediaStarted >= 1);
    assert.equal(env.state.emulateMediaDone, 0);
    assert.equal(env.state.requestsAfterAbort, 0);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    await env.cleanup();
  }
});

test('restore: stalled newCDPSession after siblings succeed enforces shared deadline and cleans up', async () => {
  const origUse = test.info().project.use;
  test.info().project.use = {
    ...origUse,
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    userAgent: 'FakeMobile',
  };
  const env = await createFakeEnv({
    onAttachToTarget: () => {
      // Intentionally stall Target.attachToTarget forever.
    },
    timeoutSeconds: 0.25,
  });
  try {
    const started = Date.now();
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'stalled-new-cdp-session' }),
      /Chromium\/CDP unavailable/,
    );
    const elapsedMs = Date.now() - started;
    env.state.abortedAt = Date.now();
    await new Promise(resolve => setTimeout(resolve, 60));
    assert.ok(elapsedMs < 2000, `expected bounded deadline timeout (<2000ms), took ${elapsedMs}ms`);
    assert.ok(env.state.attachToTargetStarted >= 1);
    assert.equal(env.state.requestsAfterAbort, 0);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    test.info().project.use = origUse;
    await env.cleanup();
  }
});

test('restore: stalled CDP emulation command after siblings succeed enforces shared deadline and cleans up', async () => {
  const origUse = test.info().project.use;
  test.info().project.use = {
    ...origUse,
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    userAgent: 'FakeMobile',
  };
  const env = await createFakeEnv({
    onDeviceMetricsOverride: () => {
      // Intentionally stall Emulation.setDeviceMetricsOverride forever.
    },
    timeoutSeconds: 0.25,
  });
  try {
    const started = Date.now();
    await assert.rejects(
      () => physicalBranches([], async () => {}, { name: 'stalled-device-metrics' }),
      /Chromium\/CDP unavailable/,
    );
    const elapsedMs = Date.now() - started;
    env.state.abortedAt = Date.now();
    await new Promise(resolve => setTimeout(resolve, 60));
    assert.ok(elapsedMs < 2000, `expected bounded deadline timeout (<2000ms), took ${elapsedMs}ms`);
    assert.ok(env.state.deviceMetricsStarted >= 1);
    assert.equal(env.state.requestsAfterAbort, 0);
    await waitForSocketsClosed(env.state.sockets);
  } finally {
    test.info().project.use = origUse;
    await env.cleanup();
  }
});
