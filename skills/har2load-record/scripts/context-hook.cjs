'use strict';
// Trusted Node init-page hook. No control functions, dependency paths or HAR data enter the page.
const { constants, openSync, fchmodSync, fstatSync, closeSync, lstatSync, readSync, realpathSync } = require('node:fs');
const { createHash } = require('node:crypto');
const { unlink } = require('node:fs/promises');
const { dirname, join } = require('node:path');
const windows = process.platform === 'win32';
const { assertPrivateWindowsPaths } = require('./windows-private.cjs');
const bindings = new WeakMap();
const BLANK = 'about:blank';
const MAX_STEPS = 4096;
const MAX_REQUESTS = 65_536;
const MAX_HAR_BYTES = 64 * 1024 * 1024;
const HASH_CHUNK = 64 * 1024;
const failure = error => ({ ok: false, error });

// Runs in the first tab only. Check the document again *inside* the evaluation
// so navigation between page.url() and evaluate() cannot modify a business page.
function blankMarker({ token, install }) {
  if (location.href !== 'about:blank' || document.URL !== 'about:blank' || window.opener ||
      window !== window.top || history.length !== 1 || !document.body || !document.head) return false;
  const { documentElement: html, head, body } = document;
  if (html.childNodes.length !== 2 || html.firstChild !== head || html.lastChild !== body ||
      [html, head, body].some(el => el.attributes.length)) return false;
  if (!install) {
    const title = head.firstChild;
    return head.childNodes.length === 1 && title.localName === 'title' && !title.attributes.length &&
      [title, body].every(el => el.childNodes.length === 1 && el.firstChild.nodeType === 3 &&
        el.firstChild.nodeValue === token);
  }
  if (document.body.childNodes.length || document.head.childNodes.length) return false;
  document.title = token;
  document.body.textContent = token;
  return true;
}

function sameFile(a, b) {
  return ['dev', 'ino', 'size', 'mtimeNs', 'ctimeNs', 'mode', 'nlink', 'uid'].every(k => a[k] === b[k]);
}

function pinRaw(fd, path) {
  const before = fstatSync(fd, { bigint: true });
  if (!before.isFile() || before.nlink !== 1n || before.size <= 0n || before.size > BigInt(MAX_HAR_BYTES) ||
      (!windows && (before.uid !== BigInt(process.getuid()) || (before.mode & 0o077n)))) throw new Error();
  const size = Number(before.size), buf = Buffer.alloc(HASH_CHUNK), hash = createHash('sha256');
  for (let pos = 0; pos < size;) {
    const n = readSync(fd, buf, 0, Math.min(buf.length, size - pos), pos);
    if (!n) throw new Error();
    hash.update(buf.subarray(0, n));
    pos += n;
  }
  if (!sameFile(before, fstatSync(fd, { bigint: true })) ||
      !sameFile(before, lstatSync(path, { bigint: true }))) throw new Error();
  return { capture_bytes: size, capture_sha256: hash.digest('hex') };
}

function privateRaw(path, pin) {
  if (windows) {
    assertPrivateWindowsPaths([{ path: dirname(path), kind: 'directory' }, { path, kind: 'file' }]);
  } else {
    const parent = lstatSync(dirname(path));
    if (realpathSync(dirname(path)) !== dirname(path) || !parent.isDirectory() ||
        parent.uid !== process.getuid() || (parent.mode & 0o077)) throw new Error();
  }
  const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = fstatSync(fd);
    if (!info.isFile() || info.nlink !== 1 || (!windows && info.uid !== process.getuid())) throw new Error();
    if (!windows) fchmodSync(fd, 0o600);
    return pin ? pinRaw(fd, path) : null;
  } finally { closeSync(fd); }
}

const fields = {
  start: ['op', 'context', 'scenario', 'label'], step: ['op', 'context', 'id', 'label'],
  abort: ['op', 'context', 'id'], 'prepare-close': ['op', 'context', 'id'], status: ['op', 'context'],
  'claim-status': ['op', 'context'],
};

function shape(request, registry) {
  if (!request || typeof request.op !== 'string' || !Object.hasOwn(fields, request.op)) return false;
  const keys = [...fields[request.op]];
  if (request.op === 'status' && Object.hasOwn(request, 'id')) keys.push('id');
  if (Object.keys(request).length !== keys.length || !keys.every(key => Object.hasOwn(request, key))) return false;
  return registry.isContext(request.context) && (!keys.includes('id') || registry.isRecording(request.id)) &&
    ['label', 'scenario'].every(key => !keys.includes(key) || registry.validLabel(request[key]));
}

class LiveContext {
  queue = Promise.resolve();
  pending = new WeakSet();
  seen = new WeakSet();
  closing = false;
  tainted = false;
  active = false;
  lastObserved = 0;
  counts = { pending_count: 0, failed_count: 0, request_count: 0 };

  constructor(page) {
    this.page = page;
    this.ctx = page.context();
    this.nativeClose = this.ctx.close.bind(this.ctx);
    this.ctx.close = (...args) => this.close(args);
    this.ctx.once('close', () => this.disconnected());
    this.ctx.on('request', r => this.request(r));
    this.ctx.on('requestfinished', r => this.terminal(r, false));
    this.ctx.on('requestfailed', r => this.terminal(r, true));
    this.ctx.on('page', p => { if (p !== page) this.preflightEvent(); });
    for (const event of ['framenavigated', 'frameattached', 'popup', 'close']) {
      page.on(event, () => this.preflightEvent());
    }
    this.tainted = !this.blank();
  }

  enqueue(work) {
    const result = this.queue.then(work);
    this.queue = result.catch(() => {});
    return result;
  }

  blank() {
    const tabs = this.ctx.pages();
    return tabs.length === 1 && tabs[0] === this.page && this.page.url() === BLANK &&
      this.page.frames().length === 1 && !this.page.isClosed();
  }

  preflightEvent() {
    if (this.active || this.tainted) return;
    this.tainted = true;
    if (this.state?.status === 'ready') this.invalidate();
  }

  request(r) {
    if (!this.active) return this.preflightEvent();
    if (!this.observeClock(Date.now())) return;
    if (this.seen.has(r) || this.counts.request_count >= MAX_REQUESTS) return this.invalidate();
    this.seen.add(r);
    this.pending.add(r);
    this.counts.request_count++;
    this.counts.pending_count++;
  }

  terminal(r, failed) {
    if (!this.active) return this.preflightEvent();
    if (!this.observeClock(Date.now())) return;
    if (!this.pending.delete(r)) return this.invalidate();
    this.counts.pending_count--;
    if (failed) this.counts.failed_count++;
  }

  async marker(install) {
    if (this.tainted || this.closing || !this.blank() || (await this.page.requests()).length) return false;
    if (this.tainted || this.closing || !this.blank()) return false;
    const marked = await this.page.evaluate(blankMarker, { token: this.state.context, install });
    return marked && !this.tainted && !this.closing && this.blank() &&
      this.ctx.browser()?.isConnected() === true;
  }

  snapshot() {
    return { ok: true, state: structuredClone({ ...this.state, ...this.counts }) };
  }

  save() {
    const reply = this.snapshot();
    this.registry.saveStateSync(this.dir, reply.state);
    return reply;
  }

  invalidate() {
    this.active = false;
    this.tainted = true;
    if (this.state && this.state.status !== 'aborted') {
      this.state.status = 'unavailable';
      this.state.closed_at = null;
      delete this.state.capture_sha256;
      delete this.state.capture_bytes;
      if (this.nativeFlushing) this.state.cleanup = 'pending';
      this.reserveStop();
      try { this.save(); } catch { /* No success may be reported from stale state. */ }
    }
  }

  async initialize() {
    const [registry, rpc] = await Promise.all([import('./registry.mjs'), import('./context-rpc.mjs')]);
    this.registry = registry;
    const { dir, context } = await registry.newContextDir(await registry.rootDir());
    this.dir = dir;
    this.raw = join(dir, 'raw.har');
    this.state = { context, id: null, scenario: null, status: 'ready', steps: [], closed_at: null,
      close_prepared: false };
    if (!await this.marker(true) || this.closing || this.tainted) throw new Error();
    this.endpoint = await rpc.serveContext((req, connected) =>
      this.enqueue(() => connected() ? this.dispatch(req, connected) : failure('CONTEXT_UNAVAILABLE')));
    await registry.saveEndpoint(dir, this.endpoint.path);
    this.endpointWritten = true;
    if (this.closing || this.tainted) throw new Error();
    this.save();
  }

  async dispatch(req, connected) {
    try {
      if (!shape(req, this.registry)) return failure('INVALID_ARGUMENTS');
      if (this.closing || req.context !== this.state.context) return failure('CONTEXT_UNAVAILABLE');
      if (req.id && req.id !== this.state.id) return failure('RECORDING_MISMATCH');
      if (req.op === 'claim-status') return this.claimStatus();
      if (req.op === 'status') return this.snapshot();
      if (req.op === 'start') return await this.start(req, connected);
      if (this.state.status !== 'recording') return failure('CONTEXT_UNAVAILABLE');
      if (req.op === 'abort') return await this.abort();
      if (req.op === 'prepare-close') return this.prepareClose();
      if (this.state.close_prepared) return failure('CLOSE_PREPARED');
      return this.step(req.label);
    } catch { this.invalidate(); return failure('CONTEXT_UNAVAILABLE'); }
  }

  async claimable() {
    return this.state.id === null && this.state.status === 'ready' && await this.marker(false) &&
      !lstatSync(this.raw, { throwIfNoEntry: false });
  }

  async claimStatus() {
    // A distinct read-only operation also makes older, snapshot-only hooks fail closed.
    try {
      const status = await this.claimable() ? 'ready' : 'unavailable';
      return { ok: true, state: { context: this.state.context, status } };
    } catch { return failure('CONTEXT_UNAVAILABLE'); }
  }

  async start({ scenario, label }, connected) {
    if (this.state.id) return failure('ALREADY_CLAIMED');
    if (!await this.claimable() || this.tainted || this.closing) {
      this.invalidate(); return failure('CONTEXT_NOT_FRESH');
    }
    if (!connected()) return failure('CONTEXT_UNAVAILABLE');
    const at = Date.now();
    if (!this.observeClock(at)) return failure('CLOCK_CONFLICT');
    Object.assign(this.state, { id: this.registry.newRecordingId(), scenario,
      steps: [{ label, at }], status: 'unavailable' });
    this.save(); // Reserve the one claim before invoking the native recorder.
    return this.beginHar(connected);
  }

  async beginHar(connected) {
    await this.ctx.tracing.startHar(this.raw, { mode: 'full', content: 'embed' });
    this.harOwned = true;
    let reply;
    try { reply = await this.confirmStart(connected); }
    catch { this.invalidate(); reply = failure('CONTEXT_UNAVAILABLE'); }
    return reply;
  }

  async confirmStart(connected) {
    if (!await this.marker(false) || this.tainted || this.closing || !connected()) {
      this.invalidate(); return failure('CONTEXT_NOT_FRESH');
    }
    if (!this.observeClock(Date.now())) return failure('CLOCK_CONFLICT');
    this.active = true;
    this.state.status = 'recording';
    return this.save();
  }

  observeClock(at) {
    if (!Number.isSafeInteger(at) || at <= 0 || at < this.lastObserved) {
      this.invalidate(); return false;
    }
    this.lastObserved = at;
    return true;
  }

  afterLast(at) { return Number.isSafeInteger(at) && at > this.state.steps.at(-1).at; }

  step(label) {
    if (this.state.steps.length >= MAX_STEPS || this.state.steps.some(s => s.label === label)) {
      return failure('INVALID_ARGUMENTS');
    }
    const at = Date.now();
    if (!this.observeClock(at) || !this.afterLast(at)) { this.invalidate(); return failure('CLOCK_CONFLICT'); }
    this.state.steps.push({ label, at });
    return this.save();
  }

  prepareClose() {
    if (!this.observeClock(Date.now())) return failure('CLOCK_CONFLICT');
    if (this.state.close_prepared) return this.snapshot();
    this.state.close_prepared = true;
    return this.save();
  }

  async abort() {
    this.active = false;
    this.state.status = 'aborted';
    this.reserveStop();
    this.save();
    await this.drainStop();
    return this.state.cleanup === 'stopped' ? this.snapshot() : failure('CONTEXT_UNAVAILABLE');
  }

  reserveStop() {
    if (!this.harOwned) return false;
    this.harOwned = false;
    this.state.cleanup = 'pending';
    this.stopReserved = true;
    this.enqueue(() => this.drainStop());
    return true;
  }

  async drainStop() {
    if (!this.stopReserved) return;
    this.stopReserved = false;
    try {
      await this.ctx.tracing.stopHar();
      this.sealRaw(false);
      this.state.cleanup = 'stopped';
    } catch {
      this.state.status = 'unavailable';
      this.state.cleanup = 'failed';
    }
    this.save();
  }

  sealRaw(pin) {
    try { return privateRaw(this.raw, pin); }
    catch { return null; }
  }

  close(args) {
    if (this.closePromise) return this.closePromise;
    this.closing = true;
    const at = Date.now();
    if (this.active) this.observeClock(at);
    const pending = this.counts.pending_count;
    this.closePromise = this.enqueue(() => this.gracefulClose(args, at, pending));
    return this.closePromise;
  }

  async gracefulClose(args, at, pending) {
    // A preceding invalidation can reserve cleanup while native start is resolving.
    if (this.stopReserved) await this.drainStop().catch(() => this.invalidate());
    const nativeOwnsHar = this.nativeFlushing = this.harOwned;
    this.harOwned = false;
    try {
      this.awaitingNative = true;
      await this.nativeClose(...args);
      this.nativeFlushing = false;
      this.awaitingNative = false;
      this.active = false;
      this.counts.pending_count = Math.max(pending, this.counts.pending_count);
      this.afterNative(at, nativeOwnsHar);
    } catch {
      this.sealRaw(false);
      this.unconfirmedClose(nativeOwnsHar, false);
      throw new Error('CONTEXT_UNAVAILABLE');
    } finally { await this.finishClose(); }
  }

  afterNative(at, nativeOwnsHar) {
    const confirmed = this.sawNativeEvent && this.ctx.browser()?.isConnected() === true;
    const eligible = confirmed && nativeOwnsHar && this.state.status === 'recording' &&
      this.state.close_prepared && this.afterLast(at);
    const pin = this.sealRaw(eligible);
    if (eligible && pin) {
      Object.assign(this.state, pin, { status: 'closed', closed_at: at });
      this.save();
    } else this.unconfirmedClose(nativeOwnsHar, confirmed);
  }

  unconfirmedClose(nativeOwnsHar, stopped) {
    this.nativeFlushing = false;
    if (nativeOwnsHar) this.state.cleanup = stopped ? 'stopped' : 'failed';
    if (nativeOwnsHar && !this.sawNativeEvent && this.ctx.isClosed?.() === false) this.harOwned = true;
    this.invalidate();
  }

  async finishClose() {
    this.awaitingNative = false;
    try { if (this.stopReserved) await this.drainStop(); }
    finally { await this.stop(); }
  }

  disconnected() {
    if (this.awaitingNative) {
      this.sawNativeEvent = true; // Export can still throw after the native event.
      return;
    }
    this.closing = true;
    this.invalidate();
    void this.stop().catch(() => {});
  }

  async stop() {
    const endpoint = this.endpoint;
    this.endpoint = undefined;
    const written = this.endpointWritten;
    this.endpointWritten = false;
    try { if (written) await unlink(join(this.dir, 'endpoint.json')); }
    finally { if (endpoint) await endpoint.stop(); }
  }
}

// Stock @playwright/mcp 0.0.86: require(initPage).default({ page }).
module.exports.default = async ({ page }) => {
  const ctx = page.context();
  if (bindings.has(ctx)) return bindings.get(ctx);
  const live = new LiveContext(page);
  const ready = live.enqueue(() => live.initialize()).catch(async () => {
    live.invalidate();
    await live.stop();
    throw new Error('CONTEXT_UNAVAILABLE');
  });
  bindings.set(ctx, ready);
  return ready;
};
