import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { link, mkdir, mkdtemp, opendir, readFile, readdir, realpath, rename, rm, stat, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { runInNewContext } from 'node:vm';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
const run = promisify(execFile);
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const json = async path => JSON.parse(await readFile(path));

async function recoveryCli(t) {
  const cwd = await realpath(await mkdtemp(join(tmpdir(), 'record-discovery-')));
  t.after(() => rm(cwd, { force: true, recursive: true }));
  async function cli(expectedExit, ...args) {
    let response;
    try { response = await run(process.execPath, [bin, ...args], { cwd }); }
    catch (error) { response = error; }
    assert.equal(response.code ?? 0, expectedExit, response.stdout);
    return JSON.parse(response.stdout);
  }
  return { dir: join(cwd, 'capture'), cli };
}

async function sealedFixture(t, mapped) {
  const { dir, cli } = await recoveryCli(t);
  const { id } = await cli(0, 'start', '--context', `ctx_${'a'.repeat(32)}`, '--output-dir', dir, 'empty', '--step', 'open');
  // Only the post-stop disk state is under test; the ordinary roundtrip below
  // exercises the receipt protocol with a synthetic browser.
  const journal = join(dir, 'state.json'), s = await json(journal);
  const entries = mapped ? [{ startedDateTime: new Date(s.ticket.at + 1).toISOString(),
    request: { method: 'GET', url: 'https://fixture.invalid/' }, response: { status: 200, content: { size: 2, text: 'ok' } } }] : [];
  const raw = Buffer.from(JSON.stringify({ log: { version: '1.2', entries } }));
  await writeFile(join(dir, 'raw.har'), raw);
  await writeFile(journal, JSON.stringify({ ...s, steps: [{ label: 'open', at: s.ticket.at }],
    status: 'closed', close_prepared: true, closed_at: s.ticket.at + 2, ticket: null,
    capture_bytes: raw.length, capture_sha256: digest(raw), request_count: entries.length, pending_count: 0, failed_count: 0 }));
  return { dir, cli, args: ['--id', id] };
}

async function lastStage(dir) {
  // Select *after* enumeration, not by the order we created the names. The
  // legitimate name must lie beyond the former cutoff on any filesystem.
  const count = 300;
  for (let i = 0; i < count; i++) await mkdir(join(dir, `.finish-${String(i).padStart(6, '0')}`));
  let last;
  for await (const item of await opendir(dir)) if (item.name.startsWith('.finish-')) last = item.name;
  return join(dir, last, 'manifest.json');
}

async function assertVisible({ cli, args }, expected) {
  assert.equal((await cli(0, 'status', ...args)).status, expected);
  const listed = await cli(0, 'list');
  assert.deepEqual(listed.recordings.map(r => [r.id, r.status]), [[args[1], expected]]);
  assert.equal(listed.partial, undefined);
}

async function assertRefused({ cli, args }) {
  await cli(2, 'status', ...args);
  assert.deepEqual(await cli(0, 'list'), { recordings: [], partial: true, skipped_count: 1 });
  await cli(2, 'finish', ...args);
}

test('POSIX discovery verifies an interrupted mapless commit beyond unrelated entries without writing', {
  skip: process.platform === 'win32',
}, async t => {
  const f = await sealedFixture(t, false), manifest = join(f.dir, 'manifest.json');
  const before = await readdir(f.dir);
  await assertVisible(f, 'closed');
  assert.deepEqual(await readdir(f.dir), before);
  const m = await f.cli(3, 'finish', ...f.args), pending = await lastStage(f.dir);
  await link(manifest, pending);
  await assertVisible(f, 'review_required');
  assert.deepEqual(await f.cli(3, 'finish', ...f.args), m);
  assert.equal((await stat(pending)).nlink, 2, 'discovery and retry must not clean up evidence');
  await rename(pending, join(f.dir, 'unrelated'));
  await assertRefused(f);
  assert.deepEqual(await json(manifest), m);
});

test('POSIX discovery verifies an interrupted mapped commit but refuses a redirected stage', {
  skip: process.platform === 'win32',
}, async t => {
  const f = await sealedFixture(t, true);
  const m = await f.cli(0, 'finish', ...f.args), manifest = join(f.dir, 'manifest.json');
  const stage = dirname(m.paths.steps), moved = join(dirname(f.dir), 'moved-stage');
  await link(manifest, join(stage, 'manifest.json'));
  await assertVisible(f, 'recorded');
  assert.deepEqual(await f.cli(0, 'finish', ...f.args), m);
  await rename(stage, moved);
  await symlink(moved, stage, 'junction');
  await assertRefused(f);
  assert.deepEqual(await json(manifest), m);
});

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
    async invoke(source, sha256) {
      if (sha256 !== undefined) assert.equal(digest(source), sha256);
      const fn = runInNewContext(`(${source})`, { crypto: { randomUUID }, Date: { now: clock },
        setTimeout, clearTimeout });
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
    const context = await mock.invoke(await readFile(bootstrap));
    const first = await ok('start', '--context', context, '--output-dir', dir, name, '--step', `${name} open`);
    if (name === 'east') {
      const state = join(dir,'state.json');
      await writeFile(state,JSON.stringify({...await json(state),mode:'mcp_native_v1',
        clock_policy:'mcp_observed_boundaries_v1'}));
    }
    assert.equal(first.status, 'awaiting_start');
    assert.equal(first.context, context);
    const action = ({ mcp_action: a }) => {
      assert.equal(a.tool, 'browser_run_code_unsafe');
      assert.equal(a.filename, undefined);
      assert.equal(typeof a.code,'string');
      return mock.invoke(a.code, a.sha256);
    };
    sessions.push({ name, dir, mock, context, first, action, id: first.id, args: ['--id', first.id] });
  }
  const [a, b] = sessions;
  assert.notEqual(a.id, b.id);
  assert.notEqual(a.context, b.context);
  await assert.rejects(b.mock.invoke(a.first.mcp_action.code), /CAPTURE_UNAVAILABLE/);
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
    if (s === b) {
      now++;
      const completeLate = s.mock.request('late-body');
      now++;
      const step = await ok('step', ...s.args, `${s.name} submit`);
      assert.equal(step.status,'recording');
      assert.equal(step.step_number,2);
      assert.equal(step.mcp_action,undefined);
      assert.equal((await json(join(s.dir,'state.json'))).steps[1].at,now);
      now++;
      s.mock.request('background')();
      assert.deepEqual(await ok('step', ...s.args, `${s.name} submit`),step);
      now++;
      s.mock.request('result')();
      completeLate();
      s.mock.request('summary')();
      continue;
    }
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
    assert.equal(m.capture_identity_policy, 'project_export_at_stop_ack_v1');
    assert.equal(m.clock_policy,s===a ? 'mcp_observed_boundaries_v1' : 'mcp_start_stop_cli_steps_v1');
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
