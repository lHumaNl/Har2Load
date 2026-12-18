import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import fsPromises, { access, link, mkdir, mkdtemp, readFile, readdir, rename, rm, stat, symlink, truncate, writeFile } from 'node:fs/promises';
import { syncBuiltinESMExports } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { promisify } from 'node:util';
import { finishRecording } from '../skills/har2load-record/scripts/finish-recording.mjs';

const EPOCH = Date.UTC(2026, 0, 1);
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const readJson = async path => JSON.parse(await readFile(path));
const marker = 'private-fixture-marker';
const rejection = /^Error: Offline finalization failed; preserve the recording directory\.$/;
const nativeSeal = { mode: 'mcp_native_v2', capture_identity_policy: 'project_export_at_stop_ack_v1',
  clock_policy: 'mcp_start_stop_cli_steps_v1' };
const entry = offset => ({ startedDateTime: new Date(EPOCH + offset).toISOString(),
  request: { method: 'GET', url: `https://fixture.invalid/${marker}` },
  response: { status: 200, content: { text: marker, size: marker.length } } });
const step = (label, offset) => ({ label, at: EPOCH + offset });

async function fixture(t, rows, patch = {}) {
  const root = await mkdtemp(join(tmpdir(), 'h2l-finish-'));
  t.after(() => rm(root, { force: true, recursive: true }));
  const raw = Buffer.from(JSON.stringify({ log: { version: '1.2', entries: rows } }, null, 2));
  const state = { ...nativeSeal, context: `ctx_${'a'.repeat(32)}`, id: `rec_${'b'.repeat(32)}`, scenario: marker, status: 'closed',
    steps: [step('first', 0), step('local UI', 10), step('last', 20)], closed_at: EPOCH + 30,
    close_prepared: true, capture_sha256: digest(raw), capture_bytes: raw.length,
    pending_count: 0, failed_count: 0, request_count: rows.length, ...patch };
  const dir = join(root, state.context);
  await mkdir(dir);
  await writeFile(join(dir, 'raw.har'), raw);
  await writeFile(join(dir, 'state.json'), JSON.stringify(state));
  return { root, dir, raw, state, terminal: join(dir, 'manifest.json'), finish: () => finishRecording(dir, state) };
}

const savedEnv = new WeakMap();
function env(t, key, value) {
  if (!savedEnv.has(t)) savedEnv.set(t, new Set());
  if (!savedEnv.get(t).has(key)) {
    savedEnv.get(t).add(key);
    const before = process.env[key];
    t.after(() => { if (before === undefined) delete process.env[key]; else process.env[key] = before; });
  }
  if (value === undefined) delete process.env[key]; else process.env[key] = value;
}

async function matchesBytes(f, result) {
  assert.deepEqual(await readJson(f.terminal), result);
  assert.equal(result.directory, f.dir);
  assert.equal(result.paths.raw, join(f.dir, 'raw.har'));
  assert.deepEqual(await readFile(result.paths.raw), f.raw);
  assert.equal(result.capture_sha256, digest(f.raw));
  assert.doesNotMatch(JSON.stringify(result), /private-fixture-marker|fixture\.invalid/);
  for (const key of ['steps', 'annotated']) {
    assert.equal(result[`${key}_sha256`], digest(await readFile(result.paths[key])));
  }
}

test('no external runtime: original HAR order, local-only middle step, unchanged raw and verified retry',
  async t => {
    env(t, 'PATH', '');
    env(t, 'HAR2LOAD_CLI', '/does-not-exist/har2load');
    const f = await fixture(t, [entry(22), entry(1), entry(3)]);
    const result = await f.finish();
    assert.equal(result.status, 'recorded');
    assert.equal(result.incomplete, false);
    assert.equal(result.step_count, 3);
    assert.equal(result.mapped_step_count, 2);
    await matchesBytes(f, result);
    assert.deepEqual((await readJson(result.paths.steps)).steps,
      [{ label: 'first', entries: [1, 2] }, { label: 'last', entries: [0] }]);
    assert.deepEqual(await f.finish(), result);
  });

test('strict interiors only: unknown date, impossible date, ties, outside and conflicting comments stay untouched',
  async t => {
    const rows = [{ ...entry(22), startedDateTime: '2025-12-31T23:00:00.022-01:00' },
      entry(0), entry(-1), entry(30), entry(10), entry(1),
      { ...entry(2), startedDateTime: null }, { ...entry(3), comment: marker },
      { ...entry(4), comment: 'first' }, { ...entry(5), startedDateTime: '2026-02-31T12:30:00Z' }];
    const f = await fixture(t, rows);
    const result = await f.finish();
    await matchesBytes(f, result);
    assert.equal(result.status, 'review_required');
    assert.equal(result.incomplete, false);
    assert.equal(result.unassigned_count, 7);
    assert.deepEqual((await readJson(result.paths.steps)).steps,
      [{ label: 'first', entries: [5, 8] }, { label: 'last', entries: [0] }]);
    assert.equal((await readJson(result.paths.annotated)).log.entries[7].comment, marker);
  });

test('clock conflict, explicitly latched or visible at close/step, never produces a map', async t => {
  for (const change of [{ clock_conflict: true }, { closed_at: EPOCH + 5 }, { closed_at: EPOCH + 20 },
    { steps: [step('first', 0), step('second', 10), step('third', 10)] },
    { steps: [step('first', 0), step('second', 20), step('third', 10)] }]) {
    const f = await fixture(t, [entry(1)], change);
    const result = await f.finish();
    assert.equal(result.status, 'review_required');
    assert.equal(result.clock_conflict, true);
    assert.equal(result.assigned_count, 0);
    assert.deepEqual(result.paths, { raw: join(f.dir, 'raw.har'), annotated: null, steps: null });
    assert.equal(result.annotated_sha256, null);
    assert.deepEqual(await f.finish(), result);
  }
});

test('pre-finish swap of same-size captures with identical request counts and timestamps fails in both directions',
  async t => {
    const row = entry(0), different = entry(0);
    different.response.content.text = marker.toUpperCase();
    const a = await fixture(t, [row]);
    const b = await fixture(t, [different], { context: `ctx_${'c'.repeat(32)}`, id: `rec_${'d'.repeat(32)}` });
    assert.equal(a.raw.length, b.raw.length);
    assert.notEqual(a.state.capture_sha256, b.state.capture_sha256);
    for (const [f, swapped] of [[a, b.raw], [b, a.raw]]) {
      await writeFile(join(f.dir, 'raw.har'), swapped);
    }
    for (const [f, swapped] of [[a, b.raw], [b, a.raw]]) {
      await assert.rejects(f.finish(), rejection);
      await assert.rejects(f.finish(), rejection);
      assert.deepEqual((await readdir(f.dir)).sort(), ['raw.har', 'state.json']);
      assert.deepEqual(await readFile(join(f.dir, 'raw.har')), swapped);
      assert.deepEqual(await readJson(join(f.dir, 'state.json')), f.state);
    }
  });

test('closed is not a seal without close intent, bounded byte count and canonical post-close digest', async t => {
  for (const [key, value] of [['close_prepared'], ['capture_sha256'], ['capture_bytes'],
    ['close_prepared', false], ['capture_sha256', 'F'.repeat(64)], ['capture_sha256', 'f'.repeat(63)],
    ['capture_bytes', 1], ['capture_bytes', -1], ['capture_bytes', 1.5], ['capture_bytes', 64 * 1024 * 1024 + 1]]) {
    const f = await fixture(t, []);
    if (value === undefined) delete f.state[key]; else f.state[key] = value;
    await writeFile(join(f.dir, 'state.json'), JSON.stringify(f.state));
    await assert.rejects(f.finish(), rejection);
    assert.deepEqual((await readdir(f.dir)).sort(), ['raw.har', 'state.json']);
    assert.deepEqual(await readFile(join(f.dir, 'raw.har')), f.raw);
  }
});

test('empty sealed capture gets a review manifest only, without invoking an annotator', async t => {
  env(t, 'HAR2LOAD_CLI', 'not-an-absolute-executable');
  const f = await fixture(t, []);
  const result = await f.finish();
  assert.equal(result.status, 'review_required');
  assert.equal(result.incomplete, false);
  assert.equal(result.assigned_count, 0);
  assert.equal(result.steps_sha256, null);
  assert.equal(result.body_audit_status, 'review_required');
  assert.deepEqual((await readdir(f.dir)).sort(), ['manifest.json', 'raw.har', 'state.json']);
});

test('pending, failed, count discrepancy and body gaps individually flag incompleteness',
  async t => {
    for (const key of ['pending_count', 'failed_count', 'request_count', 'body_gap_count']) {
      const gaps = key === 'body_gap_count' ? 1 : 0;
      const row = entry(1);
      if (gaps) delete row.response.content.text;
      const f = await fixture(t, [row], gaps ? {} : { [key]: key === 'request_count' ? 2 : 1 });
      const r = await f.finish();
      assert.equal(r.incomplete, true, key);
      assert.equal(r.status, 'review_required', key);
      assert.equal(r.body_gap_count, gaps);
      assert.equal(r.assigned_count, 1);
    }
  });

test('refuses non-closed or stale disk/caller state even after a successful finish', async t => {
  const f = await fixture(t, []);
  for (const status of ['ready', 'recording', 'aborted', 'unavailable']) {
    await assert.rejects(finishRecording(f.dir, { ...f.state, status }), rejection);
  }
  await assert.rejects(access(f.terminal));
  await f.finish();
  await assert.rejects(finishRecording(f.dir, { ...f.state, request_count: 1 }), rejection);
  await writeFile(join(f.dir, 'state.json'), JSON.stringify({ ...f.state, status: 'recording' }));
  await assert.rejects(f.finish(), rejection);
  assert.deepEqual(await readFile(join(f.dir, 'raw.har')), f.raw);
});

test('fresh result does not overwrite unrelated generation files or manual outputs',
  async t => {
    const f = await fixture(t, [entry(3)]);
    const stale = join(f.dir, '.finish-stale1');
    await mkdir(stale, { mode: 0o700 });
    const manual = [join(f.dir, 'steps.json'), join(f.dir, 'annotated.har'), join(stale, 'steps.json')];
    for (const file of manual) await writeFile(file, marker);
    await matchesBytes(f, await f.finish());
    for (const file of manual) assert.equal(await readFile(file, 'utf8'), marker);
  });

test('retry checks actual lexical bytes, not just parsed equality and a rewritten manifest digest', async t => {
  const f = await fixture(t, [entry(3)]);
  const m = await f.finish(), output = m.paths.annotated;
  const original = await readFile(output);
  const altered = Buffer.concat([original, Buffer.from('\r\n')]);
  // Both JSON values and the stored hash now agree with the altered copy; only
  // re-rendering from the pinned original distinguishes it from the real output.
  await writeFile(output, altered);
  await writeFile(f.terminal, JSON.stringify({ ...m, annotated_sha256: digest(altered) }));
  await assert.rejects(f.finish(), rejection);
  assert.deepEqual(await readFile(output), altered);
  assert.deepEqual(await readFile(join(f.dir, 'raw.har')), f.raw);
});

test('duplicate paths in a terminal manifest invalidate retry without rewriting evidence', async t => {
  const f = await fixture(t, [entry(3)]);
  const m = await f.finish(), clean = await readFile(f.terminal);
  const duplicate = Buffer.concat([Buffer.from('{"paths":{"raw":"other"},'), clean.subarray(1)]);
  assert.deepEqual(JSON.parse(duplicate), m);
  await writeFile(f.terminal, duplicate);
  await assert.rejects(f.finish(), rejection);
  assert.deepEqual(await readFile(f.terminal), duplicate);
  assert.deepEqual(await readFile(m.paths.raw), f.raw);
});

test('a mapless finish cannot audit just the last duplicate log.entries array', async t => {
  const f = await fixture(t, []);
  const raw = Buffer.from('{"log":{"entries":[{}],"entri\\u0065s":[]}}');
  Object.assign(f.state, { capture_bytes: raw.length, capture_sha256: digest(raw) });
  await writeFile(join(f.dir,'state.json'), JSON.stringify(f.state));
  await writeFile(join(f.dir,'raw.har'), raw);
  await assert.rejects(f.finish(), rejection);
  assert.deepEqual((await readdir(f.dir)).sort(), ['raw.har','state.json']);
});

test('untrusted path/identity, missing or tampered artifacts and false counts cannot pass manifest retry',
  async t => {
    const f = await fixture(t, [entry(3)]);
    const m = await f.finish();
    const manifestBytes = await readFile(f.terminal);
    for (const change of [{ id: `${m.id}x` }, { status: 'review_required' }, { entry_count: 2 },
      { paths: { ...m.paths, steps: join(f.root, 'steps.json') } }, { paths: { ...m.paths, raw: f.terminal } }]) {
      await writeFile(f.terminal, JSON.stringify({ ...m, ...change }));
      await assert.rejects(f.finish(), rejection);
    }
    await writeFile(f.terminal, manifestBytes);
    for (const path of Object.values(m.paths)) {
      const bytes = await readFile(path);
      await rm(path);
      await assert.rejects(f.finish(), rejection);
      await writeFile(path, Buffer.concat([bytes, Buffer.from('\n')]));
      await assert.rejects(f.finish(), rejection);
      await writeFile(path, bytes);
    }
    assert.deepEqual(await f.finish(), m);
  });

test('refuses symlink inputs, symlinked generations, hardlinked raw, traversal and oversized reads',
  async t => {
    const f = await fixture(t, [entry(1)]);
    const raw = join(f.dir, 'raw.har'), outside = join(f.root, 'elsewhere');
    await rename(raw, outside);
    // Windows may disallow file symlinks under the current token. Still
    // exercise the hard-link, directory-junction, traversal and size checks.
    let linked = true;
    try { await symlink(outside, raw, 'file'); }
    catch (e) { if (process.platform !== 'win32' || e.code !== 'EPERM') throw e; linked = false; }
    if (linked) { await assert.rejects(f.finish(), rejection); await rm(raw); }
    else t.diagnostic('File symlink fixture unavailable under this Windows token');
    await link(outside, raw);
    await assert.rejects(f.finish(), rejection);
    await rm(outside);
    await assert.rejects(finishRecording(`${f.dir}/../${f.state.context}`, f.state), rejection);
    const r = await f.finish();
    const stage = dirname(r.paths.steps);
    await rename(stage, outside); await symlink(outside, stage, process.platform === 'win32' ? 'junction' : 'dir');
    await assert.rejects(f.finish(), rejection);
    await rm(stage); await rename(outside, stage);
    await truncate(raw, 64 * 1024 * 1024 + 1);
    await assert.rejects(f.finish(), rejection);
  });

test('independent processes converge on one terminal generation and leave no duplicate successful outputs',
  async t => {
    const f = await fixture(t, [entry(1)]);
    const url = new URL('../skills/har2load-record/scripts/finish-recording.mjs', import.meta.url);
    const script = `import {finishRecording} from ${JSON.stringify(url.href)};
      const m = await finishRecording(process.argv[1], JSON.parse(process.argv[2]));
      process.stdout.write(JSON.stringify(m));`;
    const args = ['--input-type=module', '-e', script, f.dir, JSON.stringify(f.state)];
    const workers = Array.from({ length: 5 }, () => promisify(execFile)(process.execPath, args,
      { env: { ...process.env, PATH: '' } }));
    const manifests = (await Promise.all(workers)).map(({ stdout }) => JSON.parse(stdout));
    for (const m of manifests) assert.deepEqual(m, manifests[0]);
    await matchesBytes(f, manifests[0]);
    assert.equal((await readdir(f.dir)).filter(n => n.startsWith('.finish-')).length, 1);
  });

test('commit leaves exactly one manifest name; unexpected links block retries', async t => {
  const f = await fixture(t, [entry(1)]);
  const result = await f.finish();
  assert.deepEqual((await readdir(dirname(result.paths.steps))).sort(), ['annotated.har', 'steps.json']);
  const extra = join(f.dir, 'unexpected-link');
  await link(f.terminal, extra);
  await assert.rejects(f.finish(), rejection);
  await rm(extra);
  assert.deepEqual(await f.finish(), result);
});

test('finish and retry work without hard links, including mapless output', async t => {
  const unavailable = () => { throw Object.assign(new Error(), { code: 'ENOTSUP' }); };
  const sync = t.mock.method(fs, 'linkSync', unavailable);
  const asyncLink = t.mock.method(fsPromises, 'link', unavailable);
  try {
    syncBuiltinESMExports();
    for (const rows of [[entry(1)], []]) {
      const f = await fixture(t, rows);
      const published = await f.finish();
      assert.deepEqual(await f.finish(), published);
      assert.deepEqual(await readJson(f.terminal), published);
    }
    assert.equal(sync.mock.callCount() + asyncLink.mock.callCount(), 0);
  } finally {
    asyncLink.mock.restore();
    sync.mock.restore();
    syncBuiltinESMExports();
  }
});

function interceptManifest(t, f, write) {
  const open = fs.openSync, original = fs.writeFileSync;
  const target = join(fs.realpathSync.native(f.dir), 'manifest.json');
  let manifest;
  t.mock.method(fs, 'openSync', (path, flags, ...rest) => {
    const fd = open(path, flags, ...rest);
    if ((path === target || path === f.terminal) && flags === 'wx') manifest = fd;
    return fd;
  });
  return t.mock.method(fs, 'writeFileSync', (fd, bytes, ...rest) => {
    if (fd !== manifest) return original(fd, bytes, ...rest);
    manifest = undefined;
    return write(data => original(fd, data, ...rest), bytes);
  });
}

test('a lost write acknowledgement preserves the published stage for a verified retry', async t => {
  const f = await fixture(t, [entry(1)]);
  interceptManifest(t, f, (write, bytes) => {
    write(bytes);
    throw Object.assign(new Error('lost acknowledgement'), { code: 'EIO' });
  });
  await assert.rejects(f.finish(), rejection);
  const published = await readJson(f.terminal);
  const before = await stat(f.terminal, { bigint: true });
  assert.equal(before.nlink, 1n);
  await matchesBytes(f, published);
  assert.deepEqual(await f.finish(), published);
  assert.equal((await stat(f.terminal, { bigint: true })).ino, before.ino);
});

test('partial and same-size damaged writes cannot report success or be overwritten on retry', async t => {
  for (const partial of [true, false]) {
    const f = await fixture(t, [entry(1)]);
    let damaged;
    const simulated = interceptManifest(t, f, (write, bytes) => {
      damaged = partial ? bytes.subarray(0, -1) : Buffer.alloc(bytes.length, 32);
      write(damaged);
      if (partial) throw Object.assign(new Error('interrupted'), { code: 'ENOSPC' });
    });
    await assert.rejects(f.finish(), rejection);
    simulated.mock.restore();
    assert.ok(damaged);
    await assert.rejects(f.finish(), rejection);
    assert.deepEqual(await readFile(f.terminal), damaged);
    assert.deepEqual(await readFile(join(f.dir, 'raw.har')), f.raw);
    assert.equal((await readdir(f.dir)).filter(n => n.startsWith('.finish-')).length, 1);
  }
});

test('a different existing manifest is never replaced, even on retry', async t => {
  const f = await fixture(t, [entry(1)]);
  const manual = Buffer.from('{"manual":true}\n');
  await writeFile(f.terminal,manual,{flag:'wx'});
  const before = await stat(f.terminal,{bigint:true});
  for (let attempt=0;attempt<2;attempt++) {
    await assert.rejects(f.finish(),rejection);
    assert.deepEqual(await readFile(f.terminal),manual);
    assert.equal((await stat(f.terminal,{bigint:true})).ino,before.ino);
    assert.deepEqual((await readdir(f.dir)).sort(),['manifest.json','raw.har','state.json']);
  }
});

test('ordinary folder uses its standard creation permissions', { skip: process.platform === 'win32' }, async t => {
  const f = await fixture(t, [entry(1)]);
  const result = await f.finish();
  assert.equal(result.capture_identity_policy, nativeSeal.capture_identity_policy);
  assert.equal(result.clock_policy, nativeSeal.clock_policy);
  const control = join(f.dir, 'control');
  await mkdir(control);
  await writeFile(join(control, 'ordinary'), marker);
  const mode = async path => (await stat(path)).mode & 0o777;
  assert.equal(await mode(dirname(result.paths.steps)), await mode(control));
  for (const path of [result.paths.steps, result.paths.annotated, f.terminal])
    assert.equal(await mode(path), await mode(join(control, 'ordinary')));
});

test('project retry verifies the exact manifest from a native finish', async t => {
  const f = await fixture(t, []);
  const manifest = { id: f.state.id, context: f.state.context, directory: f.dir, status: 'review_required',
    incomplete: false, clock_conflict: false, assignment_policy: 'request_start_interval_display_v1',
    pending_count: 0, failed_count: 0, request_count: 0, entry_count: 0, step_count: 3, mapped_step_count: 0,
    assigned_count: 0, unassigned_count: 0, body_audit_status: 'review_required', body_gap_count: 0,
    state_sha256: digest(await readFile(join(f.dir, 'state.json'))), capture_sha256: digest(f.raw),
    capture_bytes: f.raw.length, steps_sha256: null, capture_identity_policy: nativeSeal.capture_identity_policy,
    clock_policy: nativeSeal.clock_policy,
    paths: { raw: join(f.dir, 'raw.har'), steps: null, annotated: null }, annotated_sha256: null };
  const original = Buffer.from(`${JSON.stringify(manifest)}\n`);
  await writeFile(f.terminal, original);
  assert.deepEqual(await f.finish(), manifest);
  assert.deepEqual(await readFile(f.terminal), original);
});

test('project finish rejects a non-native or unknown-policy journal before staging', async t => {
  for (const patch of [{ mode: 'other' }, { capture_identity_policy: 'unknown' }, { mode: undefined },
    {mode:'mcp_native_v1',clock_policy:'mcp_observed_boundaries_v1'},
    {capture_identity_policy:'private_export_at_stop_ack_v1'}, {clock_policy:undefined}]) {
    const f = await fixture(t, [], patch);
    await assert.rejects(finishRecording(f.dir, await readJson(join(f.dir, 'state.json'))), rejection);
    assert.deepEqual((await readdir(f.dir)).sort(), ['raw.har', 'state.json']);
  }
});

test('project finish rejects aliased directories and hardlinked derived artifacts', async t => {
  const f = await fixture(t, [entry(1)]);
  const alias = join(f.root, 'alias');
  await symlink(f.dir, alias, process.platform === 'win32' ? 'junction' : 'dir');
  await assert.rejects(finishRecording(alias, f.state), rejection);
  const m = await f.finish();
  await link(m.paths.annotated, join(f.root, 'extra'));
  await assert.rejects(f.finish(), rejection);
  assert.deepEqual(await readJson(f.terminal), m);
});

test('interrupted project commit accepts only its staging alias, including mapless output', async t => {
  for (const rows of [[entry(1)], []]) {
    const f = await fixture(t, rows);
    const m = await f.finish();
    const stage = m.paths.steps ? dirname(m.paths.steps) : join(f.dir, '.finish-old001');
    if (!m.paths.steps) await mkdir(stage);
    const pending = join(stage, 'manifest.json');
    await link(f.terminal, pending);
    assert.deepEqual(await f.finish(), m);
    const outside = join(f.root, 'outside-stage');
    await rename(stage, outside);
    await symlink(outside, stage, 'junction');
    await assert.rejects(f.finish(), rejection);
    await rm(stage);
    await rename(outside, stage);
    await rename(pending, join(f.dir, 'unexpected-link'));
    await assert.rejects(f.finish(), rejection);
  }
});

test('sidecar over 1 MiB fails without dropping steps or creating a terminal manifest', async t => {
  const count = 2048;
  const steps = Array.from({ length: count }, (_, i) => step(`${i}${'✓'.repeat(250)}`, i * 2));
  const rows = steps.map((_, i) => entry(i * 2 + 1));
  const f = await fixture(t, rows, { steps, closed_at: EPOCH + count * 2 });
  await assert.rejects(f.finish(), rejection);
  assert.deepEqual((await readdir(f.dir)).sort(), ['raw.har', 'state.json']);
  assert.deepEqual(await readFile(join(f.dir, 'raw.har')), f.raw);
});
