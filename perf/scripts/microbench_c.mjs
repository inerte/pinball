import { pathToFileURL } from 'node:url';
import path from 'node:path';

const [scenario, cdpUrl, httpUrl, emiliaRootArg] = process.argv.slice(2);
const emiliaRoot = emiliaRootArg || process.env.PINBALL_BENCH_PROJECT;
if (!emiliaRoot) throw new Error('Pass project root as 4th arg or set PINBALL_BENCH_PROJECT');
const { chromium, expect } = await import(pathToFileURL(path.join(emiliaRoot, 'node_modules/@playwright/test/index.mjs')).href);

async function checkSignedInShell(page, httpURL, batched) {
  if (batched) {
    const [res, chatVis, insVis, moreVis, alertVis] = await Promise.all([
      page.request.get(httpURL + '/api/messages', { timeout: 10000, maxRedirects: 0 }),
      page.getByRole('link', { name: 'Chat', exact: true }).isVisible(),
      page.getByRole('link', { name: 'Insights', exact: true }).isVisible(),
      page.getByRole('button', { name: 'More', exact: true }).isVisible(),
      page.locator('[role="alert"]').isVisible(),
    ]);
    try { expect(res.status()).toBe(200); } finally { await res.dispose(); }
    expect(chatVis).toBe(true);
    expect(insVis).toBe(true);
    expect(moreVis).toBe(true);
    expect(alertVis).toBe(false);
  } else {
    const res = await page.request.get(httpURL + '/api/messages', { timeout: 10000, maxRedirects: 0 });
    try { expect(res.status()).toBe(200); } finally { await res.dispose(); }
    await expect(page.getByRole('link', { name: 'Chat', exact: true })).toBeVisible({ timeout: 5000 });
    await expect(page.getByRole('link', { name: 'Insights', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'More', exact: true })).toBeVisible();
    await expect(page.locator('[role="alert"]')).not.toBeVisible();
  }
}

async function waitPageState(page, httpURL, titlePart, pathname, headingLocator, batched) {
  await expect.poll(() => page.title(), { timeout: 15000 }).toContain(titlePart);
  await expect.poll(() => new URL(page.url()).pathname, { timeout: 15000 }).toBe(pathname);
  await checkSignedInShell(page, httpURL, batched);
  if (headingLocator) await expect(headingLocator).toBeVisible({ timeout: 5000 });
}

async function runNavigation(page, httpURL, batched) {
  const pages = [
    ['Events', 'Events', '/relationship/events', page.getByRole('heading', { name: 'Events', exact: false }).first()],
    ['Complete the picture', 'Complete the picture', '/relationship/improvement-suggestions', page.getByRole('heading', { name: 'Complete the picture', exact: false }).first()],
    ['Insights', 'Insights', '/relationship/insights', page.getByRole('heading', { name: 'Insights', exact: false }).first()],
    ['Connections', 'Connections', '/relationship/connections', page.getByRole('heading', { name: '👥 Connections', exact: true })],
    ['Memory', 'Memory', '/relationship/memory', page.getByRole('heading', { name: 'Memory', exact: false }).first()],
    ['Photos', 'Photos', '/relationship/photos', page.getByRole('heading', { name: 'Photos', exact: false }).first()],
    ['Profile', 'Profile', '/profile', page.getByRole('heading', { name: 'Profile', exact: true })],
  ];
  for (const [label, titlePart, pathname, heading] of pages) {
    await page.getByRole('button', { name: 'More', exact: true }).click();
    const drawer = page.getByRole('dialog', { name: 'Emilia', exact: true });
    await expect(drawer).toBeVisible({ timeout: 5000 });
    await drawer.getByRole('link', { name: label, exact: true }).click();
    await waitPageState(page, httpURL, titlePart, pathname, heading, batched);
    await expect(drawer).not.toBeVisible({ timeout: 5000 });
  }
  await page.locator('nav').getByRole('link', { name: 'Chat', exact: true }).click();
  await waitPageState(page, httpURL, 'Chat', '/relationship', null, batched);
  await page.locator('nav').getByRole('link', { name: 'Insights', exact: true }).click();
  await waitPageState(page, httpURL, 'Insights', '/relationship/insights', null, batched);
}

async function runSeededChat(page, httpURL, batched) {
  await waitPageState(page, httpURL, 'Chat', '/relationship', null, batched);
  await expect(page.getByText('This is a synthetic conversation for local testing.', { exact: true })).toBeVisible({ timeout: 5000 });
  await page.goto('http://127.0.0.1:8080/relationship');
  await waitPageState(page, httpURL, 'Chat', '/relationship', null, batched);
  await expect(page.getByText('This is a synthetic conversation for local testing.', { exact: true })).toBeVisible({ timeout: 5000 });
}

const t0 = performance.now();
const browser = await chromium.connectOverCDP(cdpUrl, { noDefaults: true, timeout: 10000 });
const tConnect = performance.now();
try {
  const page = browser.contexts()[0].pages()[0];
  await page.emulateMedia({ colorScheme: 'light' });
  const batched = scenario.endsWith('-batched');
  const tRun0 = performance.now();
  if (scenario.startsWith('navigation')) {
    await runNavigation(page, httpUrl, batched);
  } else if (scenario.startsWith('chat-seeded')) {
    await runSeededChat(page, httpUrl, batched);
  } else {
    throw new Error('Unknown scenario: ' + scenario);
  }
  const tRun1 = performance.now();
  await browser.close();
  console.log(JSON.stringify({
    ok: true,
    connect_ms: +(tConnect - t0).toFixed(2),
    scenario_ms: +(tRun1 - tRun0).toFixed(2),
    total_ms: +(performance.now() - t0).toFixed(2),
  }));
} catch (err) {
  await browser.close().catch(() => {});
  console.log(JSON.stringify({ ok: false, error: String(err?.message ?? err) }));
  process.exit(1);
}
