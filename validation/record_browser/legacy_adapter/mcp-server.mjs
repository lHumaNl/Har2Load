import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { CaptureError, boundedResult, connectUpstream, discover, frontServer, result, validateArgs } from './mcp-protocol.mjs';
import { startSession } from '../../../skills/har2load-record/scripts/session.mjs';

const UI_DIRECTORY = 'playwright-ui';
const SHUTDOWN_LIMIT_MS = 15_000;
const MAX_OUTSTANDING = 16;
const UNCERTAIN = 'UI_OUTCOME_UNCERTAIN_DO_NOT_RETRY';

function assertLive(signal) {
  if (signal.aborted) throw new CaptureError('CANCELLED');
}

function errorResult(error) {
  const code = error instanceof CaptureError ? error.message : 'CAPTURE_FAILED';
  const directory = error instanceof CaptureError && error.directory;
  return result(directory ? { code, directory } : { code }, true);
}

function observation(name, args) {
  return ['browser_snapshot', 'browser_take_screenshot'].includes(name) || (name === 'browser_tabs' && args.action === 'list');
}

// Each adapter has one queue. Check ownership INSIDE the queue, not at arrival.
export class CaptureAdapter {
  #active;
  #queue = Promise.resolve();
  #closing;
  #outstanding = 0;
  #stop = new AbortController();

  constructor({ runtime, tools, connect, start = startSession }) {
    this.runtime = runtime;
    this.tools = tools;
    this.connect = connect;
    this.start = start;
  }

  list() { return [...this.tools.values()]; }

  #enqueue(operation) {
    const pending = this.#queue.then(operation);
    this.#queue = pending.catch(() => {});
    return pending;
  }

  async call(name, args, requestSignal) {
    try {
      if (this.#outstanding >= MAX_OUTSTANDING) throw new CaptureError('QUEUE_FULL');
      const signal = requestSignal ? AbortSignal.any([this.#stop.signal, requestSignal]) : this.#stop.signal;
      assertLive(signal);
      const tool = this.tools.get(name);
      if (!tool) throw new CaptureError('UNKNOWN_TOOL');
      validateArgs(tool, args);
      const input = structuredClone(args);
      this.#outstanding++;
      try { return await this.#enqueue(() => this.#dispatch(name, input, signal)); }
      finally { this.#outstanding--; }
    } catch (error) { return errorResult(error); }
  }

  async #dispatch(name, args, signal) {
    assertLive(signal);
    if (name === 'capture_start') return this.#begin(signal);
    const active = this.#active;
    if (!active || active.token !== args.session) throw new CaptureError('INVALID_SESSION');
    if (name === 'capture_abort') return this.#end(active, false, signal);
    if (name === 'capture_finish') return this.#end(active, true, signal);
    if (name === 'capture_step') return this.#step(active, args.label, signal);
    if (!active.open) throw new CaptureError('STEP_REQUIRED');
    const { session, ...forward } = args;
    return this.#ui(active, name, forward, signal);
  }

  async #begin(signal) {
    if (this.#active) throw new CaptureError('CAPTURE_BUSY');
    const directory = join(this.runtime.privateRoot, `capture-${randomUUID()}`);
    const active = { token: randomUUID(), directory, open: false };
    try {
      active.browser = await this.runtime.startBrowser();
      assertLive(signal);
      active.recorder = await this.start({ browser: active.browser, directory, annotate: this.runtime.annotate });
      assertLive(signal);
      this.#active = active;
      return result({ status: 'started', session: active.token, directory });
    } catch (error) {
      await this.#discard(active);
      if (error instanceof CaptureError) throw error;
      throw new CaptureError('START_FAILED', directory);
    }
  }

  async #step(active, label, signal) {
    active.open = false;
    try {
      await active.recorder.step(label);
      assertLive(signal);
      active.open = true;
      return result({ status: 'step_open' });
    } catch {
      await this.#discard(active);
      throw new CaptureError('STEP_FAILED', active.directory);
    }
  }

  async #bind(active) {
    const getter = async () => {
      if (!active.open || active !== this.#active || this.#stop.signal.aborted) throw new CaptureError('STEP_REQUIRED');
      return active.recorder.context;
    };
    try {
      active.client ??= await this.connect(getter, join(active.directory, UI_DIRECTORY));
    } catch {
      await this.#discard(active);
      throw new CaptureError('UI_DISCONNECTED', active.directory);
    }
  }

  async #ui(active, name, args, signal) {
    await this.#bind(active);
    assertLive(signal); // No UI action has been forwarded yet.
    const readOnly = observation(name, args);
    try {
      const response = await active.client.callTool({ name, arguments: args }, undefined, { signal });
      assertLive(signal); // A cancelled SDK call can still resolve successfully.
      return boundedResult(response);
    } catch (error) {
      if (readOnly && !signal.aborted && error instanceof CaptureError) throw error;
      // Discard when the native action may have taken effect, including upstream isError replies.
      await this.#discard(active);
      throw new CaptureError(readOnly ? 'UI_DISCONNECTED' : UNCERTAIN, active.directory);
    }
  }

  async #end(active, finish, signal) {
    active.open = false;
    const { directory, recorder } = active;
    let summary;
    try {
      summary = finish ? await recorder.finish({ signal }) : await recorder.abort();
    } catch {
      if (signal.aborted) throw new CaptureError('TERMINAL_OUTCOME_CHECK_DIRECTORY', directory);
      throw new CaptureError(finish ? 'FINISH_FAILED' : 'ABORT_FAILED', directory);
    } finally {
      await this.#release(active);
    }
    // The publication boundary may have passed. Never erase/retry a committed finish.
    if (signal.aborted) throw new CaptureError('TERMINAL_OUTCOME_CHECK_DIRECTORY', directory);
    return finish ? result({ status: summary.status, directory, summary }) : result({ status: 'aborted', directory });
  }

  async #release(active) {
    this.#active = undefined;
    try {
      await active.client?.close();
    } finally {
      // A failed browser close leaves its ownership uncertain. Refuse new sessions.
      await active.browser?.close().catch(() => {
        this.#stop.abort();
        throw new CaptureError('CLEANUP_FAILED', active.directory);
      });
    }
  }

  async #discard(active) {
    active.open = false;
    try {
      await active.recorder?.abort();
    } catch {
      // Aborted captures can be incomplete. Never finalize or retry them.
    } finally {
      await this.#release(active);
    }
  }

  close() {
    this.#stop.abort();
    return this.#closing ??= this.#enqueue(async () => {
      if (this.#active) await this.#discard(this.#active);
    });
  }
}

function installShutdown(server, adapter) {
  let closing;
  const finish = async () => {
    const timer = setTimeout(() => process.exit(1), SHUTDOWN_LIMIT_MS).unref();
    try { await adapter.close(); await server.close(); }
    catch { process.exitCode = 1; }
    finally { clearTimeout(timer); }
  };
  const close = () => { closing ??= finish(); };
  for (const event of ['end', 'close', 'error']) process.stdin.once(event, close);
  process.stdout.once('error', close);
  for (const event of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.once(event, close);
}

async function main() {
  // This is a dedicated stdio child; upstream debug namespaces can log full requests.
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  process.umask(0o077);
  const { loadRuntime, loadSdk } = await import('./mcp-runtime.mjs');
  const [runtime, sdk] = await Promise.all([loadRuntime(), loadSdk()]);
  const tools = await discover(sdk, runtime);
  const connect = (getter, outputDir) => connectUpstream(sdk, runtime, getter, outputDir);
  const adapter = new CaptureAdapter({ runtime, tools, connect });
  const server = frontServer(sdk, adapter);
  installShutdown(server, adapter);
  await server.connect(new sdk.StdioServerTransport());
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Recorder MCP startup failed. Check the private runtime configuration.\n');
    process.exitCode = 1;
  });
}
