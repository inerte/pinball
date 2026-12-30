import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test, deviceUse, physicalBranches } from 'pinball-runtime';

function wsAccept(key) {
  return createHash('sha1').update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
}

function encodeFrame(text, opcode = 0x1) {
  const payload = Buffer.from(text, 'utf8');
  if (payload.length < 126) {
    return Buffer.concat([Buffer.from([0x80 | opcode, payload.length]), payload]);
  }
  const header = Buffer.alloc(4);
  header[0] = 0x80 | opcode;
  header[1] = 126;
  header.writeUInt16BE(payload.length, 2);
  return Buffer.concat([header, payload]);
}

function decodeFrames(buffer) {
  const messages = [];
  let offset = 0;
  while (offset + 2 <= buffer.length) {
    const opcode = buffer[offset] & 0x0f;
    const masked = (buffer[offset + 1] & 0x80) !== 0;
    let length = buffer[offset + 1] & 0x7f;
    let headerLen = 2;
    if (length === 126) {
      if (offset + 4 > buffer.length) break;
      length = buffer.readUInt16BE(offset + 2);
      headerLen = 4;
    } else if (length === 127) {
      if (offset + 10 > buffer.length) break;
      length = Number(buffer.readBigUInt64BE(offset + 2));
      headerLen = 10;
    }
    const maskLen = masked ? 4 : 0;
    if (offset + headerLen + maskLen + length > buffer.length) break;
    const payload = Buffer.alloc(length);
    const maskStart = offset + headerLen;
    const dataStart = maskStart + maskLen;
    for (let i = 0; i < length; i++) {
      payload[i] = masked ? buffer[dataStart + i] ^ buffer[maskStart + (i % 4)] : buffer[dataStart + i];
    }
    messages.push({ opcode, text: payload.toString('utf8') });
    offset = dataStart + length;
  }
  return { messages, rest: buffer.subarray(offset) };
}

async function startFakeCdp({
  browserVersion = '156.0.8078.159',
  advertiseGuestPort = true,
  includeWsUrl = true,
  delayEmulateMediaMs = 0,
} = {}) {
  const state = {
    versionRequests: 0,
    wsUpgrades: 0,
    commands: [],
    order: [],
    emulateMediaRepliedAt: 0,
    metricsReceivedAt: 0,
    sockets: new Set(),
    saved: false,
  };
  const pageTarget = {
    targetId: 'page-1',
    type: 'page',
    title: 'Fake App',
    url: 'http://127.0.0.1:8080/',
    attached: false,
    browserContextId: 'default-ctx',
  };
  const server = createServer((req, res) => {
    if (req.url === '/json/version' || req.url === '/json/version/') {
      state.versionRequests += 1;
      const port = advertiseGuestPort ? 9222 : server.address().port;
      const payload = {
        Browser: `Chrome/${browserVersion}`,
        'Protocol-Version': '1.3',
        ...(includeWsUrl ? { webSocketDebuggerUrl: `ws://127.0.0.1:${port}/devtools/browser/fake-uuid` } : {}),
      };
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify(payload));
      return;
    }
    if (req.url === '/health') {
      res.writeHead(200, { 'content-type': 'text/plain' });
      res.end('ok');
      return;
    }
    res.writeHead(404);
    res.end();
  });

  server.on('upgrade', (req, socket) => {
    state.wsUpgrades += 1;
    state.sockets.add(socket);
    socket.on('close', () => state.sockets.delete(socket));
    const key = req.headers['sec-websocket-key'];
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n'
      + 'Upgrade: websocket\r\n'
      + 'Connection: Upgrade\r\n'
      + `Sec-WebSocket-Accept: ${wsAccept(key)}\r\n\r\n`,
    );
    let pending = Buffer.alloc(0);
    const sendJson = obj => {
      if (!socket.destroyed) socket.write(encodeFrame(JSON.stringify(obj)));
    };
    const reply = (msg, result = {}) => {
      sendJson({
        id: msg.id,
        ...(msg.sessionId ? { sessionId: msg.sessionId } : {}),
        result,
      });
    };
    socket.on('data', chunk => {
      pending = Buffer.concat([pending, chunk]);
      const decoded = decodeFrames(pending);
      pending = decoded.rest;
      for (const frame of decoded.messages) {
        if (frame.opcode === 0x8) {
          socket.end(encodeFrame('', 0x8));
          continue;
        }
        if (frame.opcode !== 0x1) continue;
        const msg = JSON.parse(frame.text);
        state.commands.push(msg);
        state.order.push(msg.method);
        switch (msg.method) {
          case 'Browser.getVersion':
            reply(msg, {
              protocolVersion: '1.3',
              product: `Chrome/${browserVersion}`,
              revision: '@fake',
              userAgent: 'Mozilla/5.0 HeadlessChrome/' + browserVersion,
              jsVersion: '13.0',
            });
            break;
          case 'Target.setAutoAttach':
            if (!msg.sessionId) {
              sendJson({
                method: 'Target.attachedToTarget',
                params: {
                  sessionId: 'pw-page-session',
                  targetInfo: { ...pageTarget, attached: true },
                  waitingForDebugger: false,
                },
              });
            }
            reply(msg);
            break;
          case 'Target.getTargetInfo':
            reply(msg, { targetInfo: pageTarget });
            break;
          case 'Target.getBrowserContexts':
            reply(msg, { browserContextIds: [] });
            break;
          case 'Target.attachToBrowserTarget':
            reply(msg, { sessionId: 'browser-root-session' });
            break;
          case 'Target.attachToTarget':
            reply(msg, { sessionId: 'user-cdp-session' });
            break;
          case 'Target.detachFromTarget':
            reply(msg);
            break;
          case 'Page.getFrameTree':
            reply(msg, {
              frameTree: {
                frame: {
                  id: 'frame-1',
                  loaderId: 'loader-1',
                  url: 'http://127.0.0.1:8080/',
                  domainAndRegistry: '',
                  securityOrigin: 'http://127.0.0.1:8080',
                  mimeType: 'text/html',
                  secureContextType: 'SecureLocalhost',
                  crossOriginIsolatedContextType: 'NotIsolated',
                  gatedAPIFeatures: [],
                },
              },
            });
            break;
          case 'Page.createIsolatedWorld':
            reply(msg, { executionContextId: 1 });
            break;
          case 'Page.addScriptToEvaluateOnNewDocument':
            reply(msg, { identifier: '1' });
            break;
          case 'Emulation.setDeviceMetricsOverride':
            state.metricsReceivedAt = performance.now();
            reply(msg);
            break;
          case 'Emulation.setEmulatedMedia':
            if (delayEmulateMediaMs > 0) {
              setTimeout(() => {
                state.emulateMediaRepliedAt = performance.now();
                reply(msg);
              }, delayEmulateMediaMs);
            } else {
              state.emulateMediaRepliedAt = performance.now();
              reply(msg);
            }
            break;
          default:
            reply(msg);
            break;
        }
      }
    });
  });

  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const url = `http://127.0.0.1:${server.address().port}`;
  return {
    url,
    state,
    close: async () => {
      for (const s of state.sockets) s.destroy();
      await new Promise(resolve => server.close(resolve));
    },
  };
}

function writeFakeWorker(dir, endpointUrl, name = 'fake-worker.py', hits = []) {
  const script = join(dir, name);
  writeFileSync(script, `
import json, sys
config = json.loads(sys.stdin.readline())
hits = ${JSON.stringify(hits)}
for line in sys.stdin:
    msg = json.loads(line)
    cmd = msg["command"]
    if cmd == "lookup":
        result = {"hits": hits, "failure": None}
    elif cmd == "lock_build":
        result = {"status": "build"}
    elif cmd == "estimate":
        result = {"remaining_quota_bytes": 10**9, "estimated_bytes": None, "basis": None}
    elif cmd == "boot":
        result = {"cdp": ${JSON.stringify(endpointUrl)}, "http": ${JSON.stringify(endpointUrl)}}
    elif cmd == "save":
        hits.append(msg["key"])
        result = None
    elif cmd in ("unlock", "stop", "failed"):
        result = None
    elif cmd == "guest-exit":
        result = None
    elif cmd == "serial-tail":
        result = ""
    else:
        raise ValueError(cmd)
    print(json.dumps({"result": result}), flush=True)
`);
  return script;
}

test.describe('CDP reconnection and emulation optimizations', () => {
  test('reuses wsEndpoint from single /json/version, pipelines overrides, and skips leaf detach', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'pb-cdp-test-'));
    const fake = await startFakeCdp({ advertiseGuestPort: true, delayEmulateMediaMs: 120 });
    const prev = process.env.PINBALL_QEMU_CONFIG;
    const project = test.info().project;
    const prevUse = project.use;
    project.use = { ...prevUse, ...deviceUse('iPhone 15') };
    try {
      const worker = writeFakeWorker(dir, fake.url, 'fake-worker-main.py');
      process.env.PINBALL_QEMU_CONFIG = JSON.stringify({
        program: worker,
        root: dir,
        identity: 'test',
        kernel_args: 'console=ttyAMA0',
        memory_mib: 2048,
        cpus: 2,
        browser_version: '156.0.8078.159',
        app_port: 8080,
        cdp_port: 9223,
        ready_path: '/health',
        timeout_seconds: 5,
      });

      const started = performance.now();
      let branchElapsedMs = 0;
      await physicalBranches(
        [{ name: 'Seeded', signature: 'seeded', run: async () => {} }],
        async () => {
          // Verify device metrics were dispatched immediately without waiting for delayed emulateMedia.
          branchElapsedMs = performance.now() - started;
        },
        { browser: true },
      );

      // One branch build + one leaf restore => exactly 2 /json/version requests total (never 4!).
      assert.equal(fake.state.versionRequests, 2);
      assert.equal(fake.state.wsUpgrades, 2);
      assert.ok(branchElapsedMs >= 120);

      // Verify all iPhone 15 emulation commands were sent with full descriptor fidelity.
      const metrics = fake.state.commands.find(c => c.method === 'Emulation.setDeviceMetricsOverride');
      assert.ok(metrics);
      assert.equal(metrics.params.width, 393);
      assert.equal(metrics.params.height, 659);
      assert.equal(metrics.params.deviceScaleFactor, 3);
      assert.equal(metrics.params.mobile, true);
      assert.equal(metrics.params.screenWidth, 393);
      assert.equal(metrics.params.screenHeight, 852);
      assert.ok(fake.state.commands.some(c => c.method === 'Emulation.setTouchEmulationEnabled' && c.params.enabled === true));
      assert.ok(fake.state.commands.some(c => c.method === 'Emulation.setUserAgentOverride' && c.params.userAgent.includes('iPhone')));
      assert.ok(fake.state.commands.some(c => c.method === 'Emulation.setEmulatedMedia'));

      // Branch save detaches explicitly (1); leaf teardown skips detach (0). Total = 1.
      const detaches = fake.state.commands.filter(c => c.method === 'Target.detachFromTarget');
      assert.equal(detaches.length, 1);

      // Verify setDeviceMetricsOverride was dispatched before the delayed emulateMedia reply returned.
      assert.ok(fake.state.metricsReceivedAt > 0 && fake.state.emulateMediaRepliedAt > 0);
      assert.ok(fake.state.metricsReceivedAt < fake.state.emulateMediaRepliedAt);
      const firstAttach = fake.state.order.indexOf('Target.attachToTarget');
      const firstMetrics = fake.state.order.indexOf('Emulation.setDeviceMetricsOverride');
      assert.ok(firstAttach >= 0 && firstMetrics > firstAttach);
    } finally {
      project.use = prevUse;
      if (prev === undefined) delete process.env.PINBALL_QEMU_CONFIG;
      else process.env.PINBALL_QEMU_CONFIG = prev;
      await fake.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test('fails fast on mismatched browser version and missing webSocketDebuggerUrl without opening WS', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'pb-cdp-neg-'));
    const wrongVer = await startFakeCdp({ browserVersion: '140.0.0.0' });
    const noWs = await startFakeCdp({ includeWsUrl: false });
    const prev = process.env.PINBALL_QEMU_CONFIG;
    try {
      const worker1 = writeFakeWorker(dir, wrongVer.url, 'fake-worker-ver.py');
      process.env.PINBALL_QEMU_CONFIG = JSON.stringify({
        program: worker1,
        root: dir,
        identity: 'test',
        kernel_args: 'console=ttyAMA0',
        memory_mib: 2048,
        cpus: 2,
        browser_version: '156.0.8078.159',
        app_port: 8080,
        cdp_port: 9223,
        timeout_seconds: 0.2,
      });
      await assert.rejects(
        physicalBranches([], async () => {}, { browser: true }),
        /Chromium build does not match the configured browser version/,
      );
      assert.equal(wrongVer.state.wsUpgrades, 0);

      const worker2 = writeFakeWorker(dir, noWs.url, 'fake-worker-nows.py');
      process.env.PINBALL_QEMU_CONFIG = JSON.stringify({
        program: worker2,
        root: dir,
        identity: 'test',
        kernel_args: 'console=ttyAMA0',
        memory_mib: 2048,
        cpus: 2,
        browser_version: '156.0.8078.159',
        app_port: 8080,
        cdp_port: 9223,
        timeout_seconds: 0.2,
      });
      await assert.rejects(
        physicalBranches([], async () => {}, { browser: true }),
        /webSocketDebuggerUrl/,
      );
      assert.equal(noWs.state.wsUpgrades, 0);
    } finally {
      if (prev === undefined) delete process.env.PINBALL_QEMU_CONFIG;
      else process.env.PINBALL_QEMU_CONFIG = prev;
      await wrongVer.close();
      await noWs.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
