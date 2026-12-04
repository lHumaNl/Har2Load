import assert from 'node:assert/strict';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { catalog, connectUpstream, discover } from '../validation/record_browser/legacy_adapter/mcp-protocol.mjs';
import { CaptureAdapter } from '../validation/record_browser/legacy_adapter/mcp-server.mjs';

// Synthetic pinned-shape catalog; deliberately includes fields/tools that must never escape.
const shapes = {
  navigate: 'url!', navigate_back: '', snapshot: 'target filename depth boxes',
  click: 'element target! doubleClick button modifiers', hover: 'target! element',
  type: 'element target! text! submit slowly', select_option: 'target! element values!',
  handle_dialog: 'accept! promptText', press_key: 'key!', tabs: 'action! index isolatedContext url',
  take_screenshot: 'element target type filename fullPage scale!',
  mouse_click_xy: 'x! y! button clickCount delay', mouse_move_xy: 'x! y!',
  mouse_down: 'button', mouse_up: 'button', mouse_drag_xy: 'startX! startY! endX! endY!',
  mouse_wheel: 'deltaX! deltaY!', run_code_unsafe: 'code filename', close: '',
};
const numbers = 'x y startX startY endX endY deltaX deltaY delay depth index clickCount'.split(' ');
const booleans = 'doubleClick accept submit slowly boxes fullPage'.split(' ');
const toolName = key => `browser_${key}`;
const tools = () => Object.entries(shapes).map(([name, shape]) => syntheticTool(name, shape));
const text = { content: [{ type: 'text', text: 'synthetic snapshot' }] };
const image = { content: [{ type: 'image', data: 'AA==', mimeType: 'image/png' }] };

function syntheticTool(name, shape) {
  const keys = shape.split(' ').filter(Boolean);
  const properties = Object.fromEntries(keys.map(raw => {
    const key = raw.replace('!', '');
    if (key === 'scale') return [key, { type: 'string', default: 'css' }];
    if (['modifiers', 'values'].includes(key)) return [key, { type: 'array', items: { type: 'string' } }];
    return [key, { type: numbers.includes(key) ? 'number' : booleans.includes(key) ? 'boolean' : 'string' }];
  }));
  const required = keys.filter(v => v.endsWith('!')).map(v => v.slice(0, -1));
  return { name: toolName(name), description: 'fixture', inputSchema: { properties, required } };
}

function harness(t, hooks = {}) {
  const browsers = [], recorders = [], bindings = [];
  const runtime = { privateRoot: join(process.cwd(), 'fixture-only'), annotate() {},
    startBrowser: async () => { const b = { close: t.mock.fn(async () => {}) }; browsers.push(b); return b; } };
  const start = async ({ browser, directory, annotate }) => {
    assert.equal(browser, browsers.at(-1)); assert.equal(annotate, runtime.annotate);
    const r = { directory, context: {}, step: t.mock.fn(async () => {}), abort: t.mock.fn(async () => {}),
      finish: t.mock.fn(async () => ({ status: 'recorded', entry_count: 7 })), ...hooks.recorder };
    recorders.push(r); return r;
  };
  const connect = async (getter, outputDir) => {
    const close = t.mock.fn(async () => {});
    const binding = { getter, outputDir, close };
    const callTool = t.mock.fn(async (...args) => {
      binding.context ??= await getter();
      return hooks.ui ? hooks.ui(...args) : text;
    });
    bindings.push(Object.assign(binding, { callTool }));
    await hooks.connect?.();
    return { close, callTool };
  };
  const a = new CaptureAdapter({ runtime, tools: catalog(tools()), start, connect });
  t.after(() => a.close());
  return { a, runtime, browsers, recorders, bindings, call: (name, args = {}) => a.call(name, args) };
}

function data(result) {
  assert.notEqual(result.isError, true, JSON.stringify(result));
  return result.structuredContent;
}

function failure(result, code) {
  assert.equal(result.isError, true);
  assert.equal(result.structuredContent.code, code);
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);
}

async function opened(f) {
  const start = data(await f.call('capture_start'));
  data(await f.call('capture_step', { session: start.session, label: '01 Open' }));
  return start;
}

test('catalog is static without a browser, with a closed schema and a private token on every owned call', t => {
  const f = harness(t);
  const view = new Map(f.a.list().map(tool => [tool.name, tool.inputSchema]));
  assert.equal(f.browsers.length, 0); assert.equal(f.bindings.length, 0);
  for (const [name, schema] of view) {
    assert.equal(schema.additionalProperties, false);
    assert.equal(schema.required.includes('session'), name !== 'capture_start');
    assert.ok(!['filename', 'isolatedContext'].some(k => k in schema.properties));
  }
  assert.ok(!view.has('browser_close')); assert.ok(!view.has('browser_run_code_unsafe'));
  assert.deepEqual(view.get('browser_tabs').properties.action.enum, ['list', 'select']);
  assert.deepEqual(view.get('browser_take_screenshot').required, ['session']);
  assert.throws(() => catalog([]), /Incomplete/);
});

test('one recorder, token and fresh getter-bound connection per capture; vision results keep images', async t => {
  const f = harness(t, { ui: async () => image });
  const first = await opened(f), { session, directory } = first;
  assert.equal(dirname(directory), f.runtime.privateRoot); assert.ok(!directory.includes(session));
  assert.equal(f.bindings.length, 0);
  assert.deepEqual(await f.call('browser_take_screenshot', { session }), image);
  const [binding] = f.bindings;
  assert.equal(binding.outputDir, join(directory, 'playwright-ui'));
  assert.equal(binding.context, f.recorders[0].context);
  assert.deepEqual(binding.callTool.mock.calls[0].arguments[0], { name: 'browser_take_screenshot', arguments: {} });
  assert.equal(data(await f.call('capture_finish', { session })).summary.entry_count, 7);
  await assert.rejects(binding.getter());
  const next = await opened(f);
  assert.notEqual(next.session, session); assert.notEqual(next.directory, directory);
  failure(await f.call('browser_snapshot', { session }), 'INVALID_SESSION');
  await f.call('browser_snapshot', { session: next.session });
  assert.notEqual(f.bindings[1].context, binding.context);
  assert.equal(binding.close.mock.callCount(), 1); assert.equal(f.browsers[0].close.mock.callCount(), 1);
});

test('wrong tokens, unopened steps, unknown tools and unsafe fields fail without invoking upstream', async t => {
  const f = harness(t);
  failure(await f.call('capture_start', { directory: 'elsewhere' }), 'INVALID_ARGUMENTS');
  const { session } = data(await f.call('capture_start'));
  failure(await f.call('capture_start'), 'CAPTURE_BUSY');
  failure(await f.call('browser_snapshot', { session }), 'STEP_REQUIRED');
  for (const name of ['capture_abort', 'capture_finish', 'capture_step', 'browser_snapshot']) {
    const args = name === 'capture_step' ? { label: 'step' } : {};
    failure(await f.call(name, args), 'INVALID_ARGUMENTS');
    const denied = await f.call(name, { ...args, session: 'wrong' });
    failure(denied, 'INVALID_SESSION'); assert.deepEqual(Object.keys(denied.structuredContent), ['code']);
  }
  data(await f.call('capture_step', { session, label: 'Open' }));
  for (const [name, extra] of unsafeRequests()) {
    failure(await f.call(name, { session, ...extra }), f.a.tools.has(name) ? 'INVALID_ARGUMENTS' : 'UNKNOWN_TOOL');
  }
  assert.equal(f.bindings.length, 0);
});

function unsafeRequests() {
  return [
    ['browser_evaluate', {}], ['browser_run_code_unsafe', {}], ['browser_file_upload', {}], ['browser_close', {}],
    ['browser_drop', {}], ['browser_install', {}], ['browser_snapshot', { filename: 'elsewhere' }],
    ['browser_take_screenshot', { filename: '../canary' }], ['browser_press_key', { key: 'Control+v' }],
    ['browser_take_screenshot', { fullPage: true }], ['browser_take_screenshot', { target: 'e1' }],
    ['browser_take_screenshot', { scale: 'device' }], ['browser_select_option', { target: 'e1', values: Array(257).fill('a') }],
    ['browser_tabs', { action: 'new' }], ['browser_tabs', { action: 'select', index: 0, isolatedContext: 'other' }],
    ['browser_click', { target: 'css=div' }], ['browser_mouse_click_xy', { x: 1, y: 1, delay: -1 }],
    ['browser_navigate', { url: 'file:///denied' }], ['browser_navigate', { url: 'javascript:void 0' }],
    ['browser_navigate', { url: 'https://user:pass@fixture.invalid/' }],
    ['browser_snapshot', { _meta: { cwd: 'elsewhere' } }], ['browser_snapshot', JSON.parse('{"__proto__":{}}')],
    ['capture_step', { label: 'bad\nlabel' }], ['browser_type', { target: 'e1', text: 'x'.repeat(65536) }],
  ];
}

test('server-side serialization covers UI, label rotation, terminal operations and stale queued calls', async t => {
  let release, entered;
  const running = new Promise(resolve => { entered = resolve; });
  const f = harness(t, { ui: () => { entered(); return new Promise(resolve => { release = () => resolve(text); }); } });
  const { session } = await opened(f);
  const ui = f.call('browser_click', { session, target: 'f1e4' });
  await running;
  const step = f.call('capture_step', { session, label: '02' });
  const end = f.call('capture_finish', { session });
  const late = f.call('browser_mouse_click_xy', { session, x: 1, y: 2 });
  assert.equal(f.recorders[0].step.mock.callCount(), 1);
  assert.equal(f.recorders[0].finish.mock.callCount(), 0);
  release(); await ui; data(await step); data(await end);
  failure(await late, 'INVALID_SESSION'); assert.equal(f.bindings[0].callTool.mock.callCount(), 1);
});

test('disconnect cancels in-flight UI, rejects the queue and aborts without finishing', async t => {
  let entered;
  const running = new Promise(resolve => { entered = resolve; });
  const f = harness(t, { ui: (_, __, { signal }) => new Promise((ok, reject) => {
    signal.addEventListener('abort', () => reject(Error('private secret')), { once: true }); entered();
  }) });
  const { session } = await opened(f);
  const ui = f.call('browser_snapshot', { session }); await running;
  const end = f.call('capture_finish', { session });
  await Promise.all([f.a.close(), f.a.close()]);
  failure(await ui, 'UI_DISCONNECTED'); failure(await end, 'CANCELLED');
  assert.equal(f.recorders[0].abort.mock.callCount(), 1); assert.equal(f.recorders[0].finish.mock.callCount(), 0);
  assert.equal(f.browsers[0].close.mock.callCount(), 1);
  failure(await f.call('capture_start'), 'CANCELLED');
});

test('upstream tool and terminal errors never echo raw error messages', async t => {
  const secret = 'fixture-sensitive-detail';
  const f = harness(t, { ui: async () => ({ isError: true, content: [{ type: 'text', text: secret }] }),
    recorder: { finish: async () => { throw Error(secret); } } });
  const { session, directory } = await opened(f);
  const ui = await f.call('browser_snapshot', { session });
  const end = await f.call('capture_finish', { session });
  failure(ui, 'UI_ACTION_FAILED'); failure(end, 'FINISH_FAILED');
  assert.equal(end.structuredContent.directory, directory);
  assert.ok(!JSON.stringify([ui, end]).includes(secret));
  assert.equal(f.browsers[0].close.mock.callCount(), 1);
  const next = await opened(f);
  assert.deepEqual(data(await f.call('capture_abort', { session: next.session })),
    { status: 'aborted', directory: next.directory });
});

test('official protocol bridge config: list-only getter cannot bind, active getter passes exact context', async t => {
  const runtime = { createConnection: t.mock.fn(async () => ({ connect: async () => {} })) };
  const sdk = { InMemoryTransport: { createLinkedPair: () => [{}, {}] },
    Client: class { async connect() {} async listTools() { return { tools: tools() }; } async close() {} } };
  const view = await discover(sdk, runtime);
  assert.ok(view.has('browser_snapshot'));
  const [listConfig, denied] = runtime.createConnection.mock.calls[0].arguments;
  assert.equal(listConfig.outputDir, undefined); await assert.rejects(denied());
  const context = {}, output = join(process.cwd(), 'fixture', 'playwright-ui');
  await connectUpstream(sdk, runtime, async () => context, output);
  const [config, getter] = runtime.createConnection.mock.calls[1].arguments;
  assert.equal(await getter(), context); assert.equal(config.browser.isolated, false);
  assert.equal(config.outputDir, output); assert.equal(config.webmcp, false); assert.equal(config.saveSession, false);
  assert.equal(config.allowUnrestrictedFileAccess, false); assert.equal(config.console.level, 'off');
});

function gate() {
  let start, release;
  const entered = new Promise(resolve => { start = resolve; });
  const blocked = new Promise(resolve => { release = resolve; });
  return { entered, release, wait: () => { start(); return blocked; } };
}

test('cancellation during connection establishment never forwards or binds a UI action', async t => {
  const g = gate(), f = harness(t, { connect: g.wait }), cancel = new AbortController();
  const { session } = await opened(f);
  const action = f.a.call('browser_click', { session, target: 'e2' }, cancel.signal);
  await g.entered; cancel.abort(); g.release();
  failure(await action, 'CANCELLED');
  assert.equal(f.bindings[0].callTool.mock.callCount(), 0);
  assert.equal(f.bindings[0].context, undefined);
  assert.deepEqual(await f.call('browser_snapshot', { session }), text);
});

test('caller cancellation during mutation reaches upstream; even a late success invalidates this attempt', async t => {
  const g = gate(), cancel = new AbortController();
  let received;
  const f = harness(t, { ui: async (_, __, { signal }) => { received = signal; await g.wait(); return text; } });
  const { session, directory } = await opened(f);
  const action = f.a.call('browser_mouse_click_xy', { session, x: 2, y: 1 }, cancel.signal);
  await g.entered; const finish = f.call('capture_finish', { session });
  cancel.abort(); assert.equal(received.aborted, true); g.release();
  const failed = await action;
  failure(failed, 'UI_OUTCOME_UNCERTAIN_DO_NOT_RETRY');
  assert.equal(failed.structuredContent.directory, directory);
  failure(await finish, 'INVALID_SESSION');
  assert.equal(f.recorders[0].abort.mock.callCount(), 1);
  assert.equal(f.browsers[0].close.mock.callCount(), 1);
});

test('disconnect during finish reaches recorder; even late publication returns only the verification directory', async t => {
  for (const published of [true, false]) {
    const g = gate();
    let received;
    const f = harness(t, { recorder: { finish: async ({ signal }) => {
      received = signal; await g.wait();
      if (!published) throw Error('private partial details');
      return { status: 'recorded' };
    } } });
    const { session, directory } = await opened(f);
    const end = f.a.call('capture_finish', { session }, new AbortController().signal);
    await g.entered; const closed = f.a.close();
    assert.ok(received.aborted); g.release();
    const reply = await end;
    failure(reply, 'TERMINAL_OUTCOME_CHECK_DIRECTORY');
    assert.deepEqual(reply.structuredContent, { code: 'TERMINAL_OUTCOME_CHECK_DIRECTORY', directory });
    await closed;
    assert.equal(f.recorders[0].abort.mock.callCount(), 0);
    assert.equal(f.browsers[0].close.mock.callCount(), 1);
  }
});

test('upstream mutation errors are not recoverable; no error detail or replay after uncertain change', async t => {
  const f = harness(t, { ui: async () => ({ ...text, isError: true }) });
  const { session } = await opened(f);
  const failed = await f.call('browser_type', { session, target: 'e1', text: 'private' });
  failure(failed, 'UI_OUTCOME_UNCERTAIN_DO_NOT_RETRY');
  failure(await f.call('browser_snapshot', { session }), 'INVALID_SESSION');
  assert.equal(f.recorders[0].abort.mock.callCount(), 1);
  assert.equal(f.recorders[0].finish.mock.callCount(), 0);
});

test('admission rejects oversized inputs immediately and caps the total number of pending requests', async t => {
  const g = gate(), f = harness(t, { ui: async () => { await g.wait(); return text; } });
  const { session } = await opened(f);
  const first = f.call('browser_snapshot', { session });
  await g.entered;
  failure(await f.call('browser_type', { session, target: 'e2', text: 'a'.repeat(65536) }), 'INVALID_ARGUMENTS');
  const queued = Array.from({ length: 15 }, () => f.call('browser_snapshot', { session }));
  failure(await f.call('browser_snapshot', { session }), 'QUEUE_FULL');
  g.release(); await Promise.all([first, ...queued]);
  assert.equal(f.bindings[0].callTool.mock.callCount(), 16);
});

test('part count, aggregate UTF-8/image data and unknown content fail as a whole; metadata is not leaked', async t => {
  const many = Array(17).fill(text.content[0]);
  const large = [{ type: 'text', text: '✓'.repeat(1024 * 1024) },
    { ...image.content[0], data: 'A'.repeat(6 * 1024 * 1024) }];
  const outputs = [many, large, [...text.content, { type: 'resource' }], [{ ...text.content[0], _meta: 'private' }]];
  const f = harness(t, { ui: async () => ({ content: outputs.shift() }) });
  const { session } = await opened(f);
  for (const code of ['UI_RESULT_TOO_LARGE', 'UI_RESULT_TOO_LARGE', 'UI_INVALID_RESULT']) {
    const failed = await f.call('browser_snapshot', { session });
    failure(failed, code); assert.equal(failed.content.length, 1);
  }
  assert.deepEqual(await f.call('browser_snapshot', { session }), text);
});
