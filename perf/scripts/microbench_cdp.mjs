import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const [mode, cdpUrl, httpUrl, expectedVersion, deviceJson, emiliaRootArg] = process.argv.slice(2);
const emiliaRoot = emiliaRootArg || process.env.PINBALL_BENCH_PROJECT;
if (!emiliaRoot) throw new Error('Pass project root as 6th arg or set PINBALL_BENCH_PROJECT');
const pwPath = path.join(emiliaRoot, 'node_modules/@playwright/test/index.mjs');
const { chromium } = await import(pathToFileURL(pwPath).href);
const device = deviceJson ? JSON.parse(deviceJson) : null;

async function time(fn) {
  const t0 = performance.now();
  const value = await fn();
  return { ms: performance.now() - t0, value };
}

const out = {};
try {
  const ver = await time(async () => {
    const r = await fetch(cdpUrl + '/json/version', { signal: AbortSignal.timeout(5000) });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  });
  out.version_check_ms = ver.ms;
  out.browser_string = ver.value.Browser;
  if (expectedVersion && !ver.value.Browser?.includes(expectedVersion)) {
    throw new Error('Browser version mismatch: ' + ver.value.Browser);
  }

  let browser;
  let cdp;
  try {
    const conn = await time(() => chromium.connectOverCDP(cdpUrl, { noDefaults: true, timeout: 10000 }));
    out.cdp_connect_ms = conn.ms;
    browser = conn.value;
    const page = browser.contexts()[0].pages()[0];

    if (mode === 'probe-device') {
      const probed = await page.evaluate(() => ({
        innerWidth: window.innerWidth,
        innerHeight: window.innerHeight,
        devicePixelRatio: window.devicePixelRatio,
        userAgent: navigator.userAgent,
        maxTouchPoints: navigator.maxTouchPoints,
        prefersColorSchemeDark: window.matchMedia('(prefers-color-scheme: dark)').matches,
        url: location.href,
      }));
      out.device_state_before_overrides = probed;
    }

    const emul = await time(async () => {
      await page.emulateMedia({ colorScheme: device?.colorScheme ?? 'light' });
      if (device && (device.viewport || device.userAgent || device.hasTouch || device.isMobile)) {
        cdp = await page.context().newCDPSession(page);
        if (device.viewport) {
          await cdp.send('Emulation.setDeviceMetricsOverride', {
            width: device.viewport.width,
            height: device.viewport.height,
            deviceScaleFactor: device.deviceScaleFactor ?? 1,
            mobile: Boolean(device.isMobile),
            screenWidth: device.screen?.width ?? device.viewport.width,
            screenHeight: device.screen?.height ?? device.viewport.height,
          });
        }
        if (device.hasTouch) {
          await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
        }
        if (device.userAgent) {
          await cdp.send('Emulation.setUserAgentOverride', { userAgent: device.userAgent });
        }
      }
    });
    out.emulate_device_ms = emul.ms;

    const ready = await time(async () => {
      const r = await fetch(httpUrl + '/signin', { signal: AbortSignal.timeout(5000) });
      if (!r.ok) throw new Error('/signin HTTP ' + r.status);
      return r.status;
    });
    out.ready_check_ms = ready.ms;

    if (mode === 'bench-b' || mode === 'probe-device') {
      const assertRes = await time(async () => {
        const text = (await page.locator('body').innerText({ timeout: 5000 })).trim();
        return { url: page.url(), body_len: text.length };
      });
      out.assertion_ms = assertRes.ms;
      out.assertion_result = assertRes.value;
    }

    const closeRes = await time(async () => {
      if (cdp) await cdp.detach().catch(() => {});
      await browser.close();
    });
    out.browser_close_ms = closeRes.ms;
    out.ok = true;
  } catch (err) {
    if (cdp) await cdp.detach().catch(() => {});
    if (browser) await browser.close().catch(() => {});
    throw err;
  }
} catch (err) {
  out.ok = false;
  out.error = String(err?.message ?? err);
}
console.log(JSON.stringify(out));
process.exit(out.ok ? 0 : 1);
