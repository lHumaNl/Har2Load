import assert from 'node:assert/strict';
import { execFile, spawnSync } from 'node:child_process';
import { chmod, lstat, mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { serveContext } from '../skills/har2load-record/scripts/context-rpc.mjs';
import { findContext, findRecording, newContextDir, newRecordingId, readState, saveEndpoint, saveState } from '../skills/har2load-record/scripts/registry.mjs';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
const posix = (name, fn) => test(name, { skip: typeof process.getuid !== 'function' }, fn);
async function home(t) {
  const root = await mkdtemp(path.join(tmpdir(), 'record-cli-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}
const run = (root, ...args) => {
  const { stdout, status, stderr } = spawnSync(process.execPath, [bin, ...args], {
    env: { ...process.env, HAR2LOAD_RECORD_HOME: root }, encoding: 'utf8',
  });
  assert.equal(stderr, '');
  return { exit: status, stdout };
};
const call = (root, ...args) => {
  const { exit, stdout } = run(root, ...args);
  return { exit, data: JSON.parse(stdout) };
};
const liveCall = async (root, command) => {
  const env = { ...process.env, HAR2LOAD_RECORD_HOME: root };
  const { stdout, stderr } = await promisify(execFile)(process.execPath, [bin, command], { env });
  assert.equal(stderr, '');
  return JSON.parse(stdout);
};
async function sealed(root, scenario) {
  const { context, dir } = await newContextDir(root);
  const id = newRecordingId();
  const state = { context, id, scenario, status: 'aborted', steps: [{ at: 100, label: 'Начало' }],
    closed_at: null, request_count: 0, pending_count: 0, failed_count: 0 };
  await saveState(dir, state);
  return { state, dir };
}
test('list exposes stable recordings and last step after CLI process exits; explicit IDs only', async t => {
  const root = await home(t);
  const a = await sealed(root, 'Одинаковое имя'), b = await sealed(root, 'Одинаковое имя');
  assert.notEqual(a.state.id, b.state.id);
  const listing = call(root, 'list');
  assert.equal(listing.exit, 0);
  assert.deepEqual(listing.data.recordings.map(r => r.id).sort(), [a.state.id, b.state.id].sort());
  for (const r of listing.data.recordings) {
    assert.equal(r.step_number, 1); assert.equal(r.step_label, 'Начало'); assert.equal(r.status, 'aborted');
  }
  assert.equal(call(root, 'status', '--id', b.state.id).data.context, b.state.context);
  await newContextDir(root); // concurrent bootstrap has not published state yet
  assert.equal(call(root, 'list').data.recordings.length, 2);
  for (const args of [['step','Next'], ['finish'], ['start','X','--step','Y'],
    ['status','--id',a.state.id,'--id',b.state.id], ['navigate','--url','http://example.invalid'],
    ['start','--context','../private','X','--step','Y']]) {
    assert.equal(call(root, ...args).exit, 2);
  }
  assert.notEqual(call(root, 'finish', '--id', a.state.id).exit, 0);
});
test('Windows refuses implicit or missing homes without creating a registry', {
  skip: process.platform !== 'win32',
}, async t => {
  const root = await home(t), missing = path.join(root, 'missing registry');
  assert.deepEqual(call('', 'list').data, {recordings:[]});
  assert.equal(call(missing, 'list').exit, 2);
  assert.equal(run(missing, 'hook-path').exit, 0);
  await assert.rejects(lstat(missing), { code: 'ENOENT' });
});
posix('registry rejects cross context redirection, unsafe directories and labels', async t => {
  const root = await home(t), a = await sealed(root, 'A'), b = await sealed(root, 'B');
  assert.equal(await findRecording(root, a.state.id), a.dir);
  await writeFile(path.join(root, a.state.id), b.state.context);
  await assert.rejects(findRecording(root, a.state.id));
  await assert.rejects(saveState(a.dir, { ...a.state, context: b.state.context }));
  await assert.rejects(findContext(root, '../elsewhere'));
  const fake = 'ctx_'+'a'.repeat(32); await symlink(a.dir, path.join(root,fake));
  await assert.rejects(findContext(root,fake));
  await chmod(b.dir, 0o755); await assert.rejects(findContext(root,b.state.context));
  await assert.rejects(saveState(a.dir,{...a.state,steps:[{ at:100,label:'x\ny' }]}));
  assert.equal((await readState(a.dir)).steps[0].label,'Начало');
});
posix('hook-path is one absolute path before setup; contexts never creates a registry', async t => {
  const root = await home(t), missing = path.join(root, 'uncreated');
  const hook = fileURLToPath(new URL('../skills/har2load-record/scripts/context-hook.cjs', import.meta.url));
  // Exercise the shipped shebang and executable bit, not just `node <file>`.
  const direct = spawnSync(bin, ['hook-path'], { encoding: 'utf8',
    env: { ...process.env, HAR2LOAD_RECORD_HOME: missing } });
  assert.equal(direct.status, 0);
  assert.equal(direct.stdout, `${hook}\n`);
  assert.deepEqual(run(missing, 'hook-path'), { exit: 0, stdout: `${hook}\n` });
  assert.ok((await lstat(hook)).isFile());
  assert.deepEqual(call(missing, 'init-file'), { exit: 2, data: { error: 'UNKNOWN_COMMAND' } });
  assert.equal(call(missing, 'hook-path', 'extra').exit, 2);
  assert.deepEqual(call(missing, 'contexts'), { exit: 0, data: { contexts: [] } });
  await assert.rejects(lstat(missing), { code: 'ENOENT' });
  const unsafe = path.join(root, 'unsafe'); await mkdir(unsafe); await chmod(unsafe, 0o755);
  assert.equal(call(unsafe, 'contexts').exit, 2);
  assert.equal(call(unsafe, 'list').exit, 2);
});

async function candidate(root) {
  const { dir, context } = await newContextDir(root);
  await saveState(dir, { context, status: 'ready', id: null, scenario: null, steps: [] });
  return { dir, context };
}
async function served(t, root, status) {
  const { dir, context } = await candidate(root);
  const requests = [];
  const endpoint = await serveContext(async request => {
    requests.push(request);
    return { ok: true, state: { context, status, title: 'private-title', url: 'https://private.invalid/' } };
  });
  t.after(() => endpoint.stop());
  await saveEndpoint(dir, endpoint.path);
  return { context, requests };
}
posix('contexts probes live candidates, sorts only ready IDs, and leaves recordings to list', async t => {
  const root = await home(t);
  const ready = await Promise.all([served(t, root, 'ready'), served(t, root, 'ready')]);
  const busy = await served(t, root, 'unavailable'), recorded = await sealed(root, 'Private scenario');
  await newContextDir(root); // concurrent hook bootstrap
  await candidate(root); // stale state, no socket
  const corrupt = await candidate(root);
  await writeFile(path.join(corrupt.dir, 'state.json'), '{');
  await symlink(corrupt.dir, path.join(root, 'ctx_' + 'f'.repeat(32)));
  const contexts = ready.map(x => x.context).sort().map(context => ({ context, status: 'ready' }));
  assert.deepEqual(await liveCall(root, 'contexts'), { contexts, partial: true, skipped_count: 3 });
  for (const { context, requests } of [...ready, busy]) {
    assert.deepEqual(requests, [{ op: 'claim-status', context }]);
  }
  assert.deepEqual(call(root, 'list').data.recordings.map(r => r.id), [recorded.state.id]);
});

posix('list reports damaged attempts without discarding healthy rows or following a symlink', async t => {
  const root = await home(t), healthy = await sealed(root, 'Keep'), corrupt = await sealed(root, 'Bad');
  await writeFile(path.join(corrupt.dir, 'state.json'), '{invalid');
  await symlink(healthy.dir, path.join(root, 'ctx_' + 'f'.repeat(32)));
  const brokenManifest = await sealed(root, 'Incomplete');
  await saveState(brokenManifest.dir, { ...brokenManifest.state, status:'closed', closed_at:200 });
  await writeFile(path.join(brokenManifest.dir,'manifest.json'),
    JSON.stringify({id:brokenManifest.state.id,context:brokenManifest.state.context,status:'recorded'}),{mode:0o600});
  const noState = await sealed(root, 'Missing state'), noDir = await sealed(root, 'Missing directory');
  await rm(path.join(noState.dir,'state.json'));
  await rm(noDir.dir,{recursive:true});
  await newContextDir(root); // Unclaimed bootstrap with no index is not a lost recording.
  const result = call(root, 'list');
  assert.equal(result.exit, 0);
  assert.equal(result.data.partial, true); assert.equal(result.data.skipped_count, 5);
  assert.deepEqual(result.data.recordings.map(r => r.id), [healthy.state.id]);
  assert.ok(!JSON.stringify(result.data).includes('Incomplete'));
});
