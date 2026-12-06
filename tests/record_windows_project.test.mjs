import assert from 'node:assert/strict';
import childProcess, { spawnSync } from 'node:child_process';
import fs, { linkSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync }
  from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import project from '../skills/har2load-record/scripts/windows-project.cjs';

const { assertPath, writeNewFile, moveNewFile } = project;
const REJECT = { message: 'UNSAFE_WINDOWS_PATH' };
const EXISTS = { code: 'EEXIST', message: 'EEXIST' };
const win = (name, fn) => test(name, { skip: process.platform !== 'win32' }, fn);
const workspace = fileURLToPath(new URL('../workspaces', import.meta.url));

function fixture(t) {
  mkdirSync(workspace, { recursive: true });
  const dir = mkdtempSync(join(workspace, 'project-check-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test('default import and require expose only the three project primitives', () => {
  assert.equal(createRequire(import.meta.url)('../skills/har2load-record/scripts/windows-project.cjs'), project);
  assert.deepEqual(Object.keys(project).sort(), ['assertPath', 'moveNewFile', 'writeNewFile']);
});

test('ambiguous, network and device names fail closed', () => {
  for (const name of ['', 'leaf', '\\rooted', 'Z:relative', 'C:\\', '\\\\server\\share', '\\\\?\\C:\\x',
    '\\\\.\\pipe\\name', 'C:/$bad', 'C:\\bad.\\x', 'C:\\bad \\x', 'C:\\..\\x', 'C:\\f:s',
    'C:\\prn.txt', 'C:\\LPT¹.txt', 'C:\\CON .txt', 'C:\\CONOUT$', 'C:\\a\0b', 'C:\\a\\\\b']) {
    assert.throws(() => assertPath(name, 'directory'), REJECT);
  }
  assert.throws(() => assertPath('C:\\test', 'unknown'), REJECT);
});

win('existing NTFS paths must have the declared kind; names are data', t => {
  assertPath(fs.realpathSync.native(process.env.SystemRoot), 'directory');
  const dir = join(fixture(t), "quota '$(&) [01] \u00e9");
  mkdirSync(dir);
  assertPath(dir, 'directory');
  const file = join(dir, 'mixedCase');
  writeFileSync(file, '', { flag: 'wx' });
  assertPath(file, 'file');
  assert.throws(() => assertPath(file, 'directory'), REJECT);
  assert.throws(() => assertPath(dir, 'file'), REJECT);
  assert.throws(() => assertPath(join(dir, 'missing'), 'file'), REJECT);
  assert.throws(() => assertPath(join(dir, 'mixedcase'), 'file'), REJECT);
});

win('all file checks require exactly one link', t => {
  const dir = fixture(t), a = join(dir, 'a'), b = join(dir, 'b');
  writeFileSync(a, '', { flag: 'wx' });
  linkSync(a, b);
  for (const leaf of [a, b]) assert.throws(() => assertPath(leaf, 'file'), REJECT);
  rmSync(b);
  assertPath(a, 'file');
});

win('the helper uses system PowerShell -File and sends the path only on stdin', t => {
  const name = join(fixture(t), "input '$(&) [01]");
  const exe = join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const script = fileURLToPath(new URL('../skills/har2load-record/scripts/windows-project.ps1', import.meta.url));
  const spy = t.mock.method(childProcess, 'spawnSync', () => ({ status: 1, stderr: '' }));
  assert.throws(() => assertPath(name, 'directory'), REJECT);
  const [command, args, options] = spy.mock.calls[0].arguments;
  assert.equal(command, exe);
  assert.deepEqual(args, ['-NoLogo', '-NoProfile', '-NonInteractive', '-File', script]);
  assert.equal(options.shell, false);
  assert.deepEqual(JSON.parse(Buffer.from(options.input, 'base64')), [{ path: name, kind: 'directory' }]);
});

win('junctions cannot be checked as leaves or traversed as ancestors', t => {
  const root = fixture(t), dir = join(root, 'real'), alias = join(root, 'alias');
  mkdirSync(dir);
  writeFileSync(join(dir, 'child'), '');
  symlinkSync(dir, alias, 'junction');
  assert.throws(() => assertPath(alias, 'directory'), REJECT);
  assert.throws(() => assertPath(join(alias, 'child'), 'file'), REJECT);
  assert.throws(() => writeNewFile(join(alias, 'new'), ''), REJECT);
  assert.throws(() => lstatSync(join(dir, 'new')), { code: 'ENOENT' });
});

win('exclusive creation writes exact bytes and never truncates an existing name', t => {
  const dir = fixture(t), file = join(dir, 'record'), text = join(dir, 'text');
  const bytes = Buffer.from([0, 0x80, 0xff, 42]);
  writeNewFile(file, bytes);
  assert.throws(() => writeNewFile(file, 'different'), EXISTS);
  assert.deepEqual(readFileSync(file), bytes);
  writeNewFile(text, 'caf\u00e9');
  assert.deepEqual(readFileSync(text), Buffer.from('caf\u00e9', 'utf8'));
});

win('newly created leaf is refused before writing if it acquires a second link', t => {
  const dir = fixture(t), name = join(dir, 'new'), alias = join(dir, 'alias');
  const open = fs.openSync;
  t.mock.method(fs, 'openSync', (...args) => {
    const fd = open(...args);
    if (args[0] === name && args[1] === 'wx') linkSync(name, alias);
    return fd;
  });
  assert.throws(() => writeNewFile(name, 'must not be written'), REJECT);
  assert.equal(lstatSync(name).nlink, 2);
  assert.equal(lstatSync(alias).size, 0);
});

win('a rejected native leaf check leaves the new file empty', t => {
  const name = join(fixture(t), 'new');
  let observed = false;
  t.mock.method(childProcess, 'spawnSync', (exe, args, options) => {
    const [entry] = JSON.parse(Buffer.from(options.input, 'base64').toString('utf8'));
    if (entry.kind !== 'file') return spawnSync(exe, args, options);
    observed = entry.path === name && lstatSync(name).size === 0;
    return { status: 1, stderr: 'simulated unsafe path' };
  });
  assert.throws(() => writeNewFile(name, 'must not be written'), REJECT);
  assert.ok(observed);
  assert.equal(lstatSync(name).size, 0);
});

win('a different empty inode cannot receive the write', t => {
  const dir = fixture(t), name = join(dir, 'new'), other = join(dir, 'other');
  const open = fs.openSync;
  t.mock.method(fs, 'openSync', (...args) => {
    const fd = open(...args);
    if (args[0] !== name || args[1] !== 'wx') return fd;
    fs.closeSync(fd);
    return open(other, 'wx');
  });
  assert.throws(() => writeNewFile(name, 'must not be written'), REJECT);
  for (const p of [name, other]) assert.equal(lstatSync(p).size, 0);
});

win('manifest move publishes the same inode and preserves both files on collision', t => {
  const dir = fixture(t), stage = mkdtempSync(join(dir, '.finish-'));
  const dest = join(dir, 'manifest.json'), source = join(stage, 'manifest.json');
  writeFileSync(source, 'winner');
  const { ino } = lstatSync(source, { bigint: true });
  moveNewFile(source, dest);
  assert.equal(lstatSync(dest, { bigint: true }).ino, ino);
  assert.equal(lstatSync(dest).nlink, 1);
  assert.throws(() => lstatSync(source), { code: 'ENOENT' });
  assert.throws(() => moveNewFile(source, dest), REJECT); // Missing source, not a collision.
  writeFileSync(source, 'loser');
  assert.throws(() => moveNewFile(source, dest), EXISTS);
  assert.equal(readFileSync(source, 'utf8'), 'loser');
  assert.equal(readFileSync(dest, 'utf8'), 'winner');
});

win('manifest move refuses unexpected names and multiply linked source or destination', t => {
  const dir = fixture(t), stage = mkdtempSync(join(dir, '.finish-')), alias = join(dir, 'alias');
  const dest = join(dir, 'manifest.json'), source = join(stage, 'manifest.json');
  writeFileSync(source, 'source');
  assert.throws(() => moveNewFile(source, join(dir, 'other')), REJECT);
  assert.throws(() => moveNewFile(join(dir, 'manifest.json'), dest), REJECT);
  linkSync(source, alias);
  assert.throws(() => moveNewFile(source, dest), REJECT);
  assert.throws(() => lstatSync(dest), { code: 'ENOENT' });
  rmSync(alias);
  writeFileSync(dest, 'dest');
  linkSync(dest, alias);
  assert.throws(() => moveNewFile(source, dest), REJECT);
  assert.equal(readFileSync(source, 'utf8'), 'source');
  assert.equal(readFileSync(dest, 'utf8'), 'dest');
});
