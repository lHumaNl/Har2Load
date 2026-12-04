async page => {
  // This expression is loaded by filename. The controller belongs to the host
  // BrowserContext, not a document or a tool call's short-lived global object.
  const key = Symbol.for('har2load.record.mcp.v1');
  const maxRequests = 65_536;
  const maxSteps = 4096;
  const operationTimeoutMs = 60_000;
  const unavailable = () => new Error('CAPTURE_UNAVAILABLE');
  const check = value => { if (!value) throw unavailable(); };

  async function bounded(work) {
    let timer;
    try {
      const expiry = new Promise((_, reject) => {
        timer = setTimeout(() => reject(unavailable()), operationTimeoutMs);
      });
      return await Promise.race([expiry, work()]);
    } finally { clearTimeout(timer); }
  }

  // Read-only freshness probe. No arguments, IDs, paths, or capability enter
  // the document. No page script is installed and no result text is imported.
  function emptyDocument() {
    const { documentElement: html, head, body } = document;
    return location.href === 'about:blank' && document.URL === location.href &&
      window === window.top && !window.opener && history.length === 1 &&
      html?.childNodes.length === 2 && html.firstChild === head && html.lastChild === body &&
      [html, head, body].every(node => node && !node.attributes.length) &&
      !head.childNodes.length && !body.childNodes.length;
  }

  class Capture {
    phase = 'ready';
    invalid = false;
    owned = false;
    subscriptions = [];
    seen = new WeakSet();
    pending = new WeakSet();
    total = 0;
    open = 0;
    failed = 0;
    lastAt = 0;
    stepTimes = new Map();

    constructor(context) {
      check(typeof globalThis.crypto?.randomUUID === 'function');
      check(typeof context.tracing?.startHar === 'function' && typeof context.tracing.stopHar === 'function');
      this.token = `ctx_${globalThis.crypto.randomUUID().replaceAll('-', '')}`;
      this.ctx = context;
      this.browser = context.browser();
      this.tab = page;
    }

    on(emitter, name, fn) {
      emitter.on(name, fn);
      this.subscriptions.push(() => emitter.off(name, fn));
    }

    watch() {
      const gone = () => { this.contextGone = true; this.disconnected(); };
      const taint = () => { if (['ready', 'starting'].includes(this.phase)) this.invalid = true; };
      this.on(this.browser, 'disconnected', gone);
      this.on(this.ctx, 'close', gone);
      for (const event of ['page', 'serviceworker']) this.on(this.ctx, event, taint);
      for (const event of ['frameattached', 'framenavigated', 'popup', 'websocket', 'worker'])
        this.on(this.tab, event, taint);
      for (const event of ['close', 'crash']) this.on(this.tab, event, () => this.disconnected());
      for (const event of ['request', 'requestfinished', 'requestfailed'])
        this.on(this.ctx, event, request => this.observe(event, request));
    }

    detach() {
      for (const off of this.subscriptions.splice(0)) off();
    }

    disconnected() {
      this.lost = this.invalid = true;
      this.detach();
      // The original tab can vanish without closing its BrowserContext.
      if (this.phase === 'active' && this.owned && this.contextLive()) {
        this.phase = 'failed';
        void bounded(() => this.stopOwned()).catch(() => {});
      }
    }

    clock() {
      const at = Date.now();
      check(Number.isSafeInteger(at) && at > 0 && at >= this.lastAt);
      return this.lastAt = at;
    }

    observe(event, request) {
      if (this.invalid || this.phase === 'aborting') return;
      try {
        check(this.phase === 'active' || this.phase === 'stopping');
        this.clock();
        if (event === 'request') {
          check(this.phase !== 'stopping' && this.total < maxRequests && !this.seen.has(request));
          this.seen.add(request);
          this.pending.add(request);
          this.total++;
          this.open++;
        } else {
          check(this.pending.delete(request));
          this.open--;
          if (event === 'requestfailed') this.failed++;
        }
      } catch { this.invalid = true; }
    }

    contextLive() { return !this.contextGone && this.browser.isConnected() && !this.ctx.isClosed?.(); }
    live() { return !this.lost && !this.tab.isClosed() && this.contextLive(); }

    blank() {
      const tabs = this.ctx.pages();
      return this.live() && !this.invalid && tabs.length === 1 && tabs[0] === this.tab &&
        this.tab.url() === 'about:blank' && this.tab.frames().length === 1 &&
        !this.ctx.serviceWorkers().length && !this.tab.workers().length;
    }

    async fresh() {
      check(this.blank() && !(await this.tab.requests()).length);
      check(this.blank() && (await this.tab.evaluate(emptyDocument)) === true);
      check(this.blank());
    }

    async discover(caller) {
      check(caller === this.tab && this.phase === 'ready');
      try { await bounded(() => this.fresh()); }
      catch {
        this.invalid = true;
        if (this.phase === 'ready') this.detach();
        throw unavailable();
      }
      check(this.phase === 'ready');
      return this.token;
    }

    async start({ id, nonce, raw }) {
      check(this.phase === 'ready' && !this.invalid);
      this.phase = 'starting';
      Object.assign(this, { id, startNonce: nonce, raw });
      try {
        await bounded(() => this.begin());
        check(this.live() && !this.invalid);
        this.lastStepAt = this.startedAt;
        this.stepTimes.set(nonce, this.startedAt); // Start also opens the first step.
        this.phase = 'active';
        return this.startReceipt = `h2l1:${nonce}:start:${this.startedAt}`;
      } catch {
        this.invalid = true;
        this.phase = 'failed';
        this.detach();
        if (this.owned && this.contextLive()) await bounded(() => this.stopOwned());
        throw unavailable();
      }
    }

    async begin() {
      await this.fresh();
      check(!this.invalid && this.phase === 'starting');
      this.startedAt = this.clock();
      await this.ctx.tracing.startHar(this.raw, { mode: 'full', content: 'embed' });
      this.owned = true; // Never stop on a rejected or still-uncertain native start.
      if (this.phase === 'failed') {
        if (this.contextLive()) await this.stopOwned();
        throw unavailable();
      }
      await this.fresh();
      this.clock();
    }

    async stopOwned() {
      check(this.owned);
      this.owned = false; // No retry after an uncertain native flush.
      await this.ctx.tracing.stopHar();
    }

    nextBoundaryAt() {
      try {
        const at = this.clock();
        check(!this.invalid && at > this.lastStepAt);
        return at;
      } catch { this.invalid = true; throw unavailable(); }
    }

    step(nonce) {
      check(this.phase === 'active' && this.owned && !this.invalid && nonce !== this.startNonce);
      if (!this.stepTimes.has(nonce)) {
        check(this.stepTimes.size < maxSteps);
        this.lastStepAt = this.nextBoundaryAt();
        this.stepTimes.set(nonce, this.lastStepAt);
      }
      return `h2l1:${nonce}:step:${this.stepTimes.get(nonce)}`;
    }

    boundary() {
      const at = this.nextBoundaryAt();
      return `${at}:${this.total}:${this.open}:${this.failed}`;
    }

    async finish({ op, nonce }) {
      check(this.phase === 'active' && this.owned && !this.stepTimes.has(nonce));
      const stopping = op === 'stop';
      let suffix = '';
      if (stopping) {
        try { suffix = `:${this.boundary()}`; }
        catch { this.invalid = true; } // Still release the owned recorder; never attest this capture.
      }
      this.phase = stopping ? 'stopping' : 'aborting';
      return this.flush(op, nonce, suffix);
    }

    async flush(op, nonce, suffix) {
      try {
        await bounded(() => this.stopOwned());
        check(this.live());
        if (op === 'stop') { check(!this.invalid); this.clock(); }
        this.phase = 'done';
        this.finalNonce = nonce;
        this.finalOp = op;
        return this.finalReceipt = `h2l1:${nonce}:${op}${suffix}`;
      } catch { this.phase = 'failed'; throw unavailable(); }
      finally { this.detach(); }
    }

    async action(caller, args) {
      const { context, id, op, nonce, raw } = args;
      check(this.token === context && this.live() && caller.context() === this.ctx);
      if (this.phase === 'ready' && op === 'start' && caller === this.tab) return this.start(args);
      check(id === this.id);
      if (op === 'step') { check(raw === undefined); return this.step(nonce); }
      if (op === 'start') {
        check(this.phase === 'active' && !this.invalid && nonce === this.startNonce && raw === this.raw);
        return this.startReceipt;
      }
      if (this.phase === 'done' && op === this.finalOp && nonce === this.finalNonce) return this.finalReceipt;
      check(op === 'stop' || op === 'abort');
      return this.finish(args);
    }
  }

  try {
    const ctx = page.context();
    if (!Object.hasOwn(ctx, key)) {
      const capture = new Capture(ctx);
      Object.defineProperty(ctx, key, { value: capture });
      try { capture.watch(); }
      catch { capture.invalid = true; capture.detach(); throw unavailable(); }
    }
    return await ctx[key].discover(page);
  } catch { throw unavailable(); }
}
