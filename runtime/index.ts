import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { createHash } from 'node:crypto';
import { test, chromium, devices, type Browser, type CDPSession, type Page } from '@playwright/test';
import { appendFileSync, existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { basename, extname, isAbsolute, join as joinPath, relative as relativePath, resolve as resolvePath } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import type { Reporter as PlaywrightReporter, TestResult, TestStep } from '@playwright/test/reporter';

export { test };

type Data = Record<string, any>;
type Context = { baseURL: string; root: string; page?: Page; httpURL: string; guestAdapter?: string; mockControl?: string; runHelper?: (name: string, timeout: number) => Promise<Data> };
type Check = () => Promise<void>;
type VerifyMode = 'polled' | 'unpolled';
type VerifyLeafEntry = { mode: VerifyMode; run: Check };
type VerifyStateEntry = { state: string; entries: VerifyEntry[] };
type VerifyEntry = Check | VerifyLeafEntry | VerifyStateEntry;
type ReadOptions = { timeout?: number; signal?: AbortSignal };

type OriginSlotState = { active: number; queue: Array<() => void> };
const originSlots = new Map<string, OriginSlotState>();

async function withOriginSlot<T>(
  origin: string,
  limit: number,
  signal: AbortSignal | undefined,
  fn: () => Promise<T>,
): Promise<T> {
  if (signal?.aborted) throw new Error('Observation aborted');
  let state = originSlots.get(origin);
  if (!state) {
    state = { active: 0, queue: [] };
    originSlots.set(origin, state);
  }
  if (state.active >= limit) {
    await new Promise<void>((resolve, reject) => {
      const grant = () => {
        signal?.removeEventListener('abort', onAbort);
        resolve();
      };
      const onAbort = () => {
        const idx = state!.queue.indexOf(grant);
        if (idx !== -1) state!.queue.splice(idx, 1);
        if (state!.active === 0 && state!.queue.length === 0) originSlots.delete(origin);
        reject(new Error('Observation aborted'));
      };
      state!.queue.push(grant);
      signal?.addEventListener('abort', onAbort, { once: true });
    });
  } else {
    state.active += 1;
  }
  try {
    if (signal?.aborted) throw new Error('Observation aborted');
    return await fn();
  } finally {
    const next = state.queue.shift();
    if (next) {
      // Transfer the slot directly to the queued waiter so active never exceeds limit.
      next();
    } else {
      state.active -= 1;
      if (state.active === 0) originSlots.delete(origin);
    }
  }
}

const runOptions = JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{}');
const redactFilePath = runOptions.redactFile || process.env.PINBALL_REDACT_FILE || '';
const redactions = redactFilePath
  ? readFileSync(redactFilePath, 'utf8').split(/\r?\n/).filter(Boolean).sort((a, b) => b.length - a.length)
  : [];

function redact(value: string): string {
  for (const secret of redactions) value = value.replaceAll(secret, '[REDACTED]');
  return value;
}

function sanitizeUrl(value: string): string {
  return value.replace(/https?:\/\/[^\s"'<>]+/g, raw => {
    try {
      const parsed = new URL(raw);
      return parsed.origin + parsed.pathname;
    } catch {
      return '[URL]';
    }
  });
}

function sanitizeTraceString(value: string, isUrlField = false): string {
  const cleaned = sanitizeUrl(redact(value).replace(/[\x00-\x08\x0b-\x1f\x7f]/g, ''));
  if (isUrlField) {
    const cut = cleaned.search(/[?#]/);
    return cut === -1 ? cleaned : cleaned.slice(0, cut);
  }
  return cleaned;
}

function sanitizeTraceValue(value: unknown, key?: string): unknown {
  if (typeof value === 'string') {
    const isUrlField = key !== undefined && (key.toLowerCase() === 'path' || key.toLowerCase() === 'url');
    return sanitizeTraceString(value, isUrlField);
  }
  if (Array.isArray(value)) return value.map(item => sanitizeTraceValue(item));
  if (value && typeof value === 'object') {
    const out: Data = {};
    for (const [k, v] of Object.entries(value as Data)) {
      out[sanitizeTraceString(k)] = sanitizeTraceValue(v, k);
    }
    return out;
  }
  return value;
}

const traceDir = process.env.PINBALL_TRACE_DIR || '';
let traceReady = false;
function traceNowUs(): number {
  return Math.round((performance.timeOrigin + performance.now()) * 1000);
}
function traceRecord(cat: string, name: string, tsUs: number, durUs: number, args: Data = {}): void {
  if (!traceDir) return;
  try {
    if (!traceReady) {
      mkdirSync(traceDir, { recursive: true, mode: 0o700 });
      traceReady = true;
    }
    const sanitizedArgs = sanitizeTraceValue(args) as Data;
    const line = JSON.stringify({
      cat: sanitizeTraceString(cat),
      name: sanitizeTraceString(name),
      ts_us: tsUs,
      dur_us: Math.max(0, Math.round(durUs)),
      pid: process.pid,
      tid: typeof sanitizedArgs.workerIndex === 'number' ? sanitizedArgs.workerIndex : 0,
      args: sanitizedArgs,
    }) + '\n';
    appendFileSync(joinPath(traceDir, 'node-' + process.pid + '.jsonl'), line, { mode: 0o600 });
  } catch {
    // Tracing must never affect test outcomes.
  }
}
function currentTestArgs(): Data {
  try {
    const info = test.info();
    return { test: info.title, project: info.project?.name, workerIndex: info.workerIndex };
  } catch {
    return {};
  }
}
async function traced<T>(cat: string, name: string, args: Data, fn: (a: Data) => Promise<T>): Promise<T> {
  if (!traceDir) return fn(args);
  const tsUs = traceNowUs();
  const start = performance.now();
  try {
    return await fn(args);
  } finally {
    traceRecord(cat, name, tsUs, (performance.now() - start) * 1000, args);
  }
}

function errorDetail(error: unknown): string {
  const cause = error instanceof Error && error.cause instanceof Error ? '\n' + error.cause.message : '';
  return sanitizeTraceString((error instanceof Error ? error.message : String(error)) + cause).slice(0, 1600);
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

async function http(ctx: Context, p: Data, observation: boolean, opts?: ReadOptions): Promise<unknown> {
  if (opts?.signal?.aborted) throw new Error('Observation aborted');
  const method = p.method ?? 'GET';
  if (observation && !['GET','HEAD'].includes(method)) throw new Error('Unsafe observation method');
  const target = new URL(p.path, ctx.httpURL ?? ctx.baseURL).href;
  const targetOrigin = new URL(target).origin;
  if (ctx.httpURL && targetOrigin !== ctx.httpURL) throw new Error("HTTP operation targets an external origin");
  const rawHeaders = (p.headers ?? {}) as Record<string, string>;
  const hasOrigin = Object.keys(rawHeaders).some((k) => k.toLowerCase() === 'origin');
  const headers = !observation && !hasOrigin ? { origin: targetOrigin, ...rawHeaders } : rawHeaders;
  const baseTimeout = p.timeout ?? 2000;
  const timeout = opts?.timeout !== undefined ? Math.max(1, Math.min(baseTimeout, opts.timeout)) : baseTimeout;
  const execute = async (): Promise<unknown> => {
    if (opts?.signal?.aborted) throw new Error('Observation aborted');
    const options = { method, headers, data: p.body, maxRedirects: 0, timeout };
    const timeoutSignal = !ctx.page ? AbortSignal.timeout(timeout) : undefined;
    const fetchSignal = !ctx.page
      ? (opts?.signal ? AbortSignal.any([opts.signal, timeoutSignal!]) : timeoutSignal)
      : undefined;
    const response = ctx.page
      ? await ctx.page.request.fetch(target, options)
      : await fetch(target, {
          method,
          headers: { ...(p.body === undefined || typeof p.body === 'string' ? {} : { 'content-type': 'application/json' }), ...headers },
          body: p.body === undefined ? undefined : typeof p.body === 'string' ? p.body : JSON.stringify(p.body),
          redirect: 'manual',
          signal: fetchSignal,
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
  };
  return observation ? withOriginSlot(targetOrigin, 64, opts?.signal, execute) : execute();
}

async function guestOperation(endpoint: string, operation: Data, opts?: ReadOptions): Promise<unknown> {
  return withOriginSlot(endpoint, 16, opts?.signal, async () => {
    const baseTimeout = operation.timeout ?? 3000;
    const timeout = opts?.timeout !== undefined ? Math.max(1, Math.min(baseTimeout, opts.timeout)) : baseTimeout;
    const timeoutSignal = AbortSignal.timeout(timeout);
    const signal = opts?.signal ? AbortSignal.any([opts.signal, timeoutSignal]) : timeoutSignal;
    const response = await fetch(endpoint + '/operation', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(operation),
      signal,
    });
    if (!response.ok) throw new Error('Guest adapter operation failed');
    return (await response.json()).value;
  });
}

async function sqlite(ctx: Context, p: Data, opts?: ReadOptions): Promise<unknown> {
  if (!ctx.guestAdapter) throw new Error('SQLite and filesystem operations require environment.qemu.guest_adapter_port');
  return guestOperation(ctx.guestAdapter, p, opts);
}

async function mockControl(ctx: Context, path: string, body?: Data, opts?: ReadOptions): Promise<Data> {
  if (!ctx.mockControl) throw new Error('Mock operations require [mocks] configuration in pinball.toml');
  return withOriginSlot(ctx.mockControl, 16, opts?.signal, async () => {
    const baseTimeout = 5000;
    const timeout = opts?.timeout !== undefined ? Math.max(1, Math.min(baseTimeout, opts.timeout)) : baseTimeout;
    const timeoutSignal = AbortSignal.timeout(timeout);
    const signal = opts?.signal ? AbortSignal.any([opts.signal, timeoutSignal]) : timeoutSignal;
    const response = await fetch(ctx.mockControl + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: body === undefined ? undefined : { 'content-type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error ?? 'Mock control request failed');
    return payload;
  });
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
    const tArgs = traceDir ? { ...currentTestArgs(), op: p.op, id: meta.id, path: typeof p.path === 'string' ? p.path : undefined } : {};
    await traced('step', 'step.mutate', tArgs, async () => {
      try {
        switch (p.op) {
          case 'helper.run': {
            const timeout = p.timeout ?? 15000;
            const result = await ctx.runHelper?.(p.name, timeout).catch(() => undefined);
            if (result?.status === 'exit' && result.code === 0) break;
            const detail = result?.status === 'timeout' ? `timed out after ${timeout} ms`
              : result?.status === 'exit' && Number.isInteger(result.code) && result.code >= -128 && result.code <= 255
                ? `exited with status ${result.code}` : 'execution or cleanup could not be confirmed';
            throw new Error(detail);
          }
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
        const detail = p.op === 'browser.goto' || p.op === 'browser.upload' || p.op === 'http.request' || p.op === 'helper.run' ? '\n' + errorDetail(error) : '';
        throw new Error('PINBALL_FAILURE: ' + p.op + ' failed at ' + location(meta.origin) + ' (' + location(meta.source) + ')' + detail);
      }
    });
  });
}

async function read(ctx: Context, p: Data, readTimeout = 5000, signal?: AbortSignal, remainingBudgetMs?: number): Promise<unknown> {
  if (signal?.aborted) throw new Error('Observation aborted');
  const opts: ReadOptions = { timeout: remainingBudgetMs, signal };
  switch (p.op) {
    case 'http.read': return http(ctx,p,true,opts);
    case 'sqlite.read': return sqlite(ctx,p,opts);
    case 'fs.exists':
    case 'fs.text':
    case 'fs.size':
    case 'fs.modified': {
      if (!ctx.guestAdapter) throw new Error('SQLite and filesystem operations require environment.qemu.guest_adapter_port');
      return guestOperation(ctx.guestAdapter, p, opts);
    }
    case 'mock.count': {
      const result = await mockControl(ctx, '/query', { service: p.service, method: p.method, path: p.path }, opts);
      return (result.requests as Data[]).length;
    }
    case 'mock.request': {
      const result = await mockControl(ctx, '/query', { service: p.service, method: p.method, path: p.path }, opts);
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
      const tArgs = traceDir ? { ...currentTestArgs(), id: n.id, as: n.as, op: n.read?.op } : {};
      await traced('step', 'step.remember', tArgs, async () => {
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

const POLL_INTERVALS = [50, 100, 150, 250];

export async function observe(ctx: Context, n: Data): Promise<void> {
  await test.step(redact(n.phrase ?? n.id), async () => {
    const compare = n.compare;
    const operator = ['equals','contains','matches','greater_than'].find(k => Object.hasOwn(compare,k))!;
    let actual: unknown, expected: unknown = compare[operator], issue = '';
    let attempts = 0;
    const pollTimeout = typeof compare.timeout === 'number' && compare.timeout > 0 ? compare.timeout : 0;
    const tArgs = traceDir ? { ...currentTestArgs(), id: n.id, op: n.read?.op ?? 'multi', polled: pollTimeout > 0 } : {};
    await traced('step', 'step.observe', tArgs, async (a) => {
      const check = async (locatorTimeout?: number, signal?: AbortSignal, remainingBudgetMs?: number): Promise<boolean> => {
        attempts += 1;
        try {
          const evidence = n.read
            ? { actual: await read(ctx, n.read, locatorTimeout, signal, remainingBudgetMs) }
            : Object.fromEntries(await Promise.all(Object.entries(n.reads).map(async ([k, p]) =>
                [k, await read(ctx, p as Data, locatorTimeout, signal, remainingBudgetMs)])));
          if (compare.left && !Object.hasOwn(evidence, compare.left)) throw new Error('Unknown left evidence');
          if (compare.right && !Object.hasOwn(evidence, compare.right)) throw new Error('Unknown right evidence');
          const raw = evidence[compare.left ?? 'actual'];
          actual = raw;
          expected = compare.right ? normalize(evidence[compare.right], compare) : compare[operator];
          const normalized = normalize(raw, compare);
          issue = '';
          switch (operator) {
            case 'equals': return isDeepStrictEqual(normalized, expected);
            case 'contains': return typeof normalized === 'string' && typeof expected === 'string' && normalized.includes(expected);
            case 'matches': return typeof normalized === 'string' && new RegExp(String(expected)).test(normalized);
            case 'greater_than': return typeof normalized === 'number' && typeof expected === 'number' && normalized > expected;
          }
        } catch (error) {
          if (!signal?.aborted) {
            issue = error instanceof Error ? redact(error.message.split('\n')[0]) : 'Unavailable evidence';
          }
          return false;
        }
        return false;
      };
      const fail = () => new Error('PINBALL_FAILURE: ' + n.id + ' at ' + location(n.origin) + ' (' + location(n.source) + ')\n'
        + '  Expected ' + operator + ' ' + safe(expected) + '\n  Observed ' + safe(actual)
        + (issue ? '\n  Evidence: ' + issue : ''));
      try {
        if (pollTimeout > 0) {
          const controller = new AbortController();
          const deadline = Date.now() + pollTimeout;
          let inFlight: Promise<boolean> | undefined;
          let timer: ReturnType<typeof setTimeout> | undefined;
          let passed = false;
          try {
            while (true) {
              const remaining = deadline - Date.now();
              if (remaining <= 0) break;
              const locatorTimeout = Math.max(1, Math.min(1000, remaining));
              inFlight = check(locatorTimeout, controller.signal, remaining);
              const timedOut = Symbol('timeout');
              const outcome = await new Promise<boolean | typeof timedOut>(resolve => {
                timer = setTimeout(() => {
                  controller.abort();
                  resolve(timedOut);
                }, remaining);
                inFlight!.then(
                  val => resolve(val),
                  () => resolve(false),
                );
              }).finally(() => {
                if (timer !== undefined) {
                  clearTimeout(timer);
                  timer = undefined;
                }
              });
              if (outcome === timedOut) {
                await inFlight.catch(() => false);
                inFlight = undefined;
                if (issue === '') issue = 'Observation timed out';
                break;
              }
              inFlight = undefined;
              if (outcome) {
                passed = true;
                break;
              }
              const interval = POLL_INTERVALS[Math.min(attempts - 1, POLL_INTERVALS.length - 1)];
              const waitMs = Math.min(interval, deadline - Date.now());
              if (waitMs <= 0) break;
              await new Promise<void>(resolve => {
                timer = setTimeout(() => {
                  timer = undefined;
                  resolve();
                }, waitMs);
              });
            }
          } finally {
            controller.abort();
            if (timer !== undefined) clearTimeout(timer);
            if (inFlight !== undefined) await inFlight.catch(() => {});
          }
          if (!passed) throw fail();
        } else {
          if (!await check(undefined, undefined, undefined)) throw fail();
        }
      } finally {
        if (traceDir) a.attempts = attempts;
      }
    });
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

export function resolveCdpWsEndpoint(httpEndpoint: string, webSocketDebuggerUrl: unknown): string {
  if (typeof webSocketDebuggerUrl !== 'string' || !webSocketDebuggerUrl) {
    throw new Error('CDP endpoint did not provide webSocketDebuggerUrl');
  }
  const target = new URL(httpEndpoint);
  const ws = new URL(webSocketDebuggerUrl);
  if (ws.protocol !== 'ws:' && ws.protocol !== 'wss:') {
    throw new Error('CDP endpoint returned an unsupported WebSocket protocol');
  }
  // Rewrite scheme and host to the forwarded host endpoint (Chromium often advertises its guest port).
  ws.protocol = target.protocol === 'https:' ? 'wss:' : 'ws:';
  ws.host = target.host;
  return ws.href;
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
    helper_port: config.helper_port,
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

type CachedWorker = {
  key: string;
  process: ReturnType<typeof spawn>;
  lines: AsyncIterator<string>;
  exited: Promise<void>;
  spawnError?: Error;
};

let cachedWorker: CachedWorker | undefined;
let workerExitHooked = false;

function disposeCachedWorker(target?: CachedWorker) {
  const current = target ?? cachedWorker;
  if (!current) return;
  if (cachedWorker === current) cachedWorker = undefined;
  try {
    current.process.stdin?.end();
  } catch {
    // Already closed.
  }
  if (current.process.exitCode === null) {
    current.process.kill('SIGTERM');
  }
}

function acquireWorker(configKey: string, config: Data): { worker: CachedWorker; reused: boolean } {
  if (!workerExitHooked) {
    workerExitHooked = true;
    process.once('exit', () => disposeCachedWorker());
  }
  if (cachedWorker && cachedWorker.key === configKey && cachedWorker.process.exitCode === null && !cachedWorker.spawnError) {
    return { worker: cachedWorker, reused: true };
  }
  disposeCachedWorker();
  const proc = spawn('python3', [config.program], { stdio: ['pipe', 'pipe', 'inherit'] });
  proc.stdin.on('error', () => {});
  const handle: CachedWorker = {
    key: configKey,
    process: proc,
    lines: createInterface({ input: proc.stdout })[Symbol.asyncIterator](),
    exited: new Promise<void>(resolveExit => proc.once('close', () => resolveExit())),
  };
  proc.on('error', (error: Error) => { handle.spawnError = error; });
  proc.once('close', () => { if (cachedWorker === handle) cachedWorker = undefined; });
  proc.stdin.write(configKey + '\n');
  cachedWorker = handle;
  return { worker: handle, reused: false };
}

class FatalStartupError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'FatalStartupError';
  }
}

function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  if (ms <= 0 || signal.aborted) return Promise.resolve();
  return new Promise<void>(resolve => {
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function raceAbort<T>(
  promise: Promise<T>,
  signal: AbortSignal,
  onLateResolve?: (value: T) => void,
): Promise<T> {
  if (signal.aborted) {
    promise.then(value => onLateResolve?.(value), () => {});
    return Promise.reject(new Error('Startup aborted'));
  }
  let onAbort: (() => void) | undefined;
  const aborted = new Promise<never>((_, reject) => {
    onAbort = () => {
      promise.then(value => onLateResolve?.(value), () => {});
      reject(new Error('Startup aborted'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
  return Promise.race([promise, aborted]).finally(() => {
    if (onAbort) signal.removeEventListener('abort', onAbort);
  });
}

export function shouldCheckReady(key: string | null, useBrowser: boolean, restorePath?: string): boolean {
  return key === null || !useBrowser || !restorePath;
}

export async function physicalBranches(
  branches: BranchStep[],
  leaf: (ctx: Context) => Promise<void>,
  options: { browser?: boolean; name?: string; source?: Data; cassette?: string } = {},
) {
  const useBrowser = options.browser !== false;
  const rawConfig = process.env.PINBALL_QEMU_CONFIG!;
  const config = JSON.parse(rawConfig);
  const project = test.info().project;
  const baseArgs = traceDir ? { test: options.name ?? test.info().title, project: project.name, workerIndex: test.info().workerIndex } : {};
  const testStartUs = traceDir ? traceNowUs() : 0;
  const testStartMs = traceDir ? performance.now() : 0;
  const spawnStartUs = traceDir ? traceNowUs() : 0;
  const spawnStartMs = traceDir ? performance.now() : 0;
  const acquired = acquireWorker(rawConfig, config);
  const workerHandle = acquired.worker;
  if (traceDir) traceRecord('node', 'worker.spawn', spawnStartUs, (performance.now() - spawnStartMs) * 1000, { ...baseArgs, reused: acquired.reused });
  let workerBroken = false;
  let hostBrowser: Browser | undefined;
  let cdpSession: CDPSession | undefined;
  let closingBrowser: Promise<void> | undefined;
  const closeBrowser = async (detachSession = false, ignoreCloseError = false, timeoutMs = 2000) => {
    if (closingBrowser) {
      await closingBrowser.catch(err => {
        if (!ignoreCloseError) throw err;
      });
      if (!hostBrowser && !cdpSession) return;
    }
    if (!hostBrowser && !cdpSession) return;
    const run = traced('node', 'browser.close', { ...baseArgs, detachSession }, async () => {
      const session = cdpSession;
      const browser = hostBrowser;
      cdpSession = undefined;
      hostBrowser = undefined;
      if (detachSession) {
        await session?.detach().catch(() => {});
      }
      if (ignoreCloseError) {
        const closePromise = browser?.close().catch(() => {});
        if (closePromise) {
          let timer: ReturnType<typeof setTimeout> | undefined;
          try {
            await Promise.race([
              closePromise,
              new Promise<void>(resolve => {
                timer = setTimeout(resolve, timeoutMs);
                timer.unref?.();
              }),
            ]);
          } finally {
            if (timer) clearTimeout(timer);
          }
        }
      } else {
        await browser?.close();
      }
    });
    closingBrowser = run;
    try {
      await run;
    } finally {
      if (closingBrowser === run) closingBrowser = undefined;
    }
  };
  const request = async (command: string, data: Data = {}) => {
    try {
      workerHandle.process.stdin!.write(JSON.stringify({ command, ...data }) + '\n');
      const line = await workerHandle.lines.next();
      if (line.done) {
        workerBroken = true;
        throw workerHandle.spawnError ?? new Error('QEMU worker exited before replying');
      }
      const response = JSON.parse(line.value);
      if (response.error) throw new Error(response.error);
      return response.result;
    } catch (error) {
      if (workerHandle.process.exitCode !== null || workerHandle.spawnError) {
        workerBroken = true;
      }
      throw error;
    }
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
    return traced('node', 'snapshot.restore', { ...baseArgs, fromSnapshot: key !== null, writableRam }, async (restoreArgs) => {
      await closeBrowser();
      let endpoint;
      try {
        endpoint = await traced('node', 'vm.boot_rpc', { ...baseArgs, fromSnapshot: key !== null, writableRam }, () =>
          request('boot', { key, writable_ram: writableRam }));
      } catch (error) {
        throw await startupError(key ? 'QEMU snapshot restore failed' : 'QEMU boot failed', error);
      }
      const deadline = Date.now() + config.timeout_seconds * 1000;
      const attemptAbort = new AbortController();
      const stageErrors = new Map<string, unknown>();
      const scheduledStages = new Set<string>();
      const completedStages = new Set<string>();
      let deadlineExpired = false;
      let fatalFailure: { stage: string; cause: unknown } | undefined;
      let retries = 0;
      const deadlineTimer = setTimeout(() => {
        deadlineExpired = true;
        attemptAbort.abort();
      }, Math.max(1, deadline - Date.now()));
      deadlineTimer.unref?.();

      const recordFatal = (stage: string, cause: unknown) => {
        if (!fatalFailure) fatalFailure = { stage, cause };
        stageErrors.set(stage, cause);
        attemptAbort.abort();
      };

      const fetchWithBudget = (url: string, budgetMs: number, signal: AbortSignal, init: RequestInit = {}) => {
        const timeoutSignal = AbortSignal.timeout(Math.max(1, budgetMs));
        return fetch(url, { ...init, signal: AbortSignal.any([signal, timeoutSignal]) });
      };

      const pollComponent = async <T>(
        stage: string,
        fn: (remainingMs: number, signal: AbortSignal) => Promise<T>,
        localAbort?: AbortController,
      ): Promise<T> => {
        scheduledStages.add(stage);
        const signal = localAbort ? AbortSignal.any([attemptAbort.signal, localAbort.signal]) : attemptAbort.signal;
        while (true) {
          if (signal.aborted) {
            throw stageErrors.get(stage) ?? new Error('Startup aborted');
          }
          const remaining = deadline - Date.now();
          if (remaining <= 0) {
            deadlineExpired = true;
            attemptAbort.abort();
            throw stageErrors.get(stage) ?? new Error(stage + ' timed out');
          }
          try {
            const result = await fn(remaining, signal);
            completedStages.add(stage);
            stageErrors.delete(stage);
            return result;
          } catch (cause) {
            if (cause instanceof FatalStartupError) {
              recordFatal(stage, cause);
              throw cause;
            }
            if (signal.aborted) {
              throw cause;
            }
            completedStages.delete(stage);
            stageErrors.set(stage, cause);
            const after = deadline - Date.now();
            if (after <= 0) {
              deadlineExpired = true;
              attemptAbort.abort();
              throw cause;
            }
            retries += 1;
            const sleepMs = Math.min(10, after);
            await traced('node', 'reconnect.retry_sleep', { ...baseArgs, retry: retries, stage }, () =>
              abortableSleep(sleepMs, signal));
            if (signal.aborted) {
              throw cause;
            }
          }
        }
      };

      let page: Page | undefined;
      const tasks: Promise<void>[] = [];
      let results: PromiseSettledResult<void>[];
      try {

      if (useBrowser) {
        const browserStage = 'Chromium/CDP unavailable';
        tasks.push(
          pollComponent(browserStage, async (rem, signal) => {
            completedStages.delete(browserStage);
            await closeBrowser(false, true);
            const info = await traced('node', 'cdp.version_check', { ...baseArgs }, async () => {
              const response = await fetchWithBudget(endpoint.cdp + '/json/version', Math.min(key ? 2000 : 1000, rem), signal);
              if (!response.ok) {
                await response.body?.cancel().catch(() => {});
                throw new Error('CDP endpoint returned HTTP ' + response.status);
              }
              return response.json();
            });
            if (!info.Browser?.includes(config.browser_version)) {
              throw new FatalStartupError('Chromium build does not match the configured browser version');
            }
            let wsEndpoint: string;
            try {
              wsEndpoint = resolveCdpWsEndpoint(endpoint.cdp, info.webSocketDebuggerUrl);
            } catch (err) {
              throw new FatalStartupError(errorDetail(err));
            }
            if (signal.aborted) throw new Error('Startup aborted');
            const p = await traced('node', 'cdp.connect', { ...baseArgs, wsReused: true }, async () => {
              const connectRem = Math.max(1, Math.min(5000, deadline - Date.now()));
              const browser = await raceAbort(
                chromium.connectOverCDP(wsEndpoint, { noDefaults: true, timeout: connectRem }),
                signal,
                lateBrowser => { void lateBrowser.close().catch(() => {}); },
              );
              hostBrowser = browser;
              const contexts = browser.contexts();
              const pages = contexts[0]?.pages() ?? [];
              if (contexts.length !== 1 || pages.length !== 1) {
                throw new FatalStartupError('The QEMU provider requires one Chromium context with one page');
              }
              return pages[0];
            });
            if (signal.aborted) {
              await closeBrowser(false, true);
              throw new Error('Startup aborted');
            }
            stageErrors.delete(browserStage);
            const subAbort = new AbortController();
            const onAttemptAbort = () => {
              subAbort.abort();
              void closeBrowser(false, true);
            };
            signal.addEventListener('abort', onAttemptAbort, { once: true });
            const onSubAbort = () => {
              void closeBrowser(false, true);
            };
            subAbort.signal.addEventListener('abort', onSubAbort, { once: true });
            try {
              const use = project.use as Data;
              const emulateTask = (async () => {
                try {
                  await traced('node', 'cdp.emulate_device', { ...baseArgs }, async () => {
                    const mediaPromise = p.emulateMedia({ colorScheme: use.colorScheme ?? 'light' });
                    mediaPromise.catch(() => {});
                    if (use.viewport || use.userAgent || use.hasTouch || use.isMobile) {
                      if (subAbort.signal.aborted) throw new Error('Startup aborted');
                      const session = await raceAbort(p.context().newCDPSession(p), subAbort.signal);
                      cdpSession = session;
                      const calls: Promise<unknown>[] = [mediaPromise];
                      if (use.viewport) {
                        calls.push(session.send('Emulation.setDeviceMetricsOverride', {
                          width: use.viewport.width,
                          height: use.viewport.height,
                          deviceScaleFactor: use.deviceScaleFactor ?? 1,
                          mobile: Boolean(use.isMobile),
                          screenWidth: use.screen?.width ?? use.viewport.width,
                          screenHeight: use.screen?.height ?? use.viewport.height,
                        }));
                      }
                      if (use.hasTouch) {
                        calls.push(session.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }));
                      }
                      if (use.userAgent) {
                        calls.push(session.send('Emulation.setUserAgentOverride', { userAgent: use.userAgent }));
                      }
                      for (const call of calls) call.catch(() => {});
                      await raceAbort(Promise.all(calls), subAbort.signal);
                    } else {
                      await raceAbort(mediaPromise, subAbort.signal);
                    }
                  });
                  if (!subAbort.signal.aborted && !signal.aborted) {
                    completedStages.add(browserStage);
                    stageErrors.delete(browserStage);
                  }
                } catch (err) {
                  if (!subAbort.signal.aborted && !signal.aborted) {
                    stageErrors.set(browserStage, err);
                  }
                  subAbort.abort();
                  throw err;
                }
              })();
              const postConnectTasks: Promise<void>[] = [emulateTask];
              if (key && config.restore_path) {
                const restoreStage = 'Guest restore validation failed';
                postConnectTasks.push(
                  pollComponent(restoreStage, async (restoreRem, restoreSignal) => {
                    await traced('node', 'guest.restore_check', { ...baseArgs, path: config.restore_path }, async () => {
                      const validation = await raceAbort(
                        p.request.get(endpoint.http + config.restore_path, {
                          timeout: Math.max(1, Math.min(5000, restoreRem)),
                          maxRedirects: 0,
                        }),
                        restoreSignal,
                        lateResponse => { void lateResponse.dispose().catch(() => {}); },
                      );
                      try {
                        if (!validation.ok()) throw new Error('Guest rejected restored application state');
                      } finally {
                        await validation.dispose().catch(() => {});
                      }
                    });
                  }, subAbort).catch(err => {
                    subAbort.abort();
                    throw err;
                  }),
                );
              }
              const subResults = await Promise.allSettled(postConnectTasks);
              const subRejected = subResults.find((r): r is PromiseRejectedResult => r.status === 'rejected');
              if (subRejected) {
                await closeBrowser(false, true);
                throw subRejected.reason;
              }
              page = p;
            } finally {
              signal.removeEventListener('abort', onAttemptAbort);
              subAbort.signal.removeEventListener('abort', onSubAbort);
            }
          }),
        );
      }

      if (shouldCheckReady(key, useBrowser, config.restore_path) && config.ready_path) {
        tasks.push(
          pollComponent('Guest application readiness failed', async (rem, signal) => {
            await traced('node', 'guest.ready_check', { ...baseArgs, path: config.ready_path }, async () => {
              const ready = await fetchWithBudget(endpoint.http + config.ready_path, Math.min(key ? 5000 : 1000, rem), signal);
              try {
                if (!ready.ok) throw new Error('Readiness endpoint returned HTTP ' + ready.status);
              } finally {
                await ready.body?.cancel().catch(() => {});
              }
            });
          }),
        );
      }

      for (const [service, stage, traceName] of [
        [endpoint.adapter, 'Guest adapter readiness failed', 'guest.adapter_check'],
        [endpoint.helper, 'Guest helper readiness failed', 'guest.helper_check'],
      ]) {
        if (!service) continue;
        tasks.push(
          pollComponent(stage, async (rem, signal) => {
            await traced('node', traceName, { ...baseArgs }, async () => {
              const ready = await fetchWithBudget(service + '/health', Math.min(key ? 5000 : 1000, rem), signal);
              try {
                if (!ready.ok) throw new Error(stage);
              } finally {
                await ready.body?.cancel().catch(() => {});
              }
            });
          }),
        );
      }

      if (!useBrowser && key && config.restore_path) {
        tasks.push(
          pollComponent('Guest restore validation failed', async (rem, signal) => {
            await traced('node', 'guest.restore_check', { ...baseArgs, path: config.restore_path }, async () => {
              const validation = await fetchWithBudget(endpoint.http + config.restore_path, Math.min(key ? 5000 : 1000, rem), signal, { redirect: 'manual' });
              try {
                if (!validation.ok) throw new Error('Guest rejected restored application state');
              } finally {
                await validation.body?.cancel().catch(() => {});
              }
            });
          }),
        );
      }

      const wrappedTasks = tasks.map(task => task.catch(err => {
        attemptAbort.abort();
        throw err;
      }));
      results = await Promise.allSettled(wrappedTasks);
      } finally {
        clearTimeout(deadlineTimer);
      }
      const anyFailed = results.some(r => r.status === 'rejected');
      if (anyFailed) {
        await closeBrowser(false, true);
        if (!fatalFailure) {
          const exit = await request('guest-exit').catch(() => null);
          if (typeof exit === 'number') {
            throw await startupError('QEMU exited before guest readiness', new Error('Exit status ' + exit));
          }
        }
        const priority = [
          'Chromium/CDP unavailable',
          'Guest application readiness failed',
          'Guest adapter readiness failed',
          'Guest helper readiness failed',
          'Guest restore validation failed',
        ];
        if (fatalFailure) {
          throw await startupError(fatalFailure.stage, fatalFailure.cause);
        }
        const hasRealError = priority.some(candidate => !completedStages.has(candidate) && stageErrors.has(candidate));
        if (deadlineExpired && !hasRealError) {
          for (const candidate of priority) {
            if (scheduledStages.has(candidate) && !completedStages.has(candidate)) {
              stageErrors.set(candidate, new Error(candidate + ' timed out'));
            }
          }
        }
        for (const candidate of priority) {
          if (!completedStages.has(candidate) && stageErrors.has(candidate)) {
            throw await startupError(candidate, stageErrors.get(candidate));
          }
        }
        const fallbackStage = priority.find(c => scheduledStages.has(c) && !completedStages.has(c)) ?? priority[useBrowser ? 0 : 1];
        const firstRejected = results.find((r): r is PromiseRejectedResult => r.status === 'rejected')!;
        throw await startupError(fallbackStage, firstRejected.reason);
      }
      if (traceDir) {
        restoreArgs.retries = retries;
        restoreArgs.concurrent = true;
      }
      return {
        page,
        baseURL: 'http://127.0.0.1:' + config.app_port,
        root: config.root,
        httpURL: endpoint.http,
        guestAdapter: endpoint.adapter,
        runHelper: endpoint.helper ? (name, timeout) => request('helper.run', { name, timeout }) : undefined,
        mockControl: endpoint.mockControl,
      };
    });
  };

  const entries = snapshotEntries(branches, config, project);
  const setMockScope = async (active: Context, payload: Data) => {
    if (active.mockControl && config.mocks) {
      await traced('node', 'mock.scope', { ...baseArgs, kind: payload.kind }, () =>
        mockControl(active, '/scope', { ...payload, mode: config.mocks.mode }));
    }
  };
  const flushMockScope = async (active: Context, failure: unknown): Promise<Data | undefined> => {
    if (active.mockControl && config.mocks) {
      return traced('node', 'mock.flush', { ...baseArgs }, async () => {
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
      });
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
        await test.step(redact('Restore cached branch ' + entries[index].name), async () => {
          await test.info().attach('restore timing', {
            body: JSON.stringify({ duration_ms: performance.now() - started }),
            contentType: 'application/json',
          });
        });
        return restored;
      } catch (cause) {
        invalidated.add(entries[index].key);
        await test.step(redact('Invalidated cached branch ' + entries[index].name), async () => {
          await test.info().attach('restore failure', {
            body: JSON.stringify({ error: sanitizeTraceString(errorDetail(cause)) }),
            contentType: 'application/json',
          });
        });
        return undefined;
      }
    };
    let ctx: Context | undefined;
    const invalidated = new Set<string>();
    while (true) {
      const lookup = await traced('node', 'snapshot.lookup', { ...baseArgs }, () =>
        request('lookup', { entries }));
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
        const lockState = await traced('node', 'snapshot.lock_build', { ...baseArgs, branch: branches[i].name }, async (a) => {
          const res = await request('lock_build', {
            entry: { ...entries[i], invalidated: invalidated.has(entries[i].key) },
          });
          if (traceDir) a.status = res.status;
          return res;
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
          await test.step(redact('Create snapshot ' + branches[i].name), async () => {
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
            await closeBrowser(true);
            await traced('node', 'snapshot.save', { ...baseArgs, branch: branches[i].name }, () =>
              request('save', { key: entries[i].key }));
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
      await traced('node', 'worker.dispose', { ...baseArgs }, async () => {
        if (workerBroken || workerHandle.process.exitCode !== null) {
          disposeCachedWorker(workerHandle);
          await workerHandle.exited;
        } else {
          try {
            await request('stop');
          } catch {
            disposeCachedWorker(workerHandle);
            await workerHandle.exited;
          }
        }
      });
      if (traceDir) traceRecord('node', 'test.total', testStartUs, (performance.now() - testStartMs) * 1000, baseArgs);
    }
  }
}

type ClassifiedLeaf = { index: number; mode: VerifyMode; run: Check };

function classifyVerifyEntries(entries: VerifyEntry[]): { leaves: ClassifiedLeaf[]; polled: number; unpolled: number } {
  const leaves: ClassifiedLeaf[] = [];
  let polled = 0;
  let unpolled = 0;
  const walk = (items: VerifyEntry[]) => {
    for (const entry of items) {
      if (typeof entry === 'function') {
        unpolled += 1;
        leaves.push({ index: leaves.length, mode: 'unpolled', run: entry });
      } else if (entry !== null && typeof entry === 'object' && 'state' in entry) {
        walk(entry.entries);
      } else {
        const mode: VerifyMode = entry.mode === 'polled' ? 'polled' : 'unpolled';
        if (mode === 'polled') polled += 1;
        else unpolled += 1;
        leaves.push({ index: leaves.length, mode, run: entry.run });
      }
    }
  };
  walk(entries);
  return { leaves, polled, unpolled };
}

function partitionVerifyWaves(leaves: ClassifiedLeaf[]): ClassifiedLeaf[][] {
  // [A, B, C(wait), D] wave rule:
  // Leading instant checks and consecutive waiting checks run together at t=0.
  // Any instant check written after a waiting check starts the next parallel wave.
  const waves: ClassifiedLeaf[][] = [];
  let current: ClassifiedLeaf[] = [];
  let sawPolled = false;
  for (const leaf of leaves) {
    if (leaf.mode === 'polled') {
      current.push(leaf);
      sawPolled = true;
    } else if (sawPolled) {
      waves.push(current);
      current = [leaf];
      sawPolled = false;
    } else {
      current.push(leaf);
    }
  }
  if (current.length) waves.push(current);
  return waves;
}

export async function verify(label: string, checks: VerifyEntry[]): Promise<void> {
  await test.step(redact(label), async () => {
    const { leaves, polled, unpolled } = classifyVerifyEntries(checks);
    const waves = partitionVerifyWaves(leaves);
    const tArgs = traceDir
      ? {
          ...currentTestArgs(),
          label: sanitizeTraceString(label).slice(0, 80),
          checks: leaves.length,
          waves: waves.length,
          polled,
          unpolled,
        }
      : {};
    await traced('step', 'step.verify', tArgs, async () => {
      const runCheck = async (fn: Check): Promise<string | undefined> => {
        try {
          await fn();
          return undefined;
        } catch (error) {
          return error instanceof Error ? redact(error.message) : 'Unavailable evidence';
        }
      };

      if (waves.length <= 1) {
        const runTree = async (nodes: VerifyEntry[]): Promise<string[]> => {
          const settled = await Promise.allSettled(nodes.map(async (entry): Promise<string[]> => {
            if (typeof entry === 'function') {
              const msg = await runCheck(entry);
              return msg === undefined ? [] : [msg];
            }
            if (entry !== null && typeof entry === 'object' && 'state' in entry) {
              let childFailures: string[] = [];
              await test.step(redact(entry.state), async () => {
                childFailures = await runTree(entry.entries);
                if (childFailures.length) throw new Error(childFailures.join('\n'));
              }).catch(error => {
                if (childFailures.length === 0) {
                  childFailures = [error instanceof Error ? redact(error.message) : 'Unavailable evidence'];
                }
              });
              return childFailures;
            }
            const msg = await runCheck(entry.run);
            return msg === undefined ? [] : [msg];
          }));
          const out: string[] = [];
          for (const result of settled) {
            if (result.status === 'fulfilled') out.push(...result.value);
            else out.push(result.reason instanceof Error ? redact(result.reason.message) : 'Unavailable evidence');
          }
          return out;
        };
        const ordered = await runTree(checks);
        if (ordered.length) throw new Error(ordered.join('\n'));
        return;
      }

      const failures: (string | undefined)[] = new Array(leaves.length);
      const runLeaf = async (leaf: ClassifiedLeaf) => {
        failures[leaf.index] = await runCheck(leaf.run);
      };
      for (const wave of waves) {
        await Promise.allSettled(wave.map(runLeaf));
      }
      const ordered = failures.filter((msg): msg is string => msg !== undefined);
      if (ordered.length) throw new Error(ordered.join('\n'));
    });
  });
}

export async function sequence(label: string, actions: Check[]): Promise<void> {
  await test.step(redact(label), async () => {
    const tArgs = traceDir ? { ...currentTestArgs(), label: sanitizeTraceString(label).slice(0, 80) } : {};
    await traced('step', 'step.sequence', tArgs, async () => {
      for (const action of actions) await action();
    });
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
