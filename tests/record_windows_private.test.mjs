import assert from 'node:assert/strict';
import childProcess, { spawnSync } from 'node:child_process';
import fs, { linkSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync }
  from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { assertPrivateWindowsPath as check, assertPrivateWindowsPaths as batch, moveNewPrivateFile, writeNewPrivateFile }
  from '../skills/har2load-record/scripts/windows-private.cjs';

const REJECT = { message: 'UNSAFE_WINDOWS_PATH' };
const scripts = '../skills/har2load-record/scripts/';
const win = (name, fn) => test(name, { skip: process.platform !== 'win32' }, fn);
const workspace = fileURLToPath(new URL('../workspaces', import.meta.url));

function fixture(t) {
  mkdirSync(workspace, { recursive: true });
  const dir = mkdtempSync(join(workspace, 'private-check-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test('ESM/CJS share the same gate; ambiguous, network and device names fail closed', () => {
  assert.equal(createRequire(import.meta.url)(`${scripts}windows-private.cjs`).assertPrivateWindowsPath, check);
  for (const name of ['', 'leaf', '\\rooted', 'Z:relative', 'C:\\', '\\\\server\\share', '\\\\?\\C:\\x',
    '\\\\.\\pipe\\name', 'C:/$bad', 'C:\\bad.\\x', 'C:\\bad \\x', 'C:\\..\\x', 'C:\\f:s',
    'C:\\prn.txt', 'C:\\LPT¹.txt', 'C:\\CON .txt', 'C:\\CONOUT$', 'C:\\a\0b', 'C:\\a\\\\b']) {
    assert.throws(() => check(name, 'directory'), REJECT);
  }
  for (const args of [['C:\\test', 'unknown'], ['C:\\test', 'directory', 2], ['C:\\test', 'file', '2']]) {
    assert.throws(() => check(...args), REJECT);
  }
  assert.throws(() => batch([]), REJECT);
  assert.throws(() => batch([null]), REJECT);
  assert.throws(() => check('C:\\test', 'file', 3), REJECT);
});

win('existing private NTFS parent and inherited empty objects; names are data', t => {
  const root = fixture(t);
  check(root, 'directory');
  const dir = join(root, "quota '$(&) [01] \u00e9");
  mkdirSync(dir);
  check(dir, 'directory');
  const file = join(dir, 'empty');
  writeFileSync(file, '', { flag: 'wx' });
  batch([{ path: dir, kind: 'directory' }, { path: file, kind: 'file' }]);
  assert.throws(() => check(file, 'directory'), REJECT);
  assert.throws(() => check(dir, 'file'), REJECT);
  assert.throws(() => check(join(dir, 'missing'), 'file'), REJECT);
});

win('all file checks require exactly one link and reject attempts to relax the policy', t => {
  const dir = fixture(t), a = join(dir, 'a'), b = join(dir, 'b');
  writeFileSync(a, '', { flag: 'wx' });
  check(a, 'file', 1);
  assert.throws(() => check(a, 'file', 2), REJECT);
  assert.throws(() => batch([{ path: a, kind: 'file', maxLinks: 2 }]), REJECT);
  linkSync(a, b);
  assert.throws(() => check(a, 'file'), REJECT);
  assert.throws(() => batch([{ path: b, kind: 'file', maxLinks: 1 }]), REJECT);
  rmSync(b);
  check(a, 'file');
});

win('junctions cannot be checked as leaves or traversed as ancestors', t => {
  const root = fixture(t), dir = join(root, 'real'), alias = join(root, 'alias');
  mkdirSync(dir);
  writeFileSync(join(dir, 'child'), '');
  symlinkSync(dir, alias, 'junction');
  assert.throws(() => check(alias, 'directory'), REJECT);
  assert.throws(() => check(join(alias, 'child'), 'file'), REJECT);
});

win('private create writes exact bytes and never truncates an existing name', t => {
  const dir = fixture(t), file = join(dir, 'record'), text = join(dir, 'text');
  const bytes = Buffer.from([0, 0x80, 0xff, 42]);
  writeNewPrivateFile(file, bytes);
  assert.throws(() => writeNewPrivateFile(file, 'different'), { code: 'EEXIST', message: 'EEXIST' });
  assert.deepEqual(readFileSync(file), bytes);
  writeNewPrivateFile(text, 'caf\u00e9');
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
  assert.throws(() => writeNewPrivateFile(name, 'must not be written'), REJECT);
  assert.equal(lstatSync(name).nlink, 2);
  assert.equal(lstatSync(alias).size, 0);
});

win('the parent proof never substitutes for the new file DACL check', t => {
  const name = join(fixture(t), 'new');
  let observed = false;
  t.mock.method(childProcess, 'spawnSync', (exe, args, options) => {
    const [entry] = JSON.parse(Buffer.from(options.input, 'base64').toString('utf8'));
    if (entry.kind !== 'file') return spawnSync(exe, args, options);
    observed = entry.path === name && lstatSync(name).size === 0;
    return { status: 1, stderr: 'simulated unsafe DACL' };
  });
  assert.throws(() => writeNewPrivateFile(name, 'must not be written'), REJECT);
  assert.ok(observed);
  assert.equal(lstatSync(name).size, 0);
});

win('a different private empty inode cannot receive the confidential write', t => {
  const dir = fixture(t), name = join(dir, 'new'), other = join(dir, 'other');
  const open = fs.openSync;
  t.mock.method(fs, 'openSync', (...args) => {
    const fd = open(...args);
    if (args[0] !== name || args[1] !== 'wx') return fd;
    fs.closeSync(fd);
    return open(other, 'wx');
  });
  assert.throws(() => writeNewPrivateFile(name, 'must not be written'), REJECT);
  for (const p of [name, other]) assert.equal(lstatSync(p).size, 0);
});

win('manifest move publishes the same inode and preserves both files on collision', t => {
  const dir = fixture(t), stage = mkdtempSync(join(dir, '.finish-'));
  const dest = join(dir, 'manifest.json'), source = join(stage, 'manifest.json');
  writeFileSync(source, 'winner');
  const { ino } = lstatSync(source, { bigint: true });
  moveNewPrivateFile(source, dest);
  assert.equal(lstatSync(dest, { bigint: true }).ino, ino);
  assert.equal(lstatSync(dest).nlink, 1);
  assert.throws(() => lstatSync(source), { code: 'ENOENT' });
  assert.throws(() => moveNewPrivateFile(source, dest), REJECT); // Missing source, not a collision.
  writeFileSync(source, 'loser');
  assert.throws(() => moveNewPrivateFile(source, dest), { code: 'EEXIST', message: 'EEXIST' });
  assert.equal(readFileSync(source, 'utf8'), 'loser');
  assert.equal(readFileSync(dest, 'utf8'), 'winner');
});

win('manifest move refuses unexpected names and multiply linked source or destination', t => {
  const dir = fixture(t), stage = mkdtempSync(join(dir, '.finish-')), alias = join(dir, 'alias');
  const dest = join(dir, 'manifest.json'), source = join(stage, 'manifest.json');
  writeFileSync(source, 'source');
  assert.throws(() => moveNewPrivateFile(source, join(dir, 'other')), REJECT);
  assert.throws(() => moveNewPrivateFile(join(dir, 'manifest.json'), dest), REJECT);
  linkSync(source, alias);
  assert.throws(() => moveNewPrivateFile(source, dest), REJECT);
  assert.throws(() => lstatSync(dest), { code: 'ENOENT' });
  rmSync(alias);
  writeFileSync(dest, 'dest');
  linkSync(dest, alias);
  assert.throws(() => moveNewPrivateFile(source, dest), REJECT);
  assert.equal(readFileSync(source, 'utf8'), 'source');
  assert.equal(readFileSync(dest, 'utf8'), 'dest');
});

// Test the production predicate on raw in-memory descriptors. No ACL is applied
// to any filesystem object; the executable and the program are fixed.
const policyCases = `
. $env:H2L_POLICY_SCRIPT
function Expect($ok, $sddl, $role) {
    $sd = [Security.AccessControl.RawSecurityDescriptor]::new($sddl)
    $passed = $true
    try { Assert-PrivateDescriptor $sd $role } catch { $passed = $false }
    if ($ok -ne $passed) { throw 'Unexpected policy result' }
}
$base = "O:\${currentSid}D:"
$private = "(A;OICI;FA;;;$currentSid)"
Expect $true ($base + $private) directory
Expect $true ($base + $private) file
Expect $false ("O:WDD:" + $private) directory
Expect $false ("O:WDD:" + $private) ancestor
Expect $false ($base + $private + '(A;;FR;;;BU)') file
Expect $false ($base + $private + '(A;OIIO;FR;;;BU)') directory
foreach ($flags in '', 'OI', 'CI', 'OICINP') {
    Expect $false ($base + "(A;$flags;FA;;;$currentSid)") directory
}
Expect $false ($base + $private + '(D;;FW;;;BU)') directory
Expect $false "O:\${currentSid}D:" directory
Expect $false "O:\${currentSid}" file
Expect $false "O:\${currentSid}D:NO_ACCESS_CONTROL" directory
Expect $true ($base + '(A;;FR;;;BU)(A;OICIIO;FA;;;BU)') ancestor
foreach ($access in 'SD', 'DC', 'WD', 'WO', 'GA', 'GW', '0x100', '0x10', '0x4') {
    Expect $false ($base + "(A;;$access;;;BU)") ancestor
}
Expect $true ($base + '(A;;0x4;;;BU)') volume
Expect $false ($base + '(A;;DC;;;BU)') volume
[Console]::Write('TESTED')
`;

win('raw SID, ACE, propagation, empty/null ACL and ancestor replacement policy', () => {
  const helper = fileURLToPath(new URL(`${scripts}windows-private.ps1`, import.meta.url));
  const exe = join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const child = spawnSync(exe, ['-NoProfile', '-NonInteractive', '-Command', policyCases], {
    encoding: 'utf8', env: { ...process.env, H2L_POLICY_SCRIPT: helper }, timeout: 15_000,
  });
  assert.equal(child.status, 0, child.stderr);
  assert.equal(child.stdout, 'TESTED');
});
