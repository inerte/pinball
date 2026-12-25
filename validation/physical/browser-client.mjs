import assert from 'node:assert/strict';
import { chromium } from '@playwright/test';

const [endpoint, command, value] = process.argv.slice(2);
const browser = await chromium.connectOverCDP(endpoint, { noDefaults: true, timeout: 10000 });
try {
  const [context] = browser.contexts();
  const [page] = context.pages();
  assert.equal(context.pages().length, 1);
  if (command === 'seed') {
    await page.goto('http://127.0.0.1:8080/login');
    await page.getByRole('heading', { name: 'Signed in' }).waitFor();
    await page.evaluate(() => {
      window.probeHeap = crypto.randomUUID();
      sessionStorage.setItem('probe', window.probeHeap);
    });
  } else if (command === 'write') {
    await page.evaluate(value => { window.nextValue = value; }, value);
    await page.getByRole('button', { name: 'Change' }).click();
    await page.getByRole('heading', { name: value }).waitFor();
  }
  const state = await page.evaluate(async () => ({
    heap: window.probeHeap,
    storage: sessionStorage.getItem('probe'),
    text: document.querySelector('h1')?.textContent,
    app: await fetch('/state').then(response => response.json()),
  }));
  assert.ok(state.heap);
  assert.equal(state.heap, state.storage);
  assert.ok((await context.cookies()).some(cookie => cookie.name === 'login'));
  console.log(JSON.stringify(state));
} finally {
  await browser.close();
}
