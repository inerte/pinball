import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { test, mutate } from 'pinball-runtime';

for (const browser of [false, true]) {
  test(`check the original POST response once via ${browser ? 'Playwright' : 'fetch'}`, async ({ request }) => {
    let calls = 0;
    const server = createServer((req, res) => {
      calls++;
      res.writeHead(201, { 'content-type': 'application/json' });
      res.end(req.url === '/invalid' ? 'private invalid payload' :
        JSON.stringify({ transcription: 'Ana loves matcha', files: [{ id: 42 }] }));
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const baseURL = 'http://127.0.0.1:' + server.address().port;
    // Only the request context is needed. No browser binary is required in CI.
    const ctx = { baseURL, httpURL: baseURL, page: browser ? { request } : undefined };
    const post = (response, path = '/', status = 201) =>
      mutate(ctx, { op: 'http.request', method: 'POST', path, status, response }, {});
    try {
      await post({ field: '/transcription', equals: 'Ana loves matcha' });
      await post({ field: '/files/0/id', equals: 42 });
      await assert.rejects(post({ field: '/transcription', equals: '' }), /HTTP response mismatch/);
      await assert.rejects(post({ field: '/missing', equals: 1 }), /JSON field is missing/);
      await assert.rejects(post({ equals: 1 }, '/invalid'), error =>
        error.message.includes('Expected a JSON response') && !error.message.includes('private invalid payload'));
      await assert.rejects(post({ equals: 1 }, '/', 200), /Unexpected HTTP status 201/);
      await post(undefined, '/invalid');
      assert.equal(calls, 7);
    } finally {
      server.close();
    }
  });
}
