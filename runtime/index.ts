import { test as base, expect, type Page } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { mkdtemp, readFile, realpath, rm, stat } from 'node:fs/promises';
import { relative, resolve, isAbsolute, join } from 'node:path';
import { tmpdir } from 'node:os';
import { pathToFileURL } from 'node:url';
import { DatabaseSync, constants } from 'node:sqlite';
import { isDeepStrictEqual } from 'node:util';
import type { Reporter as PlaywrightReporter, TestResult } from '@playwright/test/reporter';

type Data = Record<string, any>;
type Context = { workDir: string; baseURL?: string; page?: Page };
type Check = () => Promise<void>;

export const test = base.extend<{ pinball: Context }>({
  pinball: async ({}, use) => {
    const workDir = await realpath(await mkdtemp(join(tmpdir(), 'pinball-')));
    let fixture: { baseURL?: string; close?: () => Promise<void> } | undefined;
    try {
      const file = process.env.PINBALL_FIXTURE;
      if (file) {
        const module = await import(pathToFileURL(resolve(process.env.PINBALL_ROOT!, file)).href);
        fixture = await module.start({ workDir });
      }
      await use({ workDir, baseURL: fixture?.baseURL ?? process.env.PINBALL_BASE_URL });
    } finally {
      try { await fixture?.close?.(); } finally { await rm(workDir, { recursive: true, force: true }); }
    }
  },
});

function redact(value: string): string {
  const keys = (process.env.PINBALL_REDACT_ENV ?? '').split(',');
  const secrets = keys.map(key => process.env[key]).filter((v): v is string => !!v).sort((a,b) => b.length-a.length);
  for (const secret of secrets) value = value.replaceAll(secret, '[REDACTED]');
  return value;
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
  const response = ctx.page
    ? await ctx.page.request.fetch(url(ctx,p.path), options)
    : await fetch(url(ctx,p.path), {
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

async function sqlite(ctx: Context, p: Data, readOnly: boolean): Promise<unknown> {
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
    } catch {
      throw new Error('PINBALL_FAILURE: ' + p.op + ' failed at ' + location(meta.origin) + ' (' + location(meta.source) + ')');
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
  onError(error: { message?: string }) {
    this.infrastructureFailure = true;
    this.emit({ type:'error', message:redact(error.message ?? 'Playwright infrastructure error') });
  }
  onTestEnd(testCase: { title: string; parent: { project(): { name: string } | undefined } }, result: TestResult) {
    const steps = result.steps.filter(step => step.category === 'test.step').map(function summarize(step): Data {
      return { title:redact(step.title), passed:!step.error, children:step.steps.filter(s => s.category === 'test.step').map(summarize) };
    });
    const environment = testCase.parent.project()?.name;
    const errors = result.errors.map(e => redact(e.message ?? 'Execution failed'));
    if (result.status === 'failed' || result.status === 'timedOut' || result.status === 'interrupted') {
      if (result.status === 'failed' && errors.some(message => message.includes('PINBALL_FAILURE:'))) this.behavioralFailure = true;
      else this.infrastructureFailure = true;
    }
    this.emit({ type:'test', title:redact(testCase.title), environment, status:result.status, duration_ms:result.duration,
      steps, errors, attachments:process.env.PINBALL_UNSAFE_ARTIFACTS === "1" ? result.attachments.flatMap(a => a.path ? [redact(a.path)] : []) : [] });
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
      console.log((event.status === 'passed' ? '✓ ' : '✗ ') + event.title + ' [' + event.environment + ']');
      function print(steps: Data[], indent: string) {
        for (const step of steps) { console.log(indent + (step.passed ? '✓ ' : '✗ ') + step.title); print(step.children,indent+'  '); }
      }
      print(event.steps,'  ');
      for (const detail of [...event.errors,...event.attachments]) console.log(detail);
    } else console.log(event.message ?? event.status);
  }
}
