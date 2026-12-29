import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { test, physicalBranches } from 'pinball-runtime';

for (const scope of ['branch', 'leaf']) {
  for (const failed of [true, false]) {
    test(`flush failure after ${failed ? 'failed' : 'successful'} ${scope}`, async () => {
      // Force a control-plane failure without filling a real cassette volume.
      let flushes = 0;
      const server = createServer((req, res) => {
        if (req.url === '/flush') {
          flushes++;
          res.statusCode = 500;
          res.end(JSON.stringify({ error: 'disk full' }));
        } else {
          res.end('{}');
        }
      });
      await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
      const previous = process.env.PINBALL_QEMU_CONFIG;
      process.env.PINBALL_QEMU_CONFIG = JSON.stringify({
        program: 'validation/flush-worker.py',
        control: 'http://127.0.0.1:' + server.address().port,
        timeout_seconds: 2,
        mocks: { mode: 'record' },
      });
      const run = async () => {
        if (failed) throw new Error('original failure');
      };
      const branches = scope === 'branch' ? [{ signature: 'test', name: 'fixture', run }] : [];
      try {
        await assert.rejects(physicalBranches(branches, scope === 'branch' ? async () => {} : run, { browser: false }),
          failed ? /original failure.*Failed to flush mock scope: disk full/s : /Failed to flush mock scope: disk full/);
        assert.equal(flushes, 1);
      } finally {
        if (previous === undefined) delete process.env.PINBALL_QEMU_CONFIG;
        else process.env.PINBALL_QEMU_CONFIG = previous;
        server.close();
      }
    });
  }
}
