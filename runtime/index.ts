import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { createHash } from 'node:crypto';
import { test, expect, chromium, devices, type Browser, type CDPSession, type Page } from '@playwright/test';
import { existsSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { basename, extname, isAbsolute, join as joinPath, relative as relativePath, resolve as resolvePath } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import type { Reporter as PlaywrightReporter, TestResult, TestStep } from '@playwright/test/reporter';

export { test };

type Data = Record<string, any>;
type Context = { baseURL: string; root: string; page?: Page; httpURL: string; guestAdapter?: string; mockControl?: string };
type Check = () => Promise<void>;

const runOptions = JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{}');
const redactions = runOptions.redactFile
  ? readFileSync(runOptions.redactFile, 'utf8').split(/\r?\n/).filter(Boolean).sort((a, b) => b.length - a.length)
  : [];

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
  const target = new URL(p.path, ctx.httpURL ?? ctx.baseURL).href;
  const targetOrigin = new URL(target).origin;
  if (ctx.httpURL && targetOrigin !== ctx.httpURL) throw new Error("HTTP operation targets an external origin");
  const rawHeaders = (p.headers ?? {}) as Record<string, string>;
  const hasOrigin = Object.keys(rawHeaders).some((k) => k.toLowerCase() === 'origin');
  const headers = !observation && !hasOrigin ? { origin: targetOrigin, ...rawHeaders } : rawHeaders;
  const options = { method, headers, data: p.body, maxRedirects: 0, timeout: p.timeout ?? 2000 };
  const response = ctx.page
    ? await ctx.page.request.fetch(target, options)
    : await fetch(target, {
        method,
        headers: { ...(p.body === undefined || typeof p.body === 'string' ? {} : { 'content-type': 'application/json' }), ...headers },
        body: p.body === undefined ? undefined : typeof p.body === 'string' ? p.body : JSON.stringify(p.body),
        redirect: 'manual',
        signal: AbortSignal.timeout(options.timeout),
      });
  try {
    const status = typeof response.status === 'number' ? response.status : response.status();
    if (!observation) {
      if (status !== (p.status ?? 200)) throw new Error('Unexpected HTTP status ' + status);
      if (p.response !== undefined) {
        // Read this response once. Retrying a mutation could repeat its side effects.
        let body: unknown;
        try {
          body = await response.json();
        } catch {
          throw new Error('Expected a JSON response');
        }
        const { field, equals } = p.response;
        if (!isDeepStrictEqual(get(body, field), equals)) {
          throw new Error('HTTP response mismatch at ' + (field || 'root'));
        }
      }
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

async function sqlite(ctx: Context, p: Data): Promise<unknown> {
  if (!ctx.guestAdapter) throw new Error('SQLite and filesystem operations require environment.qemu.guest_adapter_port');
  return guestOperation(ctx.guestAdapter, p);
}

async function mockControl(ctx: Context, path: string, body?: Data): Promise<Data> {
  if (!ctx.mockControl) throw new Error('Mock operations require [mocks] configuration in pinball.toml');
  const response = await fetch(ctx.mockControl + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(5000),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error ?? 'Mock control request failed');
  return payload;
}

function mimeTypeForPath(filePath: string): string {
  switch (extname(filePath).toLowerCase()) {
    case '.png': return 'image/png';
    case '.jpg':
    case '.jpeg': return 'image/jpeg';
    case '.webp': return 'image/webp';
    case '.gif': return 'image/gif';
    case '.svg': return 'image/svg+xml';
    case '.pdf': return 'application/pdf';
    case '.txt': return 'text/plain';
    case '.json': return 'application/json';
    case '.csv': return 'text/csv';
    default: return 'application/octet-stream';
  }
}

export async function mutate(ctx: Context, p: Data, meta: Data): Promise<void> {
  await test.step(redact(p.op), async () => {
    try {
      switch (p.op) {
        case 'http.request': await http(ctx,p,false); break;
        case 'sqlite.exec': await sqlite(ctx,p); break;
        case 'mock.stub': await mockControl(ctx, '/stub', p); break;
        case 'mock.reset': await mockControl(ctx, '/reset', p); break;
        case 'browser.goto': await ctx.page!.goto(url(ctx,p.path)); break;
        case 'browser.cookie': await ctx.page!.context().addCookies([{ name:p.name,value:String(p.value),url:url(ctx,'/') }]); break;
        case 'browser.click': await locator(ctx.page!,p.locator).click(); break;
        case 'browser.fill': await locator(ctx.page!,p.locator).fill(String(p.value)); break;
        case 'browser.select': await locator(ctx.page!,p.locator).selectOption(String(p.value)); break;
        case 'browser.upload': {
          const rootDir = realpathSync(ctx.root);
          if (typeof p.path !== 'string' || !p.path || isAbsolute(p.path)) {
            throw new Error('browser.upload path must be relative to the project root');
          }
          const resolved = realpathSync(resolvePath(rootDir, p.path));
          const rel = relativePath(rootDir, resolved);
          if (rel.startsWith('..') || isAbsolute(rel)) {
            throw new Error('browser.upload path escapes project root');
          }
          const buffer = readFileSync(resolved);
          const mimeType = typeof p.mime_type === 'string' && p.mime_type ? p.mime_type : mimeTypeForPath(resolved);
          await locator(ctx.page!, p.locator).setInputFiles({
            name: basename(resolved),
            mimeType,
            buffer,
          });
          break;
        }
        default: throw new Error('Unsupported mutation');
      }
    } catch (error) {
      const detail = p.op === 'browser.goto' || p.op === 'browser.upload' || p.op === 'http.request' ? '\n' + errorDetail(error) : '';
      throw new Error('PINBALL_FAILURE: ' + p.op + ' failed at ' + location(meta.origin) + ' (' + location(meta.source) + ')' + detail);
    }
  });
}

async function read(ctx: Context, p: Data, readTimeout = 5000): Promise<unknown> {
  switch (p.op) {
    case 'http.read': return http(ctx,p,true);
    case 'sqlite.read': return sqlite(ctx,p);
    case 'fs.exists':
    case 'fs.text':
    case 'fs.size':
    case 'fs.modified': {
      if (!ctx.guestAdapter) throw new Error('SQLite and filesystem operations require environment.qemu.guest_adapter_port');
      return guestOperation(ctx.guestAdapter, p);
    }
    case 'mock.count': {
      const result = await mockControl(ctx, '/query', { service: p.service, method: p.method, path: p.path });
      return (result.requests as Data[]).length;
    }
    case 'mock.request': {
      const result = await mockControl(ctx, '/query', { service: p.service, method: p.method, path: p.path });
      const list = result.requests as Data[];
      const index = p.index ?? -1;
      const resolved = index < 0 ? list.length + index : index;
      const entry = list[resolved];
      if (!entry) throw new Error('No matching mock request found');
      const part = p.part ?? 'body';
      if (part === 'status') return entry.status;
      if (part === 'path') return entry.path;
      if (part === 'headers') {
        if (!p.field) return entry.headers;
        const target = String(p.field).toLowerCase();
        const found = Object.entries(entry.headers as Record<string, string>)
          .find(([k]) => k.toLowerCase() === target);
        if (!found) throw new Error('Mock request header is missing');
        return found[1];
      }
      if (p.field) {
        const parsed = entry.body_json !== null && entry.body_json !== undefined
          ? entry.body_json
          : JSON.parse(entry.body || 'null');
        return get(parsed, p.field);
      }
      return entry.body_json !== null && entry.body_json !== undefined ? entry.body_json : entry.body;
    }
    case 'browser.text': return (await locator(ctx.page!,p.locator).innerText({timeout:readTimeout})).trim();
    case 'browser.title': return ctx.page!.title();
    case 'browser.url': {
      const href = ctx.page!.url();
      if (!p.part || p.part === 'href') return href;
      const parsed = new URL(href);
      return p.part === 'pathname' ? parsed.pathname : parsed.pathname + parsed.search;
    }
    case 'browser.value': return locator(ctx.page!,p.locator).inputValue({timeout:readTimeout});
    case 'browser.attribute': return locator(ctx.page!,p.locator).getAttribute(p.name,{timeout:readTimeout});
    case 'browser.visible': return locator(ctx.page!,p.locator).isVisible();
    case 'browser.enabled': return locator(ctx.page!,p.locator).isEnabled({timeout:readTimeout});
    default: throw new Error('Unsupported observation');
  }
}

type Scalar = string | number | boolean;

// One instance per leaf execution. Snapshots never contain these bindings.
export class ScenarioValues {
  private readonly values = new Map<string, Scalar>();

  async remember(ctx: Context, n: Data): Promise<void> {
    await test.step(redact(n.phrase), async () => {
      const name = n.as;
      const failure = 'PINBALL_FAILURE: remember $' + name + ' at ' + location(n.origin);
      if (this.values.has(name)) throw new Error(failure + ': already defined');
      const primitive = this.bind(n.read);
      let value: unknown;
      try {
        value = await read(ctx, primitive, primitive.timeout);
      } catch (error) {
        throw new Error(failure + ': failed to read ' + n.id + ' (' + location(n.source) + ')\n' + errorDetail(error));
      }
      if (typeof value !== 'string' && typeof value !== 'boolean' &&
          !(typeof value === 'number' && Number.isFinite(value))) {
        throw new Error(failure + ': expected a string, number or boolean');
      }
      this.values.set(name, value);
    });
  }

  // Only compiler-generated nodes are resolved. Captured strings stay literal.
  bind(template: Data): Data {
    const resolve = (node: any): any => {
      if (node === null || typeof node !== 'object') return node;
      if (Array.isArray(node)) return node.map(resolve);
      if (Object.hasOwn(node, '$pinballJoin')) return node.$pinballJoin.map(resolve).join('');
      if (Object.hasOwn(node, '$pinballRef')) {
        const name = node.$pinballRef;
        const value = this.values.get(name);
        const type = node.type === 'quoted' ? 'string' : node.type;
        if (value === undefined || (type === 'integer' ? !Number.isSafeInteger(value) : typeof value !== type)) {
          throw new Error('PINBALL_FAILURE: expected $' + name + ' to be ' + type);
        }
        return value;
      }
      return Object.fromEntries(Object.entries(node).map(([key, value]) => [key, resolve(value)]));
    };
    return resolve(template);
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
    const readTimeout = compare.timeout ? Math.min(1000, compare.timeout) : undefined;
    const check = async () => {
      try {
        const evidence = n.read ? { actual: await read(ctx,n.read,readTimeout) } :
          Object.fromEntries(await Promise.all(Object.entries(n.reads).map(async ([k,p]) => [k,await read(ctx,p as Data,readTimeout)])));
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
  source?: Data;
  cassette?: string;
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

export function snapshotEntries(branches: BranchStep[], config: Data, project: Data) {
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
  const branchIdentity = {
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
  const branchProject = project.name;
  return branches.map(branch => {
    let cassetteHash: string | undefined;
    if (config.mocks?.dir && branch.cassette) {
      const cassettePath = joinPath(config.mocks.dir, branch.cassette);
      if (existsSync(cassettePath)) {
        cassetteHash = createHash('sha256').update(readFileSync(cassettePath)).digest('hex');
      }
    }
    const key: string = createHash('sha256').update(JSON.stringify({
      parent, definition: branch.signature, identity: branchIdentity, project: branchProject,
      ...(cassetteHash ? { cassette: cassetteHash } : {}),
    })).digest('hex');
    const entry = {
      name: branch.name, parent, key,
      fingerprints: {
        branch: createHash('sha256').update(branch.signature).digest('hex'),
        environment: createHash('sha256').update(JSON.stringify(branchIdentity)).digest('hex'),
        project: branchProject,
        ...(cassetteHash ? { cassette: cassetteHash } : {}),
      },
    };
    parent = key;
    return entry;
  });
}

export async function physicalBranches(
  branches: BranchStep[],
  leaf: (ctx: Context) => Promise<void>,
  options: { browser?: boolean; name?: string; source?: Data; cassette?: string } = {},
) {
  const useBrowser = options.browser !== false;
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

  const reconnect = async (key: string | null, writableRam = false): Promise<Context> => {
    await closeBrowser();
    let endpoint;
    try {
      endpoint = await request('boot', { key, writable_ram: writableRam });
    } catch (error) {
      throw await startupError(key ? 'QEMU snapshot restore failed' : 'QEMU boot failed', error);
    }
    const deadline = Date.now() + config.timeout_seconds * 1000;
    let error: unknown;
    let stage = useBrowser ? 'Chromium/CDP unavailable' : 'Guest application readiness failed';
    while (Date.now() < deadline) {
      try {
        let page: Page | undefined;
        if (useBrowser) {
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
          page = pages[0];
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
          if (page) {
            const validation = await page.request.get(endpoint.http + config.restore_path, { timeout: 1000, maxRedirects: 0 });
            try {
              if (!validation.ok()) throw new Error('Guest rejected restored application state');
            } finally { await validation.dispose(); }
          } else {
            const validation = await fetch(endpoint.http + config.restore_path, { redirect: 'manual', signal: AbortSignal.timeout(1000) });
            if (!validation.ok) throw new Error('Guest rejected restored application state');
          }
        }
        return {
          page,
          baseURL: 'http://127.0.0.1:' + config.app_port,
          root: config.root,
          httpURL: endpoint.http,
          guestAdapter: endpoint.adapter,
          mockControl: endpoint.mockControl,
        };
      } catch (cause) {
        error = cause;
        await closeBrowser();
        await new Promise(resolve => setTimeout(resolve, 50));
      }
    }
    const exit = await request('guest-exit').catch(() => null);
    if (typeof exit === 'number') {
      throw await startupError('QEMU exited before guest readiness', new Error('Exit status ' + exit));
    }
    throw await startupError(stage, error);
  };

  const entries = snapshotEntries(branches, config, project);
  const setMockScope = async (active: Context, payload: Data) => {
    if (active.mockControl && config.mocks) {
      await mockControl(active, '/scope', { ...payload, mode: config.mocks.mode });
    }
  };
  const flushMockScope = async (active: Context, failure: unknown): Promise<Data | undefined> => {
    if (active.mockControl && config.mocks) {
      try {
        return await mockControl(active, '/flush', {});
      } catch (error) {
        const message = 'PINBALL_MOCK_ERROR: Failed to flush mock scope: ' + errorDetail(error);
        if (failure instanceof Error) {
          failure.message += '\n' + message;
          throw failure;
        }
        throw new Error(message, { cause: failure ?? error });
      }
    }
    return undefined;
  };
  const appendMockDiagnostics = (error: unknown, flushed: Data | undefined): unknown => {
    const details: string[] = [];
    const transportErrors = flushed?.transport_errors as string[] | undefined;
    if (transportErrors?.length) {
      details.push(...transportErrors.map(msg => 'PINBALL_MOCK_ERROR: ' + msg));
    }
    const misses = flushed?.misses as Data[] | undefined;
    if (misses?.length) {
      details.push(...misses.map(m => m.message));
    }
    if (!details.length) return error;
    const detail = details.join('\n');
    if (error instanceof Error) {
      return new Error(error.message + '\n' + detail);
    }
    return new Error(String(error) + '\n' + detail);
  };
  const captureFailure = async (active: Context | undefined) => {
    if (runOptions.unsafeArtifacts && useBrowser && active?.page) {
      const path = test.info().outputPath('failure.png');
      const ok = await active.page.screenshot({ path }).then(() => true, () => false);
      if (ok) {
        await test.info().attach('failure.png', { path, contentType: 'image/png' });
      }
    }
  };
  try {
    const restoreBranch = async (index: number, writableRam = false): Promise<Context | undefined> => {
      try {
        const started = performance.now();
        const restored = await reconnect(entries[index].key, writableRam);
        await test.step('Restore cached branch ' + entries[index].name, async () => {
          await test.info().attach('restore timing', {
            body: JSON.stringify({ duration_ms: performance.now() - started }),
            contentType: 'application/json',
          });
        });
        return restored;
      } catch {
        invalidated.add(entries[index].key);
        await test.step('Invalidated cached branch ' + entries[index].name, async () => {});
        return undefined;
      }
    };
    let ctx: Context | undefined;
    const invalidated = new Set<string>();
    while (true) {
      const lookup = await request('lookup', { entries });
      if (lookup.failure) {
        test.info().annotations.push({ type: 'pinball-blocked', description: lookup.failure });
        test.skip(true, 'Blocked by failed branch ' + lookup.failure);
        return;
      }
      let deepest = -1;
      for (let i = entries.length - 1; i >= 0; i--) {
        if (lookup.hits.includes(entries[i].key) && !invalidated.has(entries[i].key)) {
          deepest = i;
          break;
        }
      }
      let restart = false;
      for (let i = deepest + 1; i < branches.length; i++) {
        const lockState = await request('lock_build', {
          entry: { ...entries[i], invalidated: invalidated.has(entries[i].key) },
        });
        if (lockState.status === 'failed') {
          test.info().annotations.push({ type: 'pinball-blocked', description: lockState.failure });
          test.skip(true, 'Blocked by failed branch ' + lockState.failure);
          return;
        }
        if (lockState.status === 'hit') {
          deepest = i;
          ctx = undefined;
          continue;
        }
        if (!ctx) {
          if (i > 0) {
            ctx = await restoreBranch(i - 1, true);
            if (!ctx) {
              await closeBrowser();
              await request('unlock');
              restart = true;
              break;
            }
          } else {
            ctx = await reconnect(null, true);
          }
        }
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
        try {
          const active = ctx;
          await test.step('Create snapshot ' + branches[i].name, async () => {
            await setMockScope(active, {
              kind: 'branch',
              scenario: branches[i].name,
              source: branches[i].source,
              cassette: branches[i].cassette,
            });
            let flushed: Data | undefined;
            let runError: unknown;
            try {
              await branches[i].run(active);
            } catch (error) {
              runError = error;
            } finally {
              flushed = await flushMockScope(active, runError);
            }
            if (runError !== undefined) {
              throw appendMockDiagnostics(runError, flushed);
            }
            if ((flushed?.transport_errors as string[] | undefined)?.length) {
              throw new Error('Mock upstream error: ' + (flushed!.transport_errors as string[]).join('; '));
            }
            if (config.quiesce_path) {
              const response = active.page
                ? await active.page.request.post(active.httpURL + config.quiesce_path, {
                    timeout: config.timeout_seconds * 1000, maxRedirects: 0,
                  })
                : await fetch(active.httpURL + config.quiesce_path, {
                    method: 'POST', redirect: 'manual', signal: AbortSignal.timeout(config.timeout_seconds * 1000),
                  });
              try {
                const ok = typeof response.ok === 'function' ? response.ok() : response.ok;
                if (!ok) throw new Error('Guest rejected snapshot preparation');
              } finally {
                if ('dispose' in response) await response.dispose();
              }
            }
            await closeBrowser();
            await request('save', { key: entries[i].key });
          });
        } catch (error) {
          await captureFailure(ctx);
          if (error instanceof Error && error.message.includes('PINBALL_FAILURE:')) {
            await request('failed', entries[i]);
          }
          throw error;
        }
        invalidated.delete(entries[i].key);
        deepest = i;
        ctx = undefined;
      }
      if (restart) continue;
      if (branches.length > 0 && !ctx) {
        ctx = await restoreBranch(branches.length - 1, false);
        if (!ctx) {
          await closeBrowser();
          await request('unlock');
          continue;
        }
      }
      break;
    }
    await request('unlock');
    const active = ctx ?? await reconnect(null, false);
    await setMockScope(active, {
      kind: 'test',
      scenario: options.name ?? test.info().title,
      source: options.source,
      cassette: options.cassette,
    });
    let flushed: Data | undefined;
    let leafError: unknown;
    try {
      await leaf(active);
    } catch (error) {
      leafError = error;
      await captureFailure(active);
    } finally {
      flushed = await flushMockScope(active, leafError);
    }
    if (leafError !== undefined) {
      throw appendMockDiagnostics(leafError, flushed);
    }
    if ((flushed?.transport_errors as string[] | undefined)?.length) {
      throw new Error('Mock upstream error: ' + (flushed!.transport_errors as string[]).join('; '));
    }
  } finally {
    try { await closeBrowser(); }
    finally {
      worker.stdin.end();
      await exited;
    }
  }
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
