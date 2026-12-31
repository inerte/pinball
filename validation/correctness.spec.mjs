import assert from 'node:assert/strict';
import { chmodSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { test, shouldCheckReady } from 'pinball-runtime';

test('shouldCheckReady checks ready_path on cached browser restores when restore_path is unset', () => {
  assert.equal(shouldCheckReady(null, true, undefined), true);
  assert.equal(shouldCheckReady(null, true, '/restore'), true);
  assert.equal(shouldCheckReady(null, false, '/restore'), true);
  assert.equal(shouldCheckReady('a'.repeat(64), false, '/restore'), true);
  assert.equal(shouldCheckReady('a'.repeat(64), false, undefined), true);
  assert.equal(shouldCheckReady('a'.repeat(64), true, undefined), true);
  assert.equal(shouldCheckReady('a'.repeat(64), true, ''), true);
  assert.equal(shouldCheckReady('a'.repeat(64), true, '/restore'), false);
});

test('PINBALL_TRACE_DIR redacts secrets, URLs, paths, and truncated labels with 0600 mode', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pb-trace-redact-'));
  const traceDir = join(dir, 'traces');
  const redactFile = join(dir, 'redact.txt');
  const secretLong = 'tok-secret-9876543210';
  const secretShort = 'tok';
  const secretBranch = 'SecretLabelPhrase';
  writeFileSync(redactFile, `${secretShort}\n${secretLong}\n${secretBranch}\n`);
  chmodSync(redactFile, 0o600);

  try {
    const runtimeUrl = new URL('../runtime/index.js', import.meta.url).href;
    const specPath = join(dir, 'trace-check.spec.mjs');
    const configPath = join(dir, 'playwright.config.mjs');
    writeFileSync(configPath, `export default { testDir: ${JSON.stringify(dir)}, testMatch: 'trace-check.spec.mjs' };\n`);
    writeFileSync(specPath, `
      import { createServer } from 'node:http';
      import { test, verify, sequence, mutate } from ${JSON.stringify(runtimeUrl)};
      test('title with ${secretLong}', async () => {
        const server = createServer((_req, res) => {
          res.writeHead(200, { 'content-type': 'application/json' });
          res.end('{}');
        });
        await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
        const baseURL = 'http://127.0.0.1:' + server.address().port;
        try {
          const ctx = { baseURL, httpURL: baseURL, root: process.cwd() };
          const paddedLabel = 'x'.repeat(75) + ${JSON.stringify(secretBranch)};
          await verify(paddedLabel, [async () => {}]);
          await sequence('Run ${secretLong} and ${secretShort}\\x07', [async () => {}]);
          await mutate(ctx, { op: 'http.request', method: 'POST', path: '/items?token=abc#frag', status: 200 }, { id: 'https://user:pw@example.test/api?key=secret#hash' });
        } finally {
          server.close();
        }
      });
    `);
    const pw = spawnSync(
      'pnpm',
      ['exec', 'playwright', 'test', '--config', configPath],
      {
        env: {
          ...process.env,
          PINBALL_TRACE_DIR: traceDir,
          PINBALL_REDACT_FILE: redactFile,
        },
        encoding: 'utf8',
      },
    );
    assert.equal(pw.status, 0, pw.stdout + '\n' + pw.stderr);

    const files = readdirSync(traceDir).filter(f => f.startsWith('node-') && f.endsWith('.jsonl'));
    assert.ok(files.length >= 1, 'expected node trace file');
    const tracePath = join(traceDir, files[0]);
    assert.equal(statSync(tracePath).mode & 0o777, 0o600);
    const raw = readFileSync(tracePath, 'utf8');
    assert.ok(!raw.includes(secretLong), raw);
    assert.ok(!raw.includes('Secret'), raw);
    assert.ok(!raw.includes('user:pw'), raw);
    assert.ok(!raw.includes('token=abc'), raw);
    assert.ok(!raw.includes('key=secret'), raw);
    assert.ok(!raw.includes('#frag'), raw);
    assert.ok(!raw.includes('#hash'), raw);
    assert.ok(!raw.includes('\\u0007'), raw);
    const events = raw.trim().split('\n').map(line => JSON.parse(line));
    const verifyEvent = events.find(e => e.name === 'step.verify');
    assert.ok(verifyEvent, 'expected step.verify event');
    assert.equal(verifyEvent.args.label, 'x'.repeat(75) + '[REDA');
    assert.ok(verifyEvent.args.test.includes('[REDACTED]'));
    const seqEvent = events.find(e => e.name === 'step.sequence');
    assert.ok(seqEvent.args.label.includes('Run [REDACTED] and [REDACTED]'));
    const mutateEvent = events.find(e => e.name === 'step.mutate');
    assert.equal(mutateEvent.args.path, '/items');
    assert.equal(mutateEvent.args.id, 'https://example.test/api');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('helper actions invoke once and report only bounded status and source locations', async () => {
  const { mutate } = await import('../runtime/index.ts');
  const calls = [];
  const ctx = {
    runHelper: async (...args) => {
      calls.push(args);
      return { status: 'exit', code: 17, stdout: 'private payload' };
    },
  };
  const meta = {
    origin: { file: 'tests/pickup.pinball', line: 2, column: 1 },
    source: { file: 'semantics/pickup.toml', line: 1, column: 1 },
  };
  await assert.rejects(mutate(ctx, { op: 'helper.run', name: 'pick-up' }, meta),
    /helper\.run failed at tests\/pickup\.pinball:2.*semantics\/pickup\.toml:1[^\n]*\nexited with status 17$/,
  );
  assert.deepEqual(calls, [['pick-up', 15000]]);
});
