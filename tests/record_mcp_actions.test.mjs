import assert from 'node:assert/strict';
import { randomUUID, webcrypto } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { renderMcpAction } from '../skills/har2load-record/scripts/mcp-actions.mjs';

const script = new URL('../skills/har2load-record/scripts/mcp-bootstrap.js', import.meta.url);
const bootstrap = await readFile(script, 'utf8');
const id = `rec_${'a'.repeat(32)}`;
const nonce = op => ({ start: '1', stop: '2', abort: '3' })[op].repeat(32);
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
  const started = await f.action('start', { raw: path });
  assert.deepEqual({...started},{id,status:'recording',local_receipt:false,receipt});
  assert.deepEqual(await f.action('start', { raw: path }), started);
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
    if (variant === 'success') assert.match((await first).receipt, /:start:100$/);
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
  const aborted = await f.action('abort');
  assert.deepEqual({...aborted},{id,status:'aborted',local_receipt:false,receipt:`h2l1:${nonce('abort')}:abort`});
  assert.deepEqual(await f.action('abort'),aborted);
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
  for (const bad of [{ op: 'finish' }, { op: 'step', raw: undefined }, { context: `${args.context}\n` }, { id: `${id}"` },
    { nonce: nonce('start').slice(1) }, { nonce: 'A'.repeat(32) }, { op: 'stop' }, { op: 'abort' }, { op: 'step' },
    ...['../raw.har', '/raw.har', '/private/../raw.har', '/private/foo.har', '/private//raw.har',
      'C:private\\raw.har', '\\\\server\\dir\\raw.har', '//server/dir/raw.har', 'C:\\private:stream\\raw.har',
      'C:\\con .txt\\raw.har', '/private/\0/raw.har'].map(raw => ({ raw }))])
    assert.throws(() => renderMcpAction({ ...args, ...bad }), /INVALID_MCP_ACTION/);
  assert.equal(typeof renderMcpAction({ ...args, raw: 'C:\\synthetic path\\raw.har' }), 'string');
  assert.equal(typeof renderMcpAction({ ...args, raw: `/synthetic/native-${'9'.repeat(32)}.har` }), 'string');
});

test('a clock rollback between request events permanently invalidates the capture', async t => {
  const f = fixture(t);
  await f.initialize(); await f.action('start'); // 100
  f.clock.now = 200;
  const request = {};
  f.ctx.emit('request', request);
  f.clock.now = 150;
  f.ctx.emit('requestfinished', request);
  f.clock.now = 220;
  await assert.rejects(f.action('stop'), denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(), 1);
});

test('the MCP controller refuses a directly supplied step even without generator checks', async t => {
  const f = fixture(t);
  await f.initialize();
  const stale = renderMcpAction({op:'stop', context:f.context, id, nonce:nonce('stop')})
    .replace('"op":"stop"', '"op":"step"');
  assert.match(stale, /"op":"step"/);
  await assert.rejects(f.run(stale),denied);
  await f.action('start');
  f.clock.now++;
  await assert.rejects(f.run(stale),denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(),0);
  assert.equal(await f.action('stop'),`h2l1:${nonce('stop')}:stop:101:0:0:0`);
  await assert.rejects(f.run(stale),denied);
});

test('bootstrap refuses to rediscover an incompatible controller on the same context', async t => {
  const f = fixture(t);
  await f.initialize();
  const controller = f.ctx[Symbol.for('har2load.record.mcp.v1')];
  delete controller.mode;
  await assert.rejects(f.boot(),denied);
  assert.equal(f.ctx.tracing.startHar.mock.callCount(),0);
});

test('stop and abort cannot reuse the start nonce', async t => {
  const f = fixture(t);
  await f.initialize(); await f.action('start');
  f.clock.now++;
  for (const op of ['stop','abort']) await assert.rejects(f.action(op,{nonce:nonce('start')}),denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(),0);
  assert.equal(await f.action('stop'), `h2l1:${nonce('stop')}:stop:${f.clock.now}:0:0:0`);
});

test('optional receipt transport never exports an existing or contaminated context and preserves recovery', async t => {
  for (const kind of ['recorded','existing','dirty','denied','write failure','abort','flush failure']) {
    const f = fixture(t);
    f.globals.crypto = webcrypto;
    f.globals.TextEncoder = TextEncoder;
    const writer = {pages:()=>[], close:t.mock.fn(async()=>{})};
    f.ctx.storageState = t.mock.fn(async()=>{ throw Error('never export the recorded context'); });
    f.browser.contexts = () => kind === 'existing' ? [f.ctx,writer] : [f.ctx];
    f.browser.newContext = t.mock.fn(async ({storageState}) => {
      if (kind === 'denied') throw Error('unsupported');
      if (kind === 'recorded') return f.ctx;
      writer.storageState = t.mock.fn(async options => {
        if (options?.path) throw Error('not writable');
        return kind === 'dirty' ? {...storageState,origins:[{}]} : storageState;
      });
      return writer;
    });
    if (kind === 'flush failure') f.ctx.tracing.stopHar = t.mock.fn(async()=>{throw Error('failed');});
    await f.initialize();
    await f.action('start',{raw:`/private/native-${'9'.repeat(32)}.har`});
    f.clock.now++;
    const op = kind === 'abort' ? 'abort' : 'stop';
    if (kind === 'flush failure') await assert.rejects(f.action(op),denied);
    else {
      const expected = `h2l1:${nonce(op)}:${op}${op==='stop'?':101:0:0:0':''}`;
      const result = await f.action(op);
      assert.equal(op==='stop' ? result : result.receipt,expected);
      assert.deepEqual(await f.action(op),result);
    }
    assert.equal(f.ctx.tracing.stopHar.mock.callCount(),1);
    assert.equal(f.ctx.storageState.mock.callCount(),0);
    assert.equal(f.browser.newContext.mock.callCount(),kind==='flush failure'?1:2);
    assert.equal(writer.close.mock.callCount(),['dirty','write failure','abort'].includes(kind)?2:kind==='flush failure'?1:0);
    const calls = ['recorded','existing','denied'].includes(kind) ? 0 : kind==='dirty' ? 1 : 2;
    assert.equal(writer.storageState?.mock.callCount() ?? 0,calls);
  }
});

test('a failed native start never creates a receipt writer', async t => {
  const f = fixture(t);
  f.globals.crypto = webcrypto;
  f.globals.TextEncoder = TextEncoder;
  f.browser.contexts = () => [f.ctx];
  f.browser.newContext = t.mock.fn();
  f.ctx.tracing.startHar = async () => { throw Error('start denied'); };
  await f.initialize();
  await assert.rejects(f.action('start',{raw:`/private/native-${'9'.repeat(32)}.har`}),denied);
  assert.equal(f.browser.newContext.mock.callCount(),0);
});

test('invalidated start before marker publication releases the HAR once and cannot be acknowledged', async t => {
  const f = fixture(t), entered = gate(), release = gate();
  f.globals.crypto = webcrypto;
  f.globals.TextEncoder = TextEncoder;
  f.browser.contexts = () => [f.ctx];
  const close = t.mock.fn(async()=>{});
  let writes = 0;
  f.browser.newContext = async ({storageState}) => ({
    pages:()=>[], close,
    async storageState(options) {
      if (options?.path) writes++;
      entered.release();
      await release.wait;
      return storageState;
    },
  });
  await f.initialize();
  const start = () => f.action('start',{raw:`/private/native-${'9'.repeat(32)}.har`});
  const result = start();
  await entered.wait;
  f.ctx.emit('requestfinished',{});
  release.release();
  await assert.rejects(result,denied);
  await assert.rejects(start(),denied);
  assert.equal(writes,0);
  assert.equal(close.mock.callCount(),1);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(),1);
  assert.equal(f.ctx.listenerCount('request'),0);
});

test('tab loss during marker export cannot report recording or stop the native recorder twice', async t => {
  const f = fixture(t);
  f.globals.crypto = webcrypto;
  f.globals.TextEncoder = TextEncoder;
  f.browser.contexts = () => [f.ctx];
  const close = t.mock.fn(async()=>{});
  let published;
  f.browser.newContext = async ({storageState}) => ({
    pages:()=>[], close,
    async storageState(options) {
      if (options?.path) {
        published = storageState.cookies[0].value;
        f.page.emit('close');
      }
      return storageState;
    },
  });
  await f.initialize();
  const start = () => f.action('start',{raw:`/private/native-${'9'.repeat(32)}.har`});
  await assert.rejects(start(),denied);
  assert.equal(published,`h2l1:${nonce('start')}:start:100`);
  await assert.rejects(start(),denied);
  assert.equal(close.mock.callCount(),1);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(),1);
});

test('invalid evidence after marker commit preserves acquisition history but blocks navigation', async t => {
  const f = fixture(t);
  f.globals.crypto = webcrypto;
  f.globals.TextEncoder = TextEncoder;
  f.browser.contexts = () => [f.ctx];
  let published;
  f.browser.newContext = async ({storageState}) => ({
    pages:()=>[], close:async()=>{},
    async storageState(options) {
      if (options?.path) {
        published = storageState.cookies[0].value;
        f.ctx.emit('requestfinished',{});
      }
      return storageState;
    },
  });
  await f.initialize();
  await assert.rejects(f.action('start',{raw:`/private/native-${'9'.repeat(32)}.har`}),denied);
  assert.equal(published,`h2l1:${nonce('start')}:start:100`);
  f.clock.now++;
  await assert.rejects(f.action('stop'),denied);
  assert.equal(f.ctx.tracing.stopHar.mock.callCount(),1);
});
