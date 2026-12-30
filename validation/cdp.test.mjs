import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { resolveCdpWsEndpoint } from 'pinball-runtime';

test('rewrites guest CDP port to the forwarded host endpoint', () => {
  assert.equal(
    resolveCdpWsEndpoint('http://127.0.0.1:54321', 'ws://127.0.0.1:9222/devtools/browser/abc-123'),
    'ws://127.0.0.1:54321/devtools/browser/abc-123',
  );
  assert.equal(
    resolveCdpWsEndpoint('http://127.0.0.1:54321', 'ws://127.0.0.1:54321/devtools/browser/abc-123'),
    'ws://127.0.0.1:54321/devtools/browser/abc-123',
  );
  assert.equal(
    resolveCdpWsEndpoint('http://[::1]:54321', 'ws://127.0.0.1:9222/devtools/browser/abc-123'),
    'ws://[::1]:54321/devtools/browser/abc-123',
  );
  assert.equal(
    resolveCdpWsEndpoint('https://127.0.0.1:54321', 'ws://127.0.0.1:9222/devtools/browser/abc-123?x=1'),
    'wss://127.0.0.1:54321/devtools/browser/abc-123?x=1',
  );
});

test('rejects missing or non-WebSocket CDP URLs', () => {
  assert.throws(() => resolveCdpWsEndpoint('http://127.0.0.1:54321', undefined), /webSocketDebuggerUrl/);
  assert.throws(() => resolveCdpWsEndpoint('http://127.0.0.1:54321', ''), /webSocketDebuggerUrl/);
  assert.throws(
    () => resolveCdpWsEndpoint('http://127.0.0.1:54321', 'http://127.0.0.1:9222/devtools/browser/abc'),
    /unsupported WebSocket protocol/,
  );
});

test('managed cdp-relay enables TCP_NODELAY and allow_reuse_address', () => {
  const relay = readFileSync(new URL('../runtime/managed/cdp-relay.py', import.meta.url), 'utf8');
  assert.match(relay, /self\.request\.setsockopt\(socket\.IPPROTO_TCP,\s*socket\.TCP_NODELAY,\s*1\)/);
  assert.match(relay, /browser\.setsockopt\(socket\.IPPROTO_TCP,\s*socket\.TCP_NODELAY,\s*1\)/);
  assert.match(relay, /allow_reuse_address\s*=\s*True/);
});
