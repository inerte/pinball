import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { createHash } from 'node:crypto';
import { test as base, expect, chromium, devices, type Browser, type CDPSession, type Page } from '@playwright/test';
import { readFileSync, writeFileSync } from 'node:fs';
import { mkdtemp, readFile, realpath, rm, stat } from 'node:fs/promises';
import { relative, resolve, isAbsolute, join } from 'node:path';
import { tmpdir } from 'node:os';
import { pathToFileURL } from 'node:url';
import { DatabaseSync, constants } from 'node:sqlite';
import { isDeepStrictEqual } from 'node:util';
import type { Reporter as PlaywrightReporter, TestResult, TestStep } from '@playwright/test/reporter';

type Data = Record<string, any>;
type Context = { workDir: string; baseURL?: string; page?: Page; isolated?: boolean; httpURL?: string; guestAdapter?: string };
type Check = () => Promise<void>;

const runOptions = JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{}');
const redactions = runOptions.redactFile
  ? readFileSync(runOptions.redactFile, 'utf8').split(/\r?\n/).filter(Boolean).sort((a, b) => b.length - a.length)
  : [];

export const test = base.extend<{ pinball: Context }>({
  pinball: async ({}, use) => {
    const workDir = await realpath(await mkdtemp(join(tmpdir(), 'pinball-')));
    let fixture: { isolated?: boolean; baseURL?: string; close?: () => Promise<void> } | undefined;
    try {
      const file = process.env.PINBALL_FIXTURE;
      if (file) {
        const module = await import(pathToFileURL(resolve(process.env.PINBALL_ROOT!, file)).href);
        fixture = await module.start({ workDir });
      }
      await use({ workDir, baseURL: fixture?.baseURL ?? runOptions.baseURL, isolated: fixture?.isolated === true && !!fixture.baseURL });
    } finally {
      try { await fixture?.close?.(); } finally { await rm(workDir, { recursive: true, force: true }); }
    }
  },
});

function redact(value: string): string {
  for (const secret of redactions) value = value.replaceAll(secret, '[REDACTED]');
  return value;
}

function errorDetail(error: unknown): string {
  const cause = error instanceof Error && error.cause instanceof Error ? '\n' + error.cause.message : '';
  const message = redact((error instanceof Error ? error.message : String(error)) + cause)
    .replace(/[\x00-\x08\x0b-\x1f\x7f]/g, '');
  return message.replace(/https?:\/\/[^\s"'<>]+/g, value => {
    try {
      const url = new URL(value);
      return url.origin + url.pathname;
    } catch {
      return '[URL]';
    }
  }).slice(0, 1600);
}

function safe(value: unknown): string {
  return redact(JSON.stringify(value) ?? 'undefined');
}

function location(source: Data): string {
  return source ? source.file + ':' + source.line + ':' + source.column : '?';
}

function get(value: any, pointer: string | undefined): any {
  if (pointer === undefined || pointer === '') return value;
  if (!pointer.startsWith('/')) throw new Error('JSON field must be a JSON Pointer');
  return pointer.slice(1).split('/').reduce((current, token) => {
    const key = token.replaceAll('~1','/').replaceAll('~0','~');
    if (current == null || !Object.hasOwn(current,key)) throw new Error('JSON field is missing');
    return current[key];
  }, value);
}

function url(ctx: Context, path: string): string {
  return new URL(path, ctx.baseURL).href;
}

async function workPath(ctx: Context, path: string): Promise<string> {
  const target = resolve(ctx.workDir, path);
  const within = (candidate: string) => {
    const rel = relative(ctx.workDir, candidate);
    if (rel === '..' || rel.startsWith('../') || rel.startsWith('..\\') || isAbsolute(rel)) {
      throw new Error('Path must stay within the fixture directory');
    }
  };
  within(target);
  try { within(await realpath(target)); }
  catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error; }
  return target;
}

function locator(page: Page, spec: Data): any {
  const scope = spec.scope ? locator(page, spec.scope) : page;
  if (spec.role) return scope.getByRole(spec.role, { name: spec.name, exact: true });
  if (spec.label) return scope.getByLabel(spec.label, { exact: true });
  if (spec.text) return scope.getByText(spec.text, { exact: true });
  if (spec.testid) return scope.getByTestId(spec.testid);
  if (spec.css) return scope.locator(spec.css);
  throw new Error('Missing locator strategy');
}

async function http(ctx: Context, p: Data, observation: boolean): Promise<unknown> {
  const method = p.method ?? 'GET';
  if (observation && !['GET','HEAD'].includes(method)) throw new Error('Unsafe observation method');
  const options = { method, headers:p.headers, data:p.body, maxRedirects:0, timeout: p.timeout ?? 2000 };
  const target = new URL(p.path, ctx.httpURL ?? ctx.baseURL).href;
  if (ctx.httpURL && new URL(target).origin !== ctx.httpURL) throw new Error("HTTP operation targets an external origin");
  const response = ctx.page
    ? await ctx.page.request.fetch(target, options)
    : await fetch(target, {
        method, headers: { ...(p.body === undefined ? {} : { 'content-type':'application/json' }), ...p.headers },
        body:p.body === undefined ? undefined : JSON.stringify(p.body), redirect:'manual',
        signal:AbortSignal.timeout(options.timeout),
      });
  try {
    const status = typeof response.status === 'number' ? response.status : response.status();
    if (!observation) {
      if (status !== (p.status ?? 200)) throw new Error('Unexpected HTTP status ' + status);
      return;
    }
    if (p.result === 'status') return status;
    if (status < 200 || status >= 300) throw new Error('Unexpected HTTP status ' + status);
    if (p.result === 'text') return response.text();
    return get(await response.json(), p.field);
  } finally {
    if ('dispose' in response) await response.dispose();
    else if (response.body && !response.bodyUsed) await response.body.cancel();
  }
}

async function guestOperation(endpoint: string, operation: Data): Promise<unknown> {
  const response = await fetch(endpoint + '/operation', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(operation),
    signal: AbortSignal.timeout(operation.timeout ?? 3000),
  });
  if (!response.ok) throw new Error('Guest adapter operation failed');
  return (await response.json()).value;
}

async function sqlite(ctx: Context, p: Data, readOnly: boolean): Promise<unknown> {
  if (ctx.guestAdapter) return guestOperation(ctx.guestAdapter, p);
  const db = new DatabaseSync(await workPath(ctx, p.path ?? 'app.sqlite'), { readOnly });
  try {
    if (readOnly) {
      const {SQLITE_DENY, SQLITE_OK, SQLITE_SELECT, SQLITE_READ, SQLITE_FUNCTION} = constants;
      const functions = ['count','sum','min','max','avg','coalesce','lower','upper','length'];
      db.setAuthorizer((op, _first, second) =>
        op === SQLITE_READ || op === SQLITE_SELECT || (op === SQLITE_FUNCTION && functions.includes(second ?? '')) ? SQLITE_OK : SQLITE_DENY);
    }
    const stmt = db.prepare(p.sql);
    if (stmt.sourceSQL.trim().replace(/;$/, '') !== p.sql.trim().replace(/;$/, '')) throw new Error('Expected one SQL statement');
    if (!readOnly) return stmt.run(...(p.args ?? []));
    const rows = stmt.all(...(p.args ?? []));
    if (p.result === 'rows') return rows.map(row => ({ ...row }));
    if (rows.length !== 1 || Object.keys(rows[0]).length !== 1) throw new Error('Expected one SQLite scalar');
    return Object.values(rows[0])[0];
  } finally { db.close(); }
}

export async function mutate(ctx: Context, p: Data, meta: Data): Promise<void> {
  await test.step(redact(p.op), async () => {
    try {
      switch (p.op) {
        case 'http.request': await http(ctx,p,false); break;
        case 'sqlite.exec': await sqlite(ctx,p,false); break;
        case 'browser.goto': await ctx.page!.goto(url(ctx,p.path)); break;
        case 'browser.cookie': await ctx.page!.context().addCookies([{ name:p.name,value:String(p.value),url:url(ctx,'/') }]); break;
        case 'browser.click': await locator(ctx.page!,p.locator).click(); break;
        case 'browser.fill': await locator(ctx.page!,p.locator).fill(String(p.value)); break;
        case 'browser.select': await locator(ctx.page!,p.locator).selectOption(String(p.value)); break;
        default: throw new Error('Unsupported mutation');
      }
    } catch (error) {
      const detail = p.op === 'browser.goto' ? '\n' + errorDetail(error) : '';
      throw new Error('PINBALL_FAILURE: ' + p.op + ' failed at ' + location(meta.origin) + ' (' + location(meta.source) + ')' + detail);
    }
  });
}

async function read(ctx: Context, p: Data): Promise<unknown> {
  switch (p.op) {
    case 'http.read': return http(ctx,p,true);
    case 'sqlite.read': return sqlite(ctx,p,true);
    case 'fs.exists':
    case 'fs.text':
    case 'fs.size':
    case 'fs.modified': {
      if (ctx.guestAdapter) return guestOperation(ctx.guestAdapter, p);
      const path = await workPath(ctx,p.path);
      if (p.op === 'fs.text') return readFile(path,'utf8');
      try {
        const info = await stat(path);
        if (p.op === 'fs.exists') return true;
        return p.op === 'fs.size' ? info.size : info.mtimeMs;
      } catch (error) {
        if (p.op === 'fs.exists' && (error as NodeJS.ErrnoException).code === 'ENOENT') return false;
        throw error;
      }
    }
    case 'browser.text': return (await locator(ctx.page!,p.locator).innerText({timeout:1000})).trim();
    case 'browser.title': return ctx.page!.title();
    case 'browser.url': {
      const href = ctx.page!.url();
      if (!p.part || p.part === 'href') return href;
      const parsed = new URL(href);
      return p.part === 'pathname' ? parsed.pathname : parsed.pathname + parsed.search;
    }
    case 'browser.value': return locator(ctx.page!,p.locator).inputValue({timeout:1000});
    case 'browser.attribute': return locator(ctx.page!,p.locator).getAttribute(p.name,{timeout:1000});
    case 'browser.visible': return locator(ctx.page!,p.locator).isVisible();
    case 'browser.enabled': return locator(ctx.page!,p.locator).isEnabled({timeout:1000});
    default: throw new Error('Unsupported observation');
  }
}

function normalize(value: unknown, spec: Data): unknown {
  if (spec.scale === undefined || typeof value !== 'string') return value;
  const prefix = spec.prefix ?? '';
  if (!value.startsWith(prefix)) throw new Error('Observed value lacks expected prefix');
  const raw = value.slice(prefix.length);
  if (!/^-?\d+(?:\.\d+)?$/.test(raw)) throw new Error('Observed value is not a decimal');
  const [whole, fraction = ''] = raw.replace(/^-/, '').split('.');
  if (fraction.length > spec.scale) throw new Error('Observed value exceeds decimal precision');
  const integer = Number(whole + fraction.padEnd(spec.scale,'0')) * (raw.startsWith('-') ? -1 : 1);
  if (!Number.isSafeInteger(integer)) throw new Error('Observed value outside safe integer range');
  return integer;
}

export async function observe(ctx: Context, n: Data): Promise<void> {
  await test.step(redact(n.phrase ?? n.id), async () => {
    const compare = n.compare;
    const operator = ['equals','contains','matches','greater_than'].find(k => Object.hasOwn(compare,k))!;
    let actual: unknown, expected: unknown = compare[operator], issue = '';
    const check = async () => {
      try {
        const evidence = n.read ? { actual: await read(ctx,n.read) } :
          Object.fromEntries(await Promise.all(Object.entries(n.reads).map(async ([k,p]) => [k,await read(ctx,p as Data)])));
        if (compare.left && !Object.hasOwn(evidence,compare.left)) throw new Error('Unknown left evidence');
        if (compare.right && !Object.hasOwn(evidence,compare.right)) throw new Error('Unknown right evidence');
        const raw = evidence[compare.left ?? 'actual'];
        actual = raw;
        expected = compare.right ? normalize(evidence[compare.right],compare) : compare[operator];
        const normalized = normalize(raw,compare);
        issue = '';
        switch (operator) {
          case 'equals': return isDeepStrictEqual(normalized,expected);
          case 'contains': return typeof normalized === 'string' && typeof expected === 'string' && normalized.includes(expected);
          case 'matches': return typeof normalized === 'string' && new RegExp(String(expected)).test(normalized);
          case 'greater_than': return typeof normalized === 'number' && typeof expected === 'number' && normalized > expected;
        }
      } catch (error) {
        issue = error instanceof Error ? redact(error.message.split('\n')[0]) : 'Unavailable evidence';
        return false;
      }
    };
    try {
      if (compare.timeout) await expect.poll(check,{timeout:compare.timeout}).toBe(true);
      else expect(await check()).toBe(true);
    } catch {
      throw new Error('PINBALL_FAILURE: ' + n.id + ' at ' + location(n.origin) + ' (' + location(n.source) + ')\n'
        + '  Expected ' + operator + ' ' + safe(expected) + '\n  Observed ' + safe(actual)
        + (issue ? '\n  Evidence: ' + issue : ''));
    }
  });
}

type BranchStep = {
  name: string;
  signature: string;
  run: (ctx: Context) => Promise<void>;
};

export function deviceUse(name: string, browser?: string | null): Data {
  const descriptor = devices[name];
  if (!descriptor) throw new Error('Unknown Playwright device: ' + name);
  const { defaultBrowserType: _ignored, ...rest } = descriptor;
  if (browser === 'firefox') delete (rest as Data).isMobile;
  return rest;
}

export async function physicalBranches(branches: BranchStep[], leaf: (ctx: Context) => Promise<void>) {
  const config = JSON.parse(process.env.PINBALL_QEMU_CONFIG!);
  const project = test.info().project;
  const worker = spawn('python3', [config.program], { stdio: ['pipe', 'pipe', 'inherit'] });
  worker.stdin.on('error', () => {});
  let spawnError: Error | undefined;
  worker.on('error', (error: Error) => { spawnError = error; });
  const exited = new Promise<void>(resolveExit => worker.once('close', () => resolveExit()));
  const lines = createInterface({ input: worker.stdout })[Symbol.asyncIterator]();
  worker.stdin.write(JSON.stringify(config) + '\n');
  let hostBrowser: Browser | undefined;
  let cdpSession: CDPSession | undefined;
  const closeBrowser = async () => {
    await cdpSession?.detach().catch(() => {});
    cdpSession = undefined;
    await hostBrowser?.close();
    hostBrowser = undefined;
  };
  const request = async (command: string, data: Data = {}) => {
    worker.stdin.write(JSON.stringify({ command, ...data }) + '\n');
    const line = await lines.next();
    if (line.done) throw spawnError ?? new Error('QEMU worker exited before replying');
    const response = JSON.parse(line.value);
    if (response.error) throw new Error(response.error);
    return response.result;
  };

  const diagnostics = runOptions.qemuDiagnostics && runOptions.unsafeArtifacts;
  const startupError = async (stage: string, cause: unknown) => {
    let tail = '';
    if (diagnostics) {
      try {
        const serial = await request('serial-tail');
        if (serial) tail = '\nGuest serial tail:\n' + redact(serial).replace(/[\x00-\x08\x0b-\x1f\x7f]/g, '');
      } catch {
        // The worker might already have exited.
      }
    }
    return new Error(stage + ': ' + errorDetail(cause) + tail);
  };

  const reconnect = async (key: string | null): Promise<Context> => {
    await closeBrowser();
    let endpoint;
    try {
      endpoint = await request('boot', { key });
    } catch (error) {
      throw await startupError(key ? 'QEMU snapshot restore failed' : 'QEMU boot failed', error);
    }
    const deadline = Date.now() + config.timeout_seconds * 1000;
    let error: unknown;
    let stage = "Chromium/CDP unavailable";
    while (Date.now() < deadline) {
      try {
        stage = 'Chromium/CDP unavailable';
        const response = await fetch(endpoint.cdp + '/json/version', { signal: AbortSignal.timeout(1000) });
        if (!response.ok) throw new Error('CDP endpoint returned HTTP ' + response.status);
        const info = await response.json();
        if (!info.Browser?.includes(config.browser_version)) {
          throw new Error('Chromium build does not match the configured browser version');
        }
        hostBrowser = await chromium.connectOverCDP(endpoint.cdp, { noDefaults: true, timeout: 5000 });
        const contexts = hostBrowser.contexts();
        const pages = contexts[0]?.pages() ?? [];
        if (contexts.length !== 1 || pages.length !== 1) {
          throw new Error('The QEMU provider requires one Chromium context with one page');
        }
        const page = pages[0];
        const use = project.use as Data;
        await page.emulateMedia({ colorScheme: use.colorScheme ?? 'light' });
        if (use.viewport || use.userAgent || use.hasTouch || use.isMobile) {
          cdpSession = await page.context().newCDPSession(page);
          if (use.viewport) {
            await cdpSession.send('Emulation.setDeviceMetricsOverride', {
              width: use.viewport.width,
              height: use.viewport.height,
              deviceScaleFactor: use.deviceScaleFactor ?? 1,
              mobile: Boolean(use.isMobile),
              screenWidth: use.screen?.width ?? use.viewport.width,
              screenHeight: use.screen?.height ?? use.viewport.height,
            });
          }
          if (use.hasTouch) {
            await cdpSession.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
          }
          if (use.userAgent) {
            await cdpSession.send('Emulation.setUserAgentOverride', { userAgent: use.userAgent });
          }
        }
        if (config.ready_path) {
          stage = 'Guest application readiness failed';
          const ready = await fetch(endpoint.http + config.ready_path, { signal: AbortSignal.timeout(1000) });
          if (!ready.ok) throw new Error('Readiness endpoint returned HTTP ' + ready.status);
        }
        if (endpoint.adapter) {
          stage = 'Guest adapter readiness failed';
          const ready = await fetch(endpoint.adapter + '/health', { signal: AbortSignal.timeout(1000) });
          if (!ready.ok) throw new Error('Guest adapter readiness failed');
        }
        if (key && config.restore_path) {
          stage = 'Guest restore validation failed';
          const validation = await page.request.get(endpoint.http + config.restore_path, { timeout: 1000, maxRedirects: 0 });
          try {
            if (!validation.ok()) throw new Error('Guest rejected restored application state');
          } finally { await validation.dispose(); }
        }
        return { workDir: '', page, baseURL: 'http://127.0.0.1:' + config.app_port, httpURL: endpoint.http, guestAdapter: endpoint.adapter };
      } catch (cause) {
        error = cause;
        await closeBrowser();
        await new Promise(resolve => setTimeout(resolve, 150));
      }
    }
    const exit = await request('guest-exit').catch(() => null);
    if (typeof exit === 'number') {
      throw await startupError('QEMU exited before guest readiness', new Error('Exit status ' + exit));
    }
    throw await startupError(stage, error);
  };

  let parent: string | null = null;
  // Paths and runner policy only affect where and how a compatible guest runs.
  const use = project.use as Data;
  const deviceIdentity = use.viewport || use.userAgent || use.hasTouch || use.isMobile
    ? {
        viewport: use.viewport,
        screen: use.screen,
        deviceScaleFactor: use.deviceScaleFactor,
        isMobile: use.isMobile,
        hasTouch: use.hasTouch,
        userAgent: use.userAgent,
      }
    : undefined;
  const identity = {
    compatibility: config.identity,
    boot: config.kernel_args,
    memory_mib: config.memory_mib,
    cpus: config.cpus,
    browser_version: config.browser_version,
    app_port: config.app_port,
    cdp_port: config.cdp_port,
    guest_adapter_port: config.guest_adapter_port,
    quiesce_path: config.quiesce_path,
    ...(deviceIdentity ? { device: deviceIdentity } : {}),
  };
  const entries = branches.map(branch => {
    const key: string = createHash('sha256').update(JSON.stringify({
      parent, definition: branch.signature, identity, project: project.name,
    })).digest('hex');
    const entry = {
      name: branch.name, parent, key,
      fingerprints: {
        branch: createHash('sha256').update(branch.signature).digest('hex'),
        environment: createHash('sha256').update(JSON.stringify(identity)).digest('hex'),
        project: project.name,
      },
    };
    parent = key;
    return entry;
  });
  try {
    const lookup = await request('lookup', { entries });
    if (lookup.failure) {
      test.info().annotations.push({ type: 'pinball-blocked', description: lookup.failure });
      test.skip(true, 'Blocked by failed branch ' + lookup.failure);
      return;
    }
    let ctx: Context | undefined;
    let start = -1;
    for (let i = entries.length - 1; i >= 0; i--) {
      if (!lookup.hits.includes(entries[i].key)) continue;
      try {
        const started = performance.now();
        ctx = await reconnect(entries[i].key);
        await test.step('Restore cached branch ' + entries[i].name, async () => {
          await test.info().attach('restore timing', {
            body: JSON.stringify({ duration_ms: performance.now() - started }),
            contentType: 'application/json',
          });
        });
        start = i;
        break;
      } catch {
        await test.step('Invalidated cached branch ' + entries[i].name, async () => {});
      }
    }
    for (let i = start + 1; i < branches.length; i++) {
      const estimate = await request('estimate', { key: entries[i].key });
      if (estimate.estimated_bytes !== null) {
        const gib = (bytes: number) => (bytes / 1024 ** 3).toFixed(2) + ' GiB';
        const warning = estimate.estimated_bytes > estimate.remaining_quota_bytes
          ? ' may exceed quota'
          : '';
        await test.step(redact(
          'Snapshot estimate for ' + branches[i].name + warning + ': ' + gib(estimate.estimated_bytes)
          + ' based on ' + estimate.basis + ', ' + gib(estimate.remaining_quota_bytes) + ' available (advisory)'
        ), async () => {});
      }
      ctx ??= await reconnect(null);
      try {
        const active = ctx;
        await test.step('Create snapshot ' + branches[i].name, async () => {
          await branches[i].run(active);
          if (config.quiesce_path) {
            const response = await active.page!.request.post(active.httpURL + config.quiesce_path, {
              timeout: config.timeout_seconds * 1000, maxRedirects: 0,
            });
            try {
              if (!response.ok()) throw new Error('Guest rejected snapshot preparation');
            } finally { await response.dispose(); }
          }
          await closeBrowser();
          await request('save', { key: entries[i].key });
        });
      } catch (error) {
        if (error instanceof Error && error.message.includes('PINBALL_FAILURE:')) {
          await request('failed', entries[i]);
        }
        throw error;
      }
      ctx = await reconnect(entries[i].key);
    }
    await request('unlock');
    await leaf(ctx ?? await reconnect(null));
  } finally {
    try { await closeBrowser(); }
    finally {
      worker.stdin.end();
      await exited;
    }
  }
}

export async function replayBranch(ctx: Context, name: string, setup: Check): Promise<void> {
  if (!ctx.isolated) {
    throw new Error('Branch replay requires a fixture with an independent baseURL and isolated: true');
  }
  await test.step(redact('Replay branch ' + name), setup);
}

export async function verify(label: string, checks: Check[]): Promise<void> {
  await test.step(redact(label), async () => {
    const failures: string[] = [];
    for (const check of checks) {
      try { await check(); }
      catch (error) { failures.push(error instanceof Error ? redact(error.message) : 'Unavailable evidence'); }
    }
    if (failures.length) throw new Error(failures.join('\n'));
  });
}

export async function sequence(label: string, actions: Check[]): Promise<void> {
  await test.step(redact(label), async () => {
    for (const action of actions) await action();
  });
}

export class Reporter implements PlaywrightReporter {
  private behavioralFailure = false;
  private infrastructureFailure = false;
  onStepBegin(_test: unknown, _result: TestResult, step: TestStep) {
    if (step.title.startsWith('Snapshot estimate for ')) {
      console.error(redact(step.title));
    }
  }
  onError(error: { message?: string }) {
    this.infrastructureFailure = true;
    this.emit({ type:'error', message:redact(error.message ?? 'Playwright infrastructure error') });
  }
  onTestEnd(testCase: { title: string; annotations: { type: string; description?: string }[]; parent: { project(): { name: string } | undefined } }, result: TestResult) {
    const steps = result.steps.filter(step => step.category === 'test.step').map(function summarize(step): Data {
      return { title:redact(step.title), duration_ms:step.duration, passed:!step.error, children:step.steps.filter(s => s.category === 'test.step').map(summarize) };
    });
    const environment = testCase.parent.project()?.name;
    const errors = result.errors.map(e => redact(e.message ?? 'Execution failed'));
    if (result.status === 'failed' || result.status === 'timedOut' || result.status === 'interrupted') {
      if (result.status === 'failed' && errors.some(message => message.includes('PINBALL_FAILURE:'))) this.behavioralFailure = true;
      else this.infrastructureFailure = true;
    }
    const blocked = testCase.annotations.find(annotation => annotation.type === 'pinball-blocked')?.description;
    this.emit({ type:'test', title:redact(testCase.title), environment, status:blocked ? 'blocked' : result.status,
      blocked_by:blocked && redact(blocked), duration_ms:result.duration,
      steps, errors, attachments:runOptions.unsafeArtifacts ? result.attachments.flatMap(a => a.path ? [redact(a.path)] : []) : [] });
  }
  onEnd(result: { status: string }) {
    this.emit({ type:'summary',status:result.status });
    if (result.status !== 'passed' && this.behavioralFailure && !this.infrastructureFailure) {
      // Playwright's own exit code conflates these categories. The CLI consumes the reporter status file.
      if (process.env.PINBALL_STATUS) {
        writeFileSync(process.env.PINBALL_STATUS,'assertion');
      }
    }
  }
  private emit(event: Data) {
    if (process.env.PINBALL_JSON === '1') { console.log(JSON.stringify(event)); return; }
    if (event.type === 'test') {
      const icon = event.status === 'passed' ? '✓' : event.status === 'blocked' ? '–' : '✗';
      const blocked = event.blocked_by ? ' (blocked by ' + event.blocked_by + ')' : '';
      console.log(icon + ' ' + event.title + ' [' + event.environment + ']' + blocked);
      function print(steps: Data[], indent: string) {
        for (const step of steps) { console.log(indent + (step.passed ? '✓ ' : '✗ ') + step.title); print(step.children,indent+'  '); }
      }
      print(event.steps,'  ');
      for (const detail of [...event.errors,...event.attachments]) console.log(detail);
    } else console.log(event.message ?? event.status);
  }
}
