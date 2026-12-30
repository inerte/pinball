import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

test('managed cdp-relay enables TCP_NODELAY and allow_reuse_address', () => {
  const relay = readFileSync(new URL('../runtime/managed/cdp-relay.py', import.meta.url), 'utf8');
  assert.match(relay, /self\.request\.setsockopt\(socket\.IPPROTO_TCP,\s*socket\.TCP_NODELAY,\s*1\)/);
  assert.match(relay, /browser\.setsockopt\(socket\.IPPROTO_TCP,\s*socket\.TCP_NODELAY,\s*1\)/);
  assert.match(relay, /allow_reuse_address\s*=\s*True/);
});
