import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { createSession, listSessionIds, readChecked, replaceJournal, resolveSession,
  sealNativeRaw, withSessionLock, writeNew } from '../skills/har2load-record/scripts/mcp-store.mjs';
import { digest } from '../skills/har2load-record/scripts/recorder-common.mjs';

const WIN = process.platform === 'win32';
const workspace = fileURLToPath(new URL('../workspaces', import.meta.url));
const store = new URL('../skills/har2load-record/scripts/mcp-store.mjs', import.meta.url).href;
const CTX = `ctx_${'a'.repeat(32)}`, ID = `rec_${'f'.repeat(32)}`;
const INDEX = '.har2load-record-index', JOURNAL = 'state.json';
const NATIVE = `native-${'b'.repeat(32)}.har`, RAW = 'raw.har';
const BYTES = Buffer.from('{"log":{"entries":[]}}\n');
const write = (p, bytes = BYTES, mode = 0o600) => fs.writeFileSync(p, bytes, { mode, flag: 'wx' });
const get = (dir, name) => fs.readFileSync(path.join(dir, name));
const absent = p => assert.equal(fs.lstatSync(p, { throwIfNoEntry: false }), undefined);
const makeAlias = (dir, alias) => fs.symlinkSync(dir, alias, WIN ? 'junction' : 'dir');

function fixture(t) {
  const prev = process.cwd();
  fs.mkdirSync(workspace, { mode: 0o700, recursive: true });
  const dir = fs.mkdtempSync(path.join(workspace, 'mcp-store-'));
  process.chdir(dir);
  t.after(() => { process.chdir(prev); fs.rmSync(dir, { recursive: true, force: true }); });
  return dir;
}

test('lookup does not create an index; claims and opaque IDs survive process boundaries', t => {
  const root = fixture(t);
  assert.deepEqual(listSessionIds(), []);
  assert.equal(resolveSession(ID), null);
  absent(INDEX);
  const { dir, id } = createSession('new capture', CTX);
  assert.match(id, /^rec_[a-f0-9]{32}$/);
  assert.equal(dir, path.join(root, 'new capture'));
  assert.deepEqual(listSessionIds(), [id]);
  assert.deepEqual(resolveSession(id), { dir, id, context: CTX });
  const code = `import {createSession} from ${JSON.stringify(store)};
    try {createSession('other',process.argv[1])} catch(e) {process.stdout.write(e.code)}`;
  const child = spawnSync(process.execPath, ['--input-type=module', '-e', code, CTX], { encoding: 'utf8' });
  assert.equal(child.status, 0, child.stderr);
  assert.equal(child.stdout, 'EEXIST');
  absent('other');
});

test('invalid input, existing output and unsafe directory redirects fail closed', t => {
  const root = fixture(t), alias = path.join(root, 'alias'), parent = path.join(root, 'private');
  fs.mkdirSync(parent, { mode: 0o700 }); makeAlias(parent, alias);
  write(path.join(parent, 'manual'));
  for (const p of ['../other', `${INDEX}/nested`, path.join(alias, 'nested'), parent])
    assert.throws(() => createSession(p, CTX));
  assert.throws(() => createSession('unused', '../../ctx'));
  assert.throws(() => resolveSession('x'));
  assert.deepEqual(get(parent, 'manual'), BYTES);
  absent(path.join(parent, 'nested'));
  assert.deepEqual(listSessionIds(), []);
});

test('registry and indexed directory replacement are not treated as unknown IDs', t => {
  const root = fixture(t), created = createSession('out', CTX);
  fs.renameSync(created.dir, `${created.dir}-saved`);
  fs.mkdirSync(created.dir, { mode: 0o700 });
  assert.throws(() => resolveSession(created.id), { code: 'DIRECTORY_CHANGED' });
  fs.renameSync(INDEX, `${INDEX}-saved`);
  makeAlias(path.join(root, `${INDEX}-saved`), path.join(root, INDEX));
  assert.throws(() => resolveSession(ID));
  assert.throws(() => listSessionIds());
});

test('a redirected project cannot create an index or use an existing index', t => {
  const root = fixture(t), alias = path.join(root, 'alias'), actual = path.join(root, 'actual');
  fs.mkdirSync(actual, { mode: 0o700 }); makeAlias(actual, alias);
  t.mock.method(process, 'cwd', () => alias);
  const unsafe = /UNSAFE_(?:WINDOWS_)?PATH/;
  if (WIN) {
    // Validate the working directory before probing even an absent index.
    assert.throws(() => listSessionIds(), unsafe);
    assert.throws(() => resolveSession(ID), unsafe);
  } else {
    assert.deepEqual(listSessionIds(), []);
    assert.equal(resolveSession(ID), null);
  }
  assert.throws(() => createSession(path.join(root, 'output'), CTX), unsafe);
  absent(path.join(actual, INDEX)); absent(path.join(root, 'output'));
  fs.mkdirSync(path.join(actual, INDEX), { mode: 0o700 });
  assert.throws(() => listSessionIds(), unsafe);
  assert.throws(() => resolveSession(ID), unsafe);
});

test('the full native action path is checked before any claim, index or output is created', t => {
  const root = fixture(t), parent = path.join(root, 'private\u0085parent');
  fs.mkdirSync(parent, { mode: 0o700 });
  const out = path.join(parent, 'ordinary-name');
  assert.throws(() => createSession(out, CTX), { code: 'INVALID_NATIVE_EXPORT_PATH' });
  absent(out); absent(INDEX);
  const { dir, id } = createSession('corrected', CTX);
  assert.deepEqual(resolveSession(id), { dir, id, context: CTX });
});

test('a dangling index link is unsafe, not an absent legacy index', t => {
  const root = fixture(t), target = path.join(root, 'target');
  fs.mkdirSync(target, { mode: 0o700 });
  makeAlias(target, path.join(root, INDEX));
  fs.rmdirSync(target);
  assert.throws(() => listSessionIds());
  assert.throws(() => resolveSession(ID));
  assert.ok(fs.lstatSync(INDEX).isSymbolicLink());
});

test('a process holding the lock cannot be interrupted by another writer; stale names remain', async t => {
  const dir = fixture(t);
  await withSessionLock(dir, () => {
    const code = `import {withSessionLock} from ${JSON.stringify(store)};
      try {await withSessionLock(process.cwd(),()=>process.exit(8))} catch(e){process.stdout.write(e.code)}`;
    const other = spawnSync(process.execPath, ['--input-type=module', '-e', code], { encoding: 'utf8' });
    assert.equal(other.status, 0, other.stderr);
    assert.equal(other.stdout, 'EEXIST');
  });
  write('.session.lock', 'stale');
  await assert.rejects(withSessionLock(dir, assert.fail), { code: 'EEXIST' });
  assert.equal(get(dir, '.session.lock').toString(), 'stale');
});

test('journal replacement requires a locked observation and cannot clobber a substituted object', async t => {
  const dir = fixture(t);
  writeNew(dir, JOURNAL, 'before');
  assert.throws(() => writeNew(dir, JOURNAL, 'clobber'), { code: 'EEXIST' });
  assert.throws(() => replaceJournal(dir, JOURNAL, 'clobber'));
  await withSessionLock(dir, () => {
    assert.equal(readChecked(dir, JOURNAL, 8).toString(), 'before');
    replaceJournal(dir, JOURNAL, 'after');
    assert.equal(get(dir, JOURNAL).toString(), 'after');
    fs.renameSync(JOURNAL, 'saved');
    write(JOURNAL, 'manual');
    assert.throws(() => replaceJournal(dir, JOURNAL, 'clobber'), { code: 'FILE_CHANGED' });
    assert.equal(get(dir, JOURNAL).toString(), 'manual');
  });
});

test('basenames, hardlinks and read limits are checked before reading or writing', t => {
  const dir = fixture(t);
  write('actual', 'abc');
  for (const name of ['', '.', '..', '../leaf', 'a/b', 'a\\b', 'CON.txt', 'x:stream', 'x.']) {
    assert.throws(() => readChecked(dir, name, 32));
    assert.throws(() => writeNew(dir, name, 'no'));
  }
  assert.throws(() => readChecked(dir, 'actual', 2), { code: 'FILE_TOO_LARGE' });
  fs.linkSync('actual', NATIVE);
  assert.throws(() => readChecked(dir, 'actual', 8));
  assert.throws(() => sealNativeRaw(dir, NATIVE));
  absent(RAW);
});

test('sealing copies exact bytes and verifies prior ownership, input identity and output identity on retry', t => {
  const dir = fixture(t), result = { capture_sha256: digest(BYTES), capture_bytes: BYTES.length };
  write(NATIVE, BYTES, 0o644); // Browser-created staging need not be 0600 within our private directory.
  assert.deepEqual(sealNativeRaw(dir, NATIVE), result);
  assert.deepEqual(get(dir, RAW), BYTES);
  assert.deepEqual(sealNativeRaw(dir, NATIVE), result);
  fs.renameSync(RAW, 'original');
  write(RAW); // Even a byte-identical manual file is not the previous publication.
  assert.throws(() => sealNativeRaw(dir, NATIVE), { code: 'SEAL_MISMATCH' });
  assert.deepEqual(get(dir, RAW), BYTES);
});

test('a different native staging object invalidates retry even with identical bytes', t => {
  const dir = fixture(t);
  write(NATIVE);
  sealNativeRaw(dir, NATIVE);
  fs.renameSync(NATIVE, 'prior-native'); write(NATIVE);
  assert.throws(() => sealNativeRaw(dir, NATIVE), { code: 'SEAL_MISMATCH' });
  assert.deepEqual(get(dir, RAW), BYTES);
});

test('a redirected index must agree with the independent exclusive context claim', t => {
  const dir = fixture(t), { id } = createSession('out', CTX);
  const file = path.join(INDEX, id), record = JSON.parse(fs.readFileSync(file, 'utf8'));
  record.dir = path.join(dir, 'unrelated');
  fs.writeFileSync(file, JSON.stringify(record)); // Synthetic damage; no attempt to repair it.
  assert.throws(() => resolveSession(id), { code: 'INVALID_CLAIM' });
  absent(record.dir);
});

test('without a seal even byte-identical preexisting raw output is never adopted', t => {
  const dir = fixture(t);
  write(RAW); write(NATIVE);
  assert.throws(() => sealNativeRaw(dir, NATIVE), { code: 'RAW_ALREADY_EXISTS' });
  assert.deepEqual(get(dir, RAW), BYTES);
  absent('.raw-seal.json');
});

test('oversized native output is rejected without creating a copy', t => {
  const dir = fixture(t);
  write(NATIVE, '');
  fs.truncateSync(NATIVE, 64 * 1024 * 1024 + 1);
  assert.throws(() => sealNativeRaw(dir, NATIVE), { code: 'FILE_TOO_LARGE' });
  absent(RAW);
});

test('empty native output is preserved without publishing raw bytes or a seal', t => {
  const dir = fixture(t);
  write(NATIVE, '');
  assert.throws(() => sealNativeRaw(dir, NATIVE), { code: 'EMPTY_NATIVE_HAR' });
  assert.equal(get(dir, NATIVE).length, 0);
  absent(RAW); absent('.raw-seal.json');
});

test('replacement of the source name during the bounded descriptor read fails closed', t => {
  const dir = fixture(t), original = fs.readSync;
  write(NATIVE); write('other');
  t.mock.method(fs, 'readSync', (...args) => {
    fs.renameSync(NATIVE, 'moved'); fs.renameSync('other', NATIVE);
    return original(...args);
  });
  assert.throws(() => sealNativeRaw(dir, NATIVE), { code: 'FILE_CHANGED' });
  absent(RAW);
});

test('ordinary POSIX project permissions are accepted and existing modes are not rewritten',
  { skip: WIN }, t => {
    fixture(t);
    fs.mkdirSync('project', { mode: 0o755 });
    process.chdir('project');
    fs.chmodSync('.',0o775);
    const mode = fs.statSync('.').mode;
    assert.deepEqual(listSessionIds(), []);
    const { dir } = createSession('direct', CTX);
    for (const p of [dir, INDEX]) assert.equal(fs.statSync(p).mode & 0o777, 0o777 & ~process.umask());
    assert.equal(fs.statSync('.').mode, mode);
  });
