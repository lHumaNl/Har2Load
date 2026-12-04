import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import { chmod, link, lstat, mkdtemp, readFile, readdir, rm, symlink, truncate, writeFile } from 'node:fs/promises';
import { createConnection } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { runInNewContext } from 'node:vm';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import hook from '../skills/har2load-record/scripts/context-hook.cjs';
import { callContext } from '../skills/har2load-record/scripts/context-rpc.mjs';
import { readState, readEndpoint } from '../skills/har2load-record/scripts/registry.mjs';

const start = { op: 'start', scenario: 'Scenario', label: 'First' };
const init = page => hook.default({ page });
const arm = (f, id) => f.rpc({ op: 'prepare-close', id });
const roots = async root => (await readdir(root)).filter(name => name.startsWith('ctx_'));
const posix = (name, fn) => test(name, { skip: typeof process.getuid !== 'function' }, fn);

async function home(t) {
  const root = await mkdtemp(join(tmpdir(), 'record-context-test-'));
  const old = process.env.HAR2LOAD_RECORD_HOME;
  process.env.HAR2LOAD_RECORD_HOME = root;
  t.after(async () => {
    if (old === undefined) delete process.env.HAR2LOAD_RECORD_HOME;
    else process.env.HAR2LOAD_RECORD_HOME = old;
    await rm(root, { force: true, recursive: true });
  });
  return root;
}

function element(localName) {
  return { localName, childNodes: [], attributes: [], get firstChild() { return this.childNodes[0]; },
    get lastChild() { return this.childNodes.at(-1); }, get textContent() { return this.firstChild?.nodeValue ?? ''; },
    set textContent(value) { this.childNodes = [{ nodeType: 3, nodeValue: value }]; } };
}
function documentFixture() {
  const window = {}; window.top = window;
  const head = element('head'), body = element('body'), documentElement = element('html');
  documentElement.childNodes.push(head, body);
  const document = { URL: 'about:blank', head, body, documentElement,
    get title() { return head.firstChild?.textContent ?? ''; },
    set title(value) { head.childNodes = [element('title')]; head.firstChild.textContent = value; } };
  return { window, document, location: { href: document.URL }, history: { length: 1 } };
}

function pageFixture(ctx) {
  const env = documentFixture();
  return Object.assign(new EventEmitter(), { env, context: () => ctx, isClosed: () => false,
    frames: () => [{}], url: () => env.location.href, requests: async () => [],
    evaluate: (fn, arg) => runInNewContext(`(${fn})(arg)`, { ...env, arg }),
  });
}

function browser(t) {
  const ctx = new EventEmitter();
  const page = pageFixture(ctx);
  let har;
  const flush = async () => { if (har) await writeFile(har, '{"log":{"entries":[]}}'); };
  ctx.pages = () => [page];
  ctx.browser = () => ({ isConnected: () => true });
  ctx.tracing = {
    startHar: t.mock.fn(async (path, opts) => {
      assert.deepEqual(opts, { mode: 'full', content: 'embed' }); har = path;
    }),
    stopHar: t.mock.fn(flush),
  };
  ctx.close = t.mock.fn(async () => { await flush(); ctx.emit('close'); });
  return { ctx, page };
}

test('native CLI and two mocked hooks share one registry through finish', async t => {
  const initialized = [];
  t.after(async () => { for (const ctx of initialized) await ctx.close(); });
  const registry = await home(t);
  const legacyCwd = await mkdtemp(join(registry,'legacy-cwd-'));
  // The hook registry is private, but the shell's cwd need not be eligible
  // for the new native store. Don't change an ACL on the Windows host.
  const preload = [];
  if (process.platform === 'win32') {
    const helper = new URL('../skills/har2load-record/scripts/windows-private.cjs',import.meta.url);
    const guard = `import w from ${JSON.stringify(helper.href)}; const original=w.assertPrivateWindowsPath;
      w.assertPrivateWindowsPath=(path,...rest)=>{if(path===process.cwd())throw Error('UNSAFE_WINDOWS_PATH');
        return original(path,...rest)};`;
    preload.push('--import',`data:text/javascript,${encodeURIComponent(guard)}`);
  } else await chmod(legacyCwd,0o777);
  let clock = Date.UTC(2026, 0, 1);
  t.mock.method(Date, 'now', () => ++clock);
  const first = browser(t), second = browser(t);
  const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
  const cli = async (...args) => {
    const { stdout } = await promisify(execFile)(process.execPath, [...preload,bin,...args],{cwd:legacyCwd});
    return JSON.parse(stdout);
  };
  let raw, row;
  first.ctx.tracing.startHar = async file => { raw = file; };
  first.ctx.close = async () => {
    if (raw) await writeFile(raw, JSON.stringify({ log: { entries: [row] } }));
    first.ctx.emit('close');
  };
  for (const f of [first, second]) {
    await init(f.page);
    initialized.push(f.ctx);
  }
  const a = first.page.env.document.title, b = second.page.env.document.title;
  assert.notEqual(a, b);
  assert.deepEqual((await cli('contexts')).contexts.map(x => x.context), [a, b].sort());
  const { id } = await cli('start', '--context', a, 'Synthetic scenario', '--step', 'Open');
  assert.deepEqual((await cli('contexts')).contexts.map(x => x.context), [b]);
  assert.equal((await cli('step', '--id', id, 'Read')).step_number, 2);
  const request = {};
  first.ctx.emit('request', request);
  row = { startedDateTime: new Date(Date.now()).toISOString(), request: { method: 'GET' },
    response: { status: 200, content: { size: 2, text: 'ok' } } };
  first.ctx.emit('requestfinished', request);
  assert.equal((await cli('list')).recordings[0].id, id);
  assert.equal((await cli('prepare-close', '--id', id)).close_prepared, true);
  await first.ctx.close();
  const result = await cli('finish', '--id', id);
  assert.equal(result.status, 'recorded');
  assert.equal(JSON.parse(await readFile(result.paths.annotated)).log.entries[0].comment, 'Read');
  assert.equal(JSON.parse(await readFile(raw)).log.entries[0].comment, undefined);
  assert.deepEqual(await cli('finish', '--id', id), result);
  assert.equal(second.ctx.tracing.startHar.mock.callCount(), 0);
  const other = await cli('start', '--context', b, 'Independent', '--step', 'Cancel');
  assert.notEqual(other.id, id);
  assert.equal((await cli('abort', '--id', other.id)).status, 'aborted');
  assert.equal((await cli('status', '--id', id)).status, 'recorded');
});

async function bind(t, customize = () => {}, initialize = init) {
  const root = await home(t);
  const { ctx, page } = browser(t);
  customize(ctx, page);
  await Promise.all([initialize(page), initialize(page)]);
  const [context] = await roots(root);
  const dir = join(root, context);
  const socket = readEndpoint(dir);
  const rpc = req => callContext(socket, { context, ...req });
  t.after(() => ctx.close().catch(() => {}));
  return { ctx, page, root, context, dir, socket, rpc, saved: () => readState(dir) };
}

posix('one binding publishes only its opaque marker; ready does not start a HAR', async t => {
  const f = await bind(t);
  const { title, body } = f.page.env.document;
  assert.match(title, /^ctx_[a-f0-9]{32}$/);
  assert.equal(title, f.context);
  assert.equal(body.textContent, f.context);
  const second = pageFixture(f.ctx);
  await init(second);
  assert.equal(second.env.document.title, '');
  assert.deepEqual(await roots(f.root), [f.context]);
  assert.equal((await f.rpc({ op: 'status' })).state.status, 'ready');
  assert.equal(f.ctx.tracing.startHar.mock.callCount(), 0);
  assert.deepEqual((await readdir(f.dir)).sort(), ['endpoint.json', 'state.json']);
});

posix('claims serialize; request metadata never enters live status; close waits for durable state', async t => {
  let now = 100;
  t.mock.method(Date, 'now', () => now++);
  const f = await bind(t);
  const replies = await Promise.all([f.rpc(start), f.rpc(start)]);
  assert.deepEqual(replies.filter(x => !x.ok), [{ ok: false, error: 'ALREADY_CLAIMED' }]);
  const { id } = replies.find(x => x.ok).state;
  const pending = { url: 'secret' }, failed = {}, finished = {};
  for (const r of [pending, failed, finished]) f.ctx.emit('request', r);
  f.ctx.emit('requestfailed', failed); f.ctx.emit('requestfinished', finished);
  const before = await lstat(join(f.dir, 'state.json'));
  const live = (await f.rpc({ op: 'status', id })).state;
  assert.equal(live.pending_count, 1); assert.equal(live.request_count, 3);
  assert.equal((await lstat(join(f.dir, 'state.json'))).ino, before.ino);
  assert.equal(f.saved().request_count, 0);
  const step = await f.rpc({ op: 'step', id, label: 'Second' });
  assert.equal(step.state.pending_count, 1); assert.equal(step.state.failed_count, 1);
  assert.equal(step.state.request_count, 3); assert.doesNotMatch(JSON.stringify(step), /secret/);
  assert.deepEqual(step.state.steps.map(s => s.label), ['First', 'Second']);
  const armed = await arm(f, id);
  assert.equal(armed.state.close_prepared, true);
  assert.deepEqual(await arm(f, id), armed);
  assert.equal((await f.rpc({ op: 'step', id, label: 'Too late' })).error, 'CLOSE_PREPARED');
  await Promise.all([f.ctx.close(), f.ctx.close()]);
  assert.ok(f.saved().closed_at > step.state.steps[1].at);
  assert.equal(f.saved().status, 'closed');
  const bytes = await readFile(join(f.dir, 'raw.har'));
  assert.equal(f.saved().capture_bytes, bytes.length);
  assert.equal(f.saved().capture_sha256, createHash('sha256').update(bytes).digest('hex'));
  assert.equal((await lstat(join(f.dir, 'raw.har'))).mode & 0o777, 0o600);
  assert.ok(!(await readdir(f.dir)).includes('endpoint.json'));
  assert.equal((await f.rpc({ op: 'status' })).error, 'CONTEXT_UNAVAILABLE');
  assert.deepEqual(await contexts(), []);
});

posix('pending and failure evidence survives cancellation during native flush', async t => {
  let now = 100;
  t.mock.method(Date, 'now', () => now++);
  const request = {};
  const f = await bind(t, ctx => {
    const native = ctx.close;
    ctx.close = () => { ctx.emit('requestfailed', request); return native(); };
  });
  const { id } = (await f.rpc(start)).state;
  assert.ok((await arm(f, id)).ok);
  f.ctx.emit('request', request);
  await f.ctx.close();
  const s = f.saved();
  assert.equal(s.status, 'closed'); assert.equal(s.pending_count, 1); assert.equal(s.failed_count, 1);
});

for (const variant of ['overflow', 'duplicate', 'unmatched']) {
  posix(`request ${variant} cannot publish a successful recording`, async t => {
    const f = await bind(t);
    assert.ok((await f.rpc(start)).ok);
    if (variant === 'overflow') {
      for (let i = 0; i <= 65_536; i++) f.ctx.emit('request', {});
    } else if (variant === 'duplicate') {
      const r = {}; f.ctx.emit('request', r); f.ctx.emit('requestfinished', r); f.ctx.emit('request', r);
    } else f.ctx.emit('requestfailed', {});
    assert.equal(f.saved().status, 'unavailable');
    assert.equal(f.saved().cleanup, 'pending');
    assert.equal((await f.rpc({ op: 'status' })).state.cleanup, 'stopped');
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
    await f.ctx.close(); assert.equal(f.saved().status, 'unavailable');
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  });
}

posix('non-fresh document, request history, opener or navigation never receive marker', async t => {
  await home(t);
  for (const taint of [
    p => { p.env.history.length++; }, p => { p.env.location.href = 'https://business.invalid/'; },
    p => { p.requests = async () => [{}]; }, p => { p.env.window.opener = {}; },
    p => { p.env.document.body.childNodes.push({}); },
  ]) {
    const { ctx, page } = browser(t); taint(page);
    await assert.rejects(init(page), /^Error: CONTEXT_UNAVAILABLE$/);
    assert.equal(page.env.document.title, '');
    assert.equal(ctx.tracing.startHar.mock.callCount(), 0);
    await ctx.close();
  }
});

const contexts = async () => {
  const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
  const { stdout, stderr } = await promisify(execFile)(process.execPath, [bin, 'contexts']);
  assert.equal(stderr, '');
  return JSON.parse(stdout).contexts;
};
for (const event of ['framenavigated', 'frameattached', 'popup', 'request', 'page']) {
  posix(`pre-claim ${event} latches taint even if about:blank is restored`, async t => {
    const f = await bind(t);
    (['request', 'page'].includes(event) ? f.ctx : f.page).emit(event, {});
    assert.deepEqual(await contexts(), []);
    assert.equal((await f.rpc(start)).error, 'CONTEXT_NOT_FRESH');
    assert.equal(f.ctx.tracing.startHar.mock.callCount(), 0);
    assert.equal(f.saved().status, 'unavailable');
  });
}
posix('contexts checks the exact marker even when an edit leaves its visible text intact', async t => {
  const f = await bind(t), file = join(f.dir, 'state.json'), before = await lstat(file);
  assert.deepEqual(await contexts(), [{ context: f.context, status: 'ready' }]);
  f.page.env.document.body.childNodes.push(element('input'));
  assert.deepEqual(await contexts(), []);
  assert.equal((await lstat(file)).ino, before.ino); // Probe never rewrites live state.
  assert.equal((await f.rpc(start)).error, 'CONTEXT_NOT_FRESH');
  assert.equal(f.ctx.tracing.startHar.mock.callCount(), 0);
});

posix('ready state cannot override a disconnected browser or preexisting capture', async t => {
  const f = await bind(t), original = f.ctx.browser;
  f.ctx.browser = () => ({ isConnected: () => false });
  assert.deepEqual(await contexts(), []);
  f.ctx.browser = original;
  await writeFile(join(f.dir, 'raw.har'), 'preserve');
  assert.deepEqual(await contexts(), []);
  assert.equal((await f.rpc(start)).ok, false);
  assert.equal(await readFile(join(f.dir, 'raw.har'), 'utf8'), 'preserve');
});

posix('a probe racing a claim cannot reserve it or return a busy context as ready', async t => {
  const gate = new EventEmitter(), entered = new Promise(resolve => gate.once('entered', resolve));
  const release = new Promise(resolve => gate.once('release', resolve));
  const f = await bind(t, ctx => { ctx.tracing.startHar = () => { gate.emit('entered'); return release; }; });
  const claim = f.rpc(start); await entered;
  const probe = f.rpc({ op: 'claim-status' });
  try { assert.deepEqual(await contexts(), []); } finally { gate.emit('release'); }
  assert.equal((await claim).ok, true);
  assert.deepEqual(await probe, { ok: true, state: { context: f.context, status: 'unavailable' } });
  await f.ctx.close();
  assert.deepEqual(await contexts(), []);
});

posix('a popup during initial marker installation cannot publish readiness', async t => {
  await home(t);
  const { page, ctx } = browser(t);
  const evaluate = page.evaluate;
  page.evaluate = (...args) => { const result = evaluate(...args); page.emit('popup'); return result; };
  await assert.rejects(init(page), /CONTEXT_UNAVAILABLE/);
  assert.deepEqual(await contexts(), []);
  await ctx.close();
});

posix('traffic during native start prevents a successful claim and stops the recorder', async t => {
  const f = await bind(t, ctx => { ctx.tracing.startHar = async () => ctx.emit('request', {}); });
  assert.equal((await f.rpc(start)).error, 'CONTEXT_NOT_FRESH');
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  await f.ctx.close(); assert.equal(f.saved().status, 'unavailable');
});

posix('lost page evaluation after native HAR start stops it and preserves failure', async t => {
  const f = await bind(t, (ctx, page) => {
    const native = ctx.tracing.startHar;
    ctx.tracing.startHar = async (...args) => {
      await native(...args);
      page.evaluate = async () => { throw Error('private navigation'); };
    };
  });
  assert.deepEqual(await f.rpc(start), { ok: false, error: 'CONTEXT_UNAVAILABLE' });
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  assert.equal(f.saved().status, 'unavailable');
});

posix('graceful close racing an in-flight start cannot resurrect it', async t => {
  const events = new EventEmitter();
  const entered = new Promise(resolve => events.once('start', resolve));
  const release = new Promise(resolve => events.once('release', resolve));
  const f = await bind(t, ctx => { ctx.tracing.startHar = () => { events.emit('start'); return release; }; });
  const claim = f.rpc(start); await entered;
  const close = f.ctx.close(); events.emit('release');
  assert.equal((await claim).ok, false);
  await close; assert.equal(f.saved().status, 'unavailable');
});

posix('wall-clock rollback since an intermediate request blocks the next boundary', async t => {
  let now = 100;
  t.mock.method(Date, 'now', () => now);
  const f = await bind(t);
  const { id } = (await f.rpc(start)).state;
  now += 10;
  f.ctx.emit('request', {});
  now -= 5;
  assert.equal((await f.rpc({ op: 'step', id, label: 'Next' })).error, 'CLOCK_CONFLICT');
  assert.equal((await f.rpc({ op: 'status', id })).state.cleanup, 'stopped');
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  await f.ctx.close(); assert.equal(f.saved().status, 'unavailable');
});

posix('abort is irreversible and stops the native recorder without closing a tab', async t => {
  const f = await bind(t);
  const { id } = (await f.rpc(start)).state;
  assert.ok((await arm(f, id)).ok);
  assert.equal((await f.rpc({ op: 'abort', id })).state.status, 'aborted');
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  assert.equal((await f.rpc(start)).error, 'ALREADY_CLAIMED');
  await f.ctx.close(); assert.equal(f.saved().status, 'aborted');
});

for (const op of ['step', 'close']) {
  for (const elapsed of [0, -1]) {
    posix(`${op} at nonincreasing boundary (${elapsed}) never yields closed`, async t => {
      let now = 100;
      t.mock.method(Date, 'now', () => now);
      const f = await bind(t);
      const { id } = (await f.rpc(start)).state;
      if (op === 'close') assert.ok((await arm(f, id)).ok);
      now += elapsed;
      if (op === 'step') assert.equal((await f.rpc({ op, id, label: 'Next' })).error, 'CLOCK_CONFLICT');
      await f.ctx.close(); assert.equal(f.saved().status, 'unavailable');
    });
  }
}

posix('unverified native closure never publishes closed', async t => {
  for (const variant of ['missing', 'error', 'disconnect', 'lost event', 'lost browser']) {
    await t.test(variant, async t => {
      let now = 100;
      t.mock.method(Date, 'now', () => now++);
      const f = await bind(t, ctx => {
        const close = ctx.close;
        ctx.close = async () => {
          if (variant === 'lost browser') ctx.browser = () => ({ isConnected: () => false });
          if (variant === 'missing') return ctx.emit('close');
          if (variant === 'lost event') return ctx.tracing.stopHar();
          await close(); if (variant === 'error') throw Error('private');
        };
      });
      const { id } = (await f.rpc(start)).state;
      assert.ok((await arm(f, id)).ok);
      if (variant === 'disconnect') f.ctx.emit('close'); else await f.ctx.close().catch(() => {});
      assert.equal(f.saved().status, 'unavailable');
    });
  }
});

posix('unarmed native MCP disposal, including idle teardown, never grants close intent', async t => {
  for (const reason of [undefined, 'Idle timeout']) {
    await t.test(reason ?? 'normal teardown', async t => {
      let now = 100;
      t.mock.method(Date, 'now', () => now++);
      const f = await bind(t);
      assert.equal((await f.rpc(start)).state.close_prepared, false);
      await f.ctx.close({ reason });
      assert.ok((await lstat(join(f.dir, 'raw.har'))).size);
      const s = f.saved();
      assert.equal(s.status, 'unavailable'); assert.equal(s.close_prepared, false);
      assert.equal(s.capture_sha256, undefined); assert.equal(s.cleanup, 'stopped');
    });
  }
});

posix('native flush owns cleanup even if request tracking fails during close', async t => {
  const f = await bind(t, ctx => {
    const native = ctx.close;
    ctx.close = () => { ctx.emit('requestfailed', {}); return native(); };
  });
  const { id } = (await f.rpc(start)).state;
  assert.ok((await arm(f, id)).ok);
  await f.ctx.close();
  assert.equal(f.saved().cleanup, 'stopped'); assert.equal(f.saved().status, 'unavailable');
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 0);
});

posix('failed invalidation cleanup is visible and never retried, even on close', async t => {
  const f = await bind(t, ctx => {
    ctx.tracing.stopHar = t.mock.fn(async () => { throw Error('private'); });
  });
  const { id } = (await f.rpc(start)).state;
  f.ctx.emit('requestfailed', {}); f.ctx.emit('requestfailed', {});
  assert.equal(f.saved().cleanup, 'pending');
  const s = (await f.rpc({ op: 'status', id })).state;
  assert.equal(s.status, 'unavailable'); assert.equal(s.cleanup, 'failed');
  await f.ctx.close();
  assert.equal(f.saved().cleanup, 'failed'); assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
});

posix('invalidation and concurrent disconnect/close consume the same stop reservation', async t => {
  const gate = new EventEmitter();
  const entered = new Promise(resolve => gate.once('entered', resolve));
  const release = new Promise(resolve => gate.once('release', resolve));
  const f = await bind(t, ctx => {
    ctx.tracing.stopHar = t.mock.fn(() => { gate.emit('entered'); return release; });
  });
  const { id } = (await f.rpc(start)).state;
  assert.ok((await arm(f, id)).ok);
  f.ctx.emit('requestfailed', {});
  const closing = f.ctx.close();
  await entered; f.ctx.emit('close');
  assert.equal(f.saved().cleanup, 'pending');
  gate.emit('release'); await closing;
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  assert.equal(f.saved().cleanup, 'stopped'); assert.equal(f.saved().status, 'unavailable');
});

posix('failed native close with a still-open context stops owned HAR before returning', async t => {
  const f = await bind(t, ctx => {
    ctx.isClosed = () => false; ctx.close = async () => { throw Error('private'); };
  });
  const { id } = (await f.rpc(start)).state;
  assert.ok((await arm(f, id)).ok);
  await assert.rejects(f.ctx.close(), /CONTEXT_UNAVAILABLE/);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  assert.equal(f.saved().cleanup, 'stopped'); assert.equal(f.saved().status, 'unavailable');
});

function interceptRawRead(t, duringRead) {
  const require = createRequire(import.meta.url);
  const file = require.resolve('../skills/har2load-record/scripts/context-hook.cjs');
  const cached = require.cache[file], nativeRead = fs.readSync;
  t.mock.method(fs, 'readSync', (...args) => {
    const n = nativeRead(...args); duringRead(args); return n;
  });
  delete require.cache[file];
  try { return require(file).default; } finally { require.cache[file] = cached; }
}

posix('path replacement during the post-export read cannot acquire a closed pin', async t => {
  let now = 100, raw;
  t.mock.method(Date, 'now', () => now++);
  const initialize = interceptRawRead(t, args => {
    if (!raw || args[1].length !== 64 * 1024) return;
    fs.renameSync(raw, `${raw}.old`);
    fs.writeFileSync(raw, 'substitution');
  });
  const f = await bind(t, undefined, page => initialize({ page }));
  const { id } = (await f.rpc(start)).state;
  assert.ok((await arm(f, id)).ok);
  raw = join(f.dir, 'raw.har');
  await f.ctx.close();
  assert.equal(f.saved().status, 'unavailable'); assert.equal(f.saved().capture_sha256, undefined);
});

posix('oversize, symlink and multilink raw exports cannot be pinned', async t => {
  for (const variant of ['oversize', 'symlink', 'multilink']) {
    await t.test(variant, async t => {
      let now = 100, raw;
      t.mock.method(Date, 'now', () => now++);
      const f = await bind(t, ctx => {
        const native = ctx.close;
        ctx.close = async () => {
          await native();
          if (variant === 'oversize') return truncate(raw, 64 * 1024 * 1024 + 1);
          await link(raw, `${raw}.other`);
          if (variant === 'symlink') { await rm(raw); await symlink(`${raw}.other`, raw); }
        };
      });
      raw = join(f.dir, 'raw.har');
      const { id } = (await f.rpc(start)).state;
      assert.ok((await arm(f, id)).ok);
      await f.ctx.close();
      assert.equal(f.saved().status, 'unavailable'); assert.equal(f.saved().capture_sha256, undefined);
    });
  }
});

function send(socket, packet) {
  return new Promise(resolve => {
    const client = createConnection(socket);
    const chunks = [];
    client.on('data', chunk => chunks.push(chunk)); client.on('error', () => {});
    client.once('close', () => resolve(Buffer.concat(chunks).toString()));
    client.end(packet);
  });
}

posix('private IPC enforces bounded packets, operation schema, identity and permissions', async t => {
  const f = await bind(t);
  assert.equal((await lstat(dirname(f.socket))).mode & 0o777, 0o700);
  assert.equal((await lstat(f.socket)).mode & 0o777, 0o600);
  const wrong = `ctx_${'a'.repeat(32)}`;
  assert.equal((await f.rpc({ op: 'status', context: wrong })).error, 'CONTEXT_UNAVAILABLE');
  assert.equal((await f.rpc({ op: 'status', id: `rec_${'a'.repeat(32)}` })).error, 'RECORDING_MISMATCH');
  assert.equal((await f.rpc({ ...start, path: 'secret' })).error, 'INVALID_ARGUMENTS');
  assert.equal((await f.rpc({ ...start, label: 'bad\nlabel' })).error, 'INVALID_ARGUMENTS');
  assert.deepEqual(JSON.parse(await send(f.socket, '{bad')), { ok: false, error: 'INVALID_ARGUMENTS' });
  assert.equal(await send(f.socket, 'x'.repeat(8193)), '');
  assert.equal((await f.rpc({ op: 'status' })).state.status, 'ready');
  await chmod(dirname(f.socket), 0o755);
  assert.equal((await f.rpc(start)).error, 'CONTEXT_UNAVAILABLE');
  await chmod(dirname(f.socket), 0o700);
});
