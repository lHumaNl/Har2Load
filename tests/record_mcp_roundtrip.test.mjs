import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { runInNewContext } from 'node:vm';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
const run = promisify(execFile);
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const json = async path => JSON.parse(await readFile(path));

// Model only the browser boundary: native HAR rows open on request, acquire
// their body on completion, and reach disk only when the native exporter stops.
function browser(dir, name, clock) {
  const entries = [];
  let destination, exported;
  const context = new EventEmitter();
  const browser = Object.assign(new EventEmitter(), { isConnected: () => true });
  const page = Object.assign(new EventEmitter(), {
    context: () => context, url: () => 'about:blank', isClosed: () => false,
    frames: () => [{}], requests: async () => [], workers: () => [], evaluate: async () => true,
  });
  Object.assign(context, { pages: () => [page], browser: () => browser, serviceWorkers: () => [],
    tracing: {
      async startHar(path, options) {
        assert.equal(destination, undefined, 'retry started a second exporter');
        assert.equal(dirname(path), dir);
        assert.deepEqual({ ...options }, { mode: 'full', content: 'embed' });
        destination = path;
      },
      async stopHar() {
        exported = Buffer.from(JSON.stringify({ log: { version: '1.2', entries } }));
        await writeFile(destination, exported, { flag: 'wx', mode: 0o600 });
      },
    } });
  return {
    async invoke(filename, sha256) {
      const source = await readFile(filename);
      if (sha256 !== undefined) assert.equal(digest(source), sha256);
      const fn = runInNewContext(`(${source})`, { crypto: { randomUUID }, Date: { now: clock },
        setTimeout, clearTimeout }, { filename });
      return fn(page);
    },
    request(key) {
      assert.ok(destination && !exported);
      const entry = { startedDateTime: new Date(clock()).toISOString(),
        request: { method: 'GET', url: `https://${name}.invalid/${key}` }, response: { status: 200 } };
      entries.push(entry);
      context.emit('request', entry);
      return () => {
        const text = `${name}-${key}`;
        entry.response.content = { size: Buffer.byteLength(text), text };
        context.emit('requestfinished', entry);
      };
    },
    bytes: () => exported,
  };
}

test('two native MCP sessions publish independently, recover retries and reject a swapped raw capture', async t => {
  const parent = resolve('workspaces');
  await mkdir(parent, { recursive: true, mode: 0o700 });
  const cwd = await realpath(await mkdtemp(join(parent, 'record-mcp-roundtrip-')));
  t.after(() => rm(cwd, { force: true, recursive: true }));
  const env = { ...process.env, TEMP: cwd, TMP: cwd, TMPDIR: cwd };
  delete env.HAR2LOAD_RECORD_HOME;
  let now = Date.UTC(2026, 0, 1);
  // Both CLI and action realms see the same scripted wall clock. No sleeps
  // or assumptions about how long it takes to spawn the next CLI process.
  const cli = (...args) => run(process.execPath, [
    '--import', `data:text/javascript,${encodeURIComponent(`Date.now = () => ${now}`)}`, bin, ...args,
  ], { cwd, env });
  const ok = async (...args) => JSON.parse((await cli(...args)).stdout);
  const refused = async (...args) => assert.rejects(cli(...args), error =>
    error.code === 2 && typeof JSON.parse(error.stdout).error === 'string');
  const bootstrap = (await cli('bootstrap-path')).stdout.trimEnd();
  assert.ok(isAbsolute(bootstrap));

  const sessions = [];
  for (const name of ['east', 'west']) {
    const dir = join(cwd, `${name} recording`);
    const mock = browser(dir, name, () => now);
    const context = await mock.invoke(bootstrap);
    const first = await ok('start', '--context', context, '--output-dir', dir, name, '--step', `${name} open`);
    assert.equal(first.status, 'awaiting_start');
    assert.equal(first.context, context);
    const action = ({ mcp_action: a }) => {
      assert.equal(a.tool, 'browser_run_code_unsafe');
      assert.equal(dirname(a.filename), dir);
      return mock.invoke(a.filename, a.sha256);
    };
    sessions.push({ name, dir, mock, context, first, action, id: first.id, args: ['--id', first.id] });
  }
  const [a, b] = sessions;
  assert.notEqual(a.id, b.id);
  assert.notEqual(a.context, b.context);
  await assert.rejects(b.mock.invoke(a.first.mcp_action.filename), /CAPTURE_UNAVAILABLE/);
  now++;
  const startA = await a.action(a.first);
  await refused('ack', ...b.args, '--receipt', startA);
  for (const s of sessions) {
    const receipt = s.startReceipt = await s.action(s.first);
    if (s === a) assert.equal(receipt, startA);
    assert.equal((await ok('ack', ...s.args, '--receipt', receipt)).status, 'recording');
    now++;
    s.mock.request('document')();
  }

  for (const s of sessions) {
    now++;
    const next = await ok('step', ...s.args, `${s.name} submit`);
    assert.equal(next.status, 'awaiting_step');
    if (s === a) {
      await refused('ack', ...s.args, '--receipt', s.startReceipt);
      await refused('prepare-close', ...s.args);
    }
    // Background requests either side of the MCP mark distinguish its clock
    // from both the CLI ticket time and the later CLI acknowledgement time.
    now++;
    const completeLate = s.mock.request('late-body');
    now++;
    const receipt = s.stepReceipt = await s.action(next);
    assert.match(receipt, new RegExp(`^h2l1:[0-9a-f]{32}:step:${now}$`));
    now++;
    s.mock.request('background')();
    now++;
    if (s === a) assert.equal(await s.action(next), receipt, 'retry must not move the boundary');
    const ack = await ok('ack', ...s.args, '--receipt', receipt);
    assert.equal(ack.status, 'recording');
    assert.equal(ack.step_number, 2);
    if (s === a) assert.deepEqual(await ok('ack', ...s.args, '--receipt', receipt), ack);
    now++;
    s.mock.request('result')();
    completeLate(); // Step 1 body delivered after the acknowledged step 2 UI action.
    s.mock.request('summary')();
  }
  for (const s of [b, a]) {
    now++;
    const stop = await ok('prepare-close', ...s.args);
    assert.equal(stop.status, 'awaiting_stop');
    if (s === a) {
      await refused('ack', ...s.args, '--receipt', s.startReceipt);
      await refused('ack', ...s.args, '--receipt', s.stepReceipt);
    }
    const receipt = await s.action(stop);
    if (s === a) assert.equal(await s.action(stop), receipt);
    assert.equal((await ok('ack', ...s.args, '--receipt', receipt)).status, 'closed');
    const m = s.manifest = await ok('finish', ...s.args);
    assert.equal(m.status, 'recorded');
    assert.equal(m.id, s.id);
    assert.equal(m.context, s.context);
    assert.deepEqual([m.request_count, m.assigned_count, m.pending_count, m.body_gap_count], [5, 5, 0, 0]);
    assert.deepEqual(await json(join(s.dir, 'manifest.json')), m);
    assert.equal(m.capture_sha256, digest(s.mock.bytes()));
    assert.deepEqual(await readFile(m.paths.raw), s.mock.bytes());
    const labels = [`${s.name} open`, `${s.name} submit`];
    assert.deepEqual((await json(m.paths.steps)).steps,
      [{ label: labels[0], entries: [0, 1] }, { label: labels[1], entries: [2, 3, 4] }]);
    const expected = JSON.parse(s.mock.bytes());
    expected.log.entries.forEach((entry, i) => { entry.comment = labels[i < 2 ? 0 : 1]; });
    assert.deepEqual(await json(m.paths.annotated), expected);
  }

  assert.deepEqual(await ok('finish', ...a.args), a.manifest);
  assert.equal(a.mock.bytes().length, b.mock.bytes().length);
  assert.notEqual(a.manifest.capture_sha256, b.manifest.capture_sha256);
  await writeFile(a.manifest.paths.raw, b.mock.bytes());
  await refused('finish', ...a.args);
  assert.deepEqual(await readFile(a.manifest.paths.raw), b.mock.bytes(), 'do not repair altered evidence');
  assert.deepEqual(await json(join(a.dir, 'manifest.json')), a.manifest);
  assert.deepEqual(await ok('finish', ...b.args), b.manifest);
});
