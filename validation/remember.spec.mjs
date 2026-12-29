import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { test, ScenarioValues } from 'pinball-runtime';

test('capture immutable scalars once and bind them without reinterpreting text', async () => {
  let reads = 0;
  const server = createServer((req, res) => {
    reads++;
    res.end(JSON.stringify({ name: '$other {id}', id: 0, active: false, price: 2.5, empty: '', missing: null, items: [] }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const ctx = { baseURL: 'http://127.0.0.1:' + server.address().port };
    const values = new ScenarioValues();
    const capture = name => values.remember(ctx, {
      as: name, phrase: 'item ' + name, id: 'item',
      read: { op: 'http.read', path: '/', field: '/' + name },
    });
    const ref = (name, type) => ({ $pinballRef: name, type });
    for (const name of ['name', 'id', 'active', 'price', 'empty']) await capture(name);
    const args = {
      path: { $pinballJoin: ['/items/', ref('id', 'integer'), '/edit'] },
      body: [ref('name', 'quoted'), ref('id', 'integer'), ref('active', 'boolean'),
        ref('price', 'number'), ref('empty', 'string')],
    };
    assert.deepEqual(values.bind(args), { path: '/items/0/edit', body: ['$other {id}', 0, false, 2.5, ''] });
    assert.throws(() => values.bind(ref('id', 'string')), /expected \$id to be string/);
    assert.throws(() => values.bind(ref('price', 'integer')), /expected \$price to be integer/);
    assert.throws(() => new ScenarioValues().bind(args), /PINBALL_FAILURE/);
    await assert.rejects(capture('id'), /already defined/);
    assert.equal(reads, 5);
    await assert.rejects(capture('absent'), /failed to read item.*JSON field is missing/s);
    await assert.rejects(capture('missing'), /expected a string, number or boolean/);
    await assert.rejects(capture('items'), /expected a string, number or boolean/);
  } finally {
    server.close();
  }
});

test('remember uses the single-read timeout and keeps sanitized locator errors', async () => {
  const timeouts = [];
  // Inspect locator options without relying on host timing or a browser installation.
  const page = { getByTestId: () => ({
    innerText: async ({ timeout }) => {
      timeouts.push(timeout);
      throw new Error('Locator timed out at https://example.test/item?token=private#fragment');
    },
  }) };
  const values = new ScenarioValues();
  for (const timeout of [undefined, 2500]) {
    await assert.rejects(values.remember({ page }, {
      as: 'title', phrase: 'item title', id: 'title',
      read: { op: 'browser.text', locator: { testid: 'title' }, timeout },
    }), error => {
      assert.match(error.message, /Locator timed out at https:\/\/example\.test\/item/);
      assert.doesNotMatch(error.message, /token|private|fragment/);
      return true;
    });
  }
  assert.deepEqual(timeouts, [5000, 2500]);
});
