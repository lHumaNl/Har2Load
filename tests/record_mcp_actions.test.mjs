import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { renderMcpAction } from '../skills/har2load-record/scripts/mcp-actions.mjs';

const script = new URL('../skills/har2load-record/scripts/mcp-bootstrap.js', import.meta.url);
const bootstrap = await readFile(script, 'utf8');
const id = `rec_${'a'.repeat(32)}`;
const nonce = op => ({ start: '1', stop: '2', abort: '3', step: '4' })[op].repeat(32);
const raw = '/synthetic private/raw.har';
const denied = /^Error: CAPTURE_UNAVAILABLE$/;
const gate = () => {
  let release;
  const wait = new Promise(resolve => { release = resolve; });
  return { release, wait };
};

function documentFixture() {
  const node = () => ({ attributes: [], childNodes: [] });
  const head = node(), body = node(), html = node(), window = {};
  Object.assign(html, { childNodes: [head, body], firstChild: head, lastChild: body });
  window.top = window;
  return { location: { href: 'about:blank' }, history: { length: 1 }, window,
    document: { URL: 'about:blank', documentElement: html, head, body } };
}

function fixture(t) {
  const ctx = new EventEmitter(), browser = new EventEmitter(), doc = documentFixture();
  const clock = { now: 100 }, globals = { setTimeout, clearTimeout, crypto: { randomUUID }, Date: { now: () => clock.now } };
  const page = Object.assign(new EventEmitter(), { context: () => ctx, isClosed: () => false,
    frames: () => [{}], url: () => doc.location.href, requests: async () => [], workers: () => [],
    evaluate: (fn, ...args) => { assert.equal(args.length, 0); return runInNewContext(`(${fn})()`, { ...doc }); } });
  browser.isConnected = () => true;
  Object.assign(ctx, { pages: () => [page], browser: () => browser, serviceWorkers: () => [],
    tracing: { startHar: t.mock.fn(async () => {}), stopHar: t.mock.fn(async () => {}) } });
  const run = (source, caller = page) => runInNewContext(`(${source})`, { ...globals })(caller);
  const f = { run, ctx, page, browser, clock, globals, doc, boot: () => run(bootstrap) };
  f.initialize = async () => { f.context = await f.boot(); };
  f.action = (op, overrides = {}) => run(renderMcpAction({ op, context: f.context, id,
    nonce: nonce(op), ...(op === 'start' && { raw }), ...overrides }));
  return f;
}

test('bootstrap binds only to the host context and is repeatable in new tool realms', async t => {
  const f = fixture(t), other = fixture(t);
  const [a, b] = await Promise.all([f.boot(), f.boot()]);
  assert.match(a, /^ctx_[a-f0-9]{32}$/);
  assert.equal(a, b);
  assert.notEqual(await other.boot(), a);
  assert.equal(f.ctx.listenerCount('request'), 1);
  assert.deepEqual(f.doc, documentFixture());
  assert.equal(f.ctx.tracing.startHar.mock.callCount(), 0);
  delete other.globals.crypto; // Existing bound controller does not need new entropy.
  assert.match(await other.boot(), /^ctx_/);
  const unsupported = fixture(t);
  delete unsupported.globals.crypto;
  await assert.rejects(unsupported.boot(), denied);
  assert.equal(unsupported.ctx.listenerCount('request'), 0);
});

test('pre-claim URL, pristine document, history, workers and previous requests are rechecked', async t => {
  const changes = [
    f => { f.doc.history.length = 2; }, f => { f.doc.window.opener = {}; },
    f => { f.doc.document.body.childNodes.push({}); }, f => { f.doc.location.href = 'https://synthetic.invalid/'; },
    f => { f.page.requests = async () => [{}]; }, f => { f.ctx.pages = () => [f.page, {}]; },
    f => { f.page.workers = () => [{}]; }, f => { f.ctx.serviceWorkers = () => [{}]; },
  ];
  for (const change of changes) {
    const f = fixture(t);
    await f.initialize();
    change(f);
    await assert.rejects(f.action('start'), denied);
    assert.equal(f.ctx.tracing.startHar.mock.callCount(), 0);
  }
});

test('pre-claim activity latches taint; subsequent blank appearance cannot revive it', async t => {
  for (const [source, event] of [['ctx', 'request'], ['ctx', 'requestfinished'], ['ctx', 'page'],
    ['page', 'framenavigated'], ['page', 'frameattached'], ['page', 'popup'], ['page', 'websocket'],
    ['browser', 'disconnected'], ['ctx', 'close'], ['page', 'crash']]) {
    const f = fixture(t);
    await f.initialize();
    f[source].emit(event, {});
    await assert.rejects(f.boot(), denied);
    await assert.rejects(f.action('start'), denied);
    assert.equal(f.ctx.tracing.startHar.mock.callCount(), 0);
  }
});

test('identical start recovers its before-native timestamp; identity, path and nonce are pinned', async t => {
  const f = fixture(t), b = fixture(t);
  await Promise.all([f.initialize(), b.initialize()]);
  await assert.rejects(f.action('start', { context: b.context }), denied);
  const path = '/private/"; noCodeHere(); `${x}`/raw.har';
  f.ctx.tracing.startHar = t.mock.fn((file, options) => {
    assert.equal(file, path);
    assert.equal(JSON.stringify(options), '{"mode":"full","content":"embed"}');
    f.clock.now++;
  });
  const receipt = `h2l1:${nonce('start')}:start:100`;
  assert.equal(await f.action('start', { raw: path }), receipt);
  assert.equal(await f.action('start', { raw: path }), receipt);
  for (const change of [{ id: `rec_${'9'.repeat(32)}` }, { raw }, { nonce: '0'.repeat(32) }])
    await assert.rejects(f.action('start', { raw: path, ...change }), denied);
  await assert.rejects(b.action('stop', { context: f.context }), denied);
  await assert.rejects(f.action('abort', { id: `rec_${'f'.repeat(32)}` }), denied);
  assert.equal(f.ctx.tracing.startHar.mock.callCount(), 1);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 0);
});

test('stop freezes evidence before flush, awaits it, and only the identical ticket recovers', async t => {
  const f = fixture(t), entered = gate(), flush = gate();
  await f.initialize();
  await f.action('start');
  const [finished, pending, failed] = [{}, {}, {}];
  for (const r of [finished, pending, failed]) f.ctx.emit('request', r);
  f.ctx.emit('requestfinished', finished);
  f.ctx.emit('requestfailed', failed);
  f.clock.now++;
  f.ctx.tracing.stopHar = t.mock.fn(async () => {
    entered.release(); await flush.wait;
    f.ctx.emit('requestfinished', pending);
    f.clock.now++;
  });
  const response = f.action('stop');
  await entered.wait;
  for (const op of ['stop', 'abort', 'start']) await assert.rejects(f.action(op), denied);
  flush.release();
  assert.equal(await response, `h2l1:${nonce('stop')}:stop:101:3:1:1`);
  assert.equal(await f.action('stop'), await response);
  await assert.rejects(f.action('stop', { nonce: '0'.repeat(32) }), denied);
  await assert.rejects(f.action('abort'), denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  assert.equal(f.browser.listenerCount('disconnected'), 0);
});

test('overlapping starts, rejected foreign recordings and taint during native start fail closed', async t => {
  for (const variant of ['success', 'foreign', 'taint']) {
    const f = fixture(t), entered = gate(), proceed = gate();
    await f.initialize();
    f.ctx.tracing.startHar = t.mock.fn(async () => {
      entered.release(); await proceed.wait;
      if (variant === 'foreign') throw Error('private file');
      if (variant === 'taint') f.ctx.emit('request', {});
    });
    const first = f.action('start');
    await entered.wait;
    for (const op of ['start', 'stop', 'abort']) await assert.rejects(f.action(op), denied);
    proceed.release();
    if (variant === 'success') assert.match(await first, /:start:100$/);
    else {
      await assert.rejects(first, denied);
      await assert.rejects(f.action('start'), denied);
      await assert.rejects(f.action('abort'), denied);
    }
    assert.equal(f.ctx.tracing.startHar.mock.callCount(), 1);
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(), Number(variant === 'taint'));
  }
});

test('uncertain stop failure, new traffic, disconnect, or clock rollback during flush never yields a receipt', async t => {
  for (const effect of [f => { f.clock.now--; }, f => { f.ctx.emit('request', {}); },
    f => { f.browser.emit('disconnected'); }, () => { throw Error('private detail'); }]) {
    const f = fixture(t);
    await f.initialize(); await f.action('start');
    f.clock.now++;
    f.ctx.tracing.stopHar = t.mock.fn(async () => effect(f));
    await assert.rejects(f.action('stop'), denied);
    for (const op of ['stop', 'abort', 'start']) await assert.rejects(f.action(op), denied);
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  }
});

test('tab loss cleans up its owned context recorder; context loss cannot stop an unrelated recorder', async t => {
  for (const phase of ['starting', 'active']) for (const source of ['page', 'ctx']) {
    const f = fixture(t), entered = gate(), release = gate();
    await f.initialize();
    f.ctx.tracing.startHar = async () => { entered.release(); await release.wait; };
    const start = f.action('start');
    await entered.wait;
    if (phase === 'active') { release.release(); await start; }
    f[source].emit('close');
    if (phase === 'starting') { release.release(); await assert.rejects(start, denied); }
    await assert.rejects(f.action('stop'), denied);
    await assert.rejects(f.action('abort'), denied);
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(), Number(source === 'page'));
  }
});

test('invalid request evidence or boundary clock releases recorder but never attests a stop', async t => {
  for (const effect of [
    f => { f.ctx.emit('requestfailed', {}); },
    f => { const r = {}; f.ctx.emit('request', r); f.ctx.emit('requestfinished', r); f.ctx.emit('request', r); },
    f => { for (let i = 0; i <= 65_536; i++) f.ctx.emit('request', {}); },
    f => { f.ctx.emit('request', {}); f.clock.now--; },
    f => { f.clock.now = 100; },
  ]) {
    const f = fixture(t);
    await f.initialize(); await f.action('start');
    f.clock.now++;
    effect(f);
    await assert.rejects(f.action('stop'), denied);
    await assert.rejects(f.action('start'), denied);
    await assert.rejects(f.action('abort'), denied);
    await assert.rejects(f.action('stop'), denied);
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
  }
});

test('abort releases only an owned recording and replay has no side effects', async t => {
  const f = fixture(t);
  await f.initialize();
  await assert.rejects(f.action('abort'), denied);
  await f.action('start');
  f.ctx.emit('requestfailed', {}); // Cannot attest capture but may explicitly abandon it.
  assert.equal(await f.action('abort'), `h2l1:${nonce('abort')}:abort`);
  assert.equal(await f.action('abort'), `h2l1:${nonce('abort')}:abort`);
  await assert.rejects(f.action('abort', { nonce: '0'.repeat(32) }), denied);
  await assert.rejects(f.action('stop'), denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
});

test('start timeout permanently tombstones claim and stops only a later confirmed native acquisition', async t => {
  const f = fixture(t), entered = gate(), proceed = gate(), stopped = gate();
  let expire;
  f.globals.setTimeout = cb => { expire = cb; };
  f.globals.clearTimeout = () => {};
  await f.initialize();
  f.ctx.tracing.startHar = async () => { entered.release(); await proceed.wait; };
  f.ctx.tracing.stopHar = t.mock.fn(async () => { stopped.release(); });
  const result = f.action('start');
  await entered.wait;
  expire();
  await assert.rejects(result, denied);
  await assert.rejects(f.action('abort'), denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 0);
  proceed.release();
  await stopped.wait;
  await assert.rejects(f.action('start'), denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
});

test('generator accepts only a closed operation vocabulary, exact tokens and local raw filenames', () => {
  const args = { op: 'start', context: `ctx_${'c'.repeat(32)}`, id, nonce: nonce('start'), raw };
  for (const bad of [{ op: 'finish' }, { context: `${args.context}\n` }, { id: `${id}"` },
    { nonce: nonce('start').slice(1) }, { nonce: 'A'.repeat(32) }, { op: 'stop' }, { op: 'abort' }, { op: 'step' },
    ...['../raw.har', '/raw.har', '/private/../raw.har', '/private/foo.har', '/private//raw.har',
      'C:private\\raw.har', '\\\\server\\dir\\raw.har', '//server/dir/raw.har', 'C:\\private:stream\\raw.har',
      'C:\\con .txt\\raw.har', '/private/\0/raw.har'].map(raw => ({ raw }))])
    assert.throws(() => renderMcpAction({ ...args, ...bad }), /INVALID_MCP_ACTION/);
  assert.equal(typeof renderMcpAction({ ...args, raw: 'C:\\synthetic path\\raw.har' }), 'string');
  assert.equal(typeof renderMcpAction({ ...args, raw: `/synthetic/native-${'9'.repeat(32)}.har` }), 'string');
});

test('a clock rollback at step after a request permanently invalidates the capture', async t => {
  const f = fixture(t);
  await f.initialize(); await f.action('start'); // 100
  f.clock.now = 200;
  f.ctx.emit('request', {});
  f.clock.now = 150;
  await assert.rejects(f.action('step'), denied);
  f.clock.now = 220;
  f.ctx.emit('request', {});
  await assert.rejects(f.action('step'), denied);
  await assert.rejects(f.action('stop'), denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
});

test('step replay returns its original receipt and does not read or advance the observed clock', async t => {
  const f = fixture(t), second = '5'.repeat(32);
  await f.initialize(); await f.action('start');
  f.clock.now = 110;
  const first = await f.action('step');
  assert.equal(first, `h2l1:${nonce('step')}:step:110`);
  f.clock.now = 120;
  assert.equal(await f.action('step', { nonce: second }), `h2l1:${second}:step:120`);
  f.clock.now = 105; // An older nonce only retrieves its immutable receipt.
  assert.equal(await f.action('step'), first);
  f.clock.now = 130;
  assert.equal(await f.action('stop'), `h2l1:${nonce('stop')}:stop:130:0:0:0`);
  await assert.rejects(f.action('step'), denied);
});

test('boundaries must strictly follow start and the last new step even after stale receipt recovery', async t => {
  for (const [firstStep, op] of [[false, 'step'], [true, 'step'], [true, 'stop']]) {
    const f = fixture(t);
    await f.initialize(); await f.action('start');
    if (firstStep) {
      f.clock.now++;
      await f.action('step');
      f.clock.now++;
      await f.action('step', { nonce: '5'.repeat(32) });
      await f.action('step');
    }
    await assert.rejects(f.action(op, { nonce: '6'.repeat(32) }), denied);
    f.clock.now++;
    await assert.rejects(f.action('stop'), denied);
  }
});

test('steps reject wrong ownership, phases and cross-operation nonce reuse without side effects', async t => {
  const f = fixture(t);
  await f.initialize();
  await assert.rejects(f.action('step'), denied);
  await f.action('start');
  f.clock.now++;
  for (const change of [{ id: `rec_${'f'.repeat(32)}` }, { context: `ctx_${'f'.repeat(32)}` },
    { nonce: nonce('start') }]) await assert.rejects(f.action('step', change), denied);
  await f.action('step');
  await assert.rejects(f.action('abort', { nonce: nonce('step') }), denied);
  f.ctx.emit('close');
  await assert.rejects(f.action('step'), denied);
});

test('the 4096-step limit includes start; full caches allow receipt recovery and stop', async t => {
  const f = fixture(t), key = n => n.toString(16).padStart(32, '0');
  await f.initialize(); await f.action('start');
  for (let i = 1; i < 4096; i++) {
    f.clock.now++;
    assert.equal(await f.action('step', { nonce: key(i) }), `h2l1:${key(i)}:step:${100 + i}`);
  }
  f.clock.now++;
  await assert.rejects(f.action('step', { nonce: key(4096) }), denied);
  assert.equal(await f.action('step', { nonce: key(1) }), `h2l1:${key(1)}:step:101`);
  assert.equal(await f.action('stop'), `h2l1:${nonce('stop')}:stop:${f.clock.now}:0:0:0`);
});
