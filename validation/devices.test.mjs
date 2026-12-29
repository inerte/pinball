import assert from 'node:assert/strict';
import { test } from 'node:test';
import { deviceUse, snapshotEntries } from 'pinball-runtime';

const branches = ['Signed out', 'Signed in'].map(name => ({ name, signature: name }));
function keys(device, overrides = {}) {
  const project = { name: device, use: { ...deviceUse(device), ...overrides } };
  return snapshotEntries(branches, {}, project).map(entry => entry.key);
}

test('inherited devices isolate both root and descendant snapshots', () => {
  const desktop = keys('Desktop Chrome');
  const mobile = keys('iPhone 15');
  assert.deepEqual(keys('Desktop Chrome'), desktop);
  desktop.forEach((key, i) => assert.notEqual(key, mobile[i]));
});

test('changing device metrics invalidates snapshots even for the same project', () => {
  const original = keys('iPhone 15');
  const resized = keys('iPhone 15', { viewport: { width: 320, height: 640 } });
  original.forEach((key, i) => assert.notEqual(key, resized[i]));
});
