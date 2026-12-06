'use strict';

const childProcess = require('node:child_process');
const fs = require('node:fs');
const { win32: path } = require('node:path');

const FAILURE = 'UNSAFE_WINDOWS_PATH';
const COLLISION = Symbol('exclusive destination collision');
const MANIFEST = 'manifest.json';
const STAGE = /^\.finish-[A-Za-z0-9]{6}$/;
const MAX_PATH_UNITS = 32_767;
const TIMEOUT_MS = 15_000;
const RESERVED = /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|(?:COM|LPT)[0-9¹²³]) *(?:\.|$)/i;
const fail = () => { throw new Error(FAILURE); };

function localName(value) {
  if (typeof value !== 'string' || value.length > MAX_PATH_UNITS || !/^[A-Za-z]:\\/.test(value)) return false;
  const parts = value.slice(3).split('\\');
  return parts.every(p => p && !/[<>:"/|?*\x00-\x1f]/u.test(p) &&
    !/[\p{Cs}]/u.test(p) && !/[. ]$/.test(p) && !RESERVED.test(p));
}

function nativeRequest(data, args = []) {
  const system = process.env.SystemRoot;
  if (!localName(system)) fail();
  const exe = path.join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const helper = path.join(__dirname, 'windows-project.ps1');
  // Only ASCII data crosses stdin. Neither paths nor caller values are PowerShell source.
  const input = Buffer.from(JSON.stringify(data)).toString('base64');
  const result = childProcess.spawnSync(exe, ['-NoLogo', '-NoProfile', '-NonInteractive', '-File', helper, ...args], {
    input, encoding: 'utf8', windowsHide: true, shell: false, timeout: TIMEOUT_MS, maxBuffer: 4096,
  });
  if (result.error || result.signal || result.status !== 0 || result.stderr) fail();
  return result.stdout;
}

function verifyIdentity({ path: name, kind }) {
  // Do not touch the target via Node until the volume and every ancestor have passed.
  const canonical = fs.realpathSync.native(name);
  if (canonical.slice(0, 1).toUpperCase() !== name[0].toUpperCase() ||
      canonical.slice(1) !== name.slice(1)) fail();
  const st = fs.lstatSync(name, { bigint: true });
  if (kind === 'directory' ? !st.isDirectory() : !st.isFile() || st.nlink !== 1n) fail();
  return st;
}

// A snapshot, not a durable capability. Creation also checks the opened handle.
function checkedStats(entries) {
  try {
    if (process.platform !== 'win32' ||
        entries.some(({ path, kind }) => !localName(path) || !['file', 'directory'].includes(kind))) fail();
    if (nativeRequest(entries) !== `PROJECT:${entries.length}`) fail();
    return entries.map(verifyIdentity);
  } catch { fail(); } // Never disclose an OS diagnostic or path.
}

function assertPath(name, kind) {
  checkedStats([{ path: name, kind }]);
}

function reportFailure(error) {
  if (error === COLLISION) throw Object.assign(new Error('EEXIST'), { code: 'EEXIST' });
  fail();
}

function openExclusive(name) {
  try { return fs.openSync(name, 'wx'); }
  catch (error) { if (error.code === 'EEXIST') throw COLLISION; throw error; }
}

function sameSingleFile(a, b) {
  return a.isFile() && b.isFile() && a.nlink === 1n && b.nlink === 1n &&
    a.ino > 0n && a.ino === b.ino && a.dev === b.dev;
}

// Keep the handle from CREATE_NEW: validation never authorizes reopening a name.
function writeNewFile(name, bytes) {
  try {
    if (!localName(name) || !(typeof bytes === 'string' || bytes instanceof Uint8Array)) fail();
    assertPath(path.dirname(name), 'directory');
    const fd = openExclusive(name);
    try {
      const [named] = checkedStats([{ path: name, kind: 'file' }]);
      const opened = fs.fstatSync(fd, { bigint: true });
      if (!sameSingleFile(named, opened) || named.size !== 0n || opened.size !== 0n) fail();
      fs.writeFileSync(fd, bytes);
    } finally { fs.closeSync(fd); }
  } catch (error) { reportFailure(error); }
}

function moveSource(source, dest) {
  if (!localName(source) || !localName(dest)) fail();
  const stage = path.dirname(source), parent = path.dirname(stage);
  if (!STAGE.test(path.basename(stage)) || path.basename(source) !== MANIFEST ||
      dest !== path.join(parent, MANIFEST)) fail();
  const [a, b, file] = checkedStats([{ path: parent, kind: 'directory' },
    { path: stage, kind: 'directory' }, { path: source, kind: 'file' }]);
  if (a.dev !== b.dev || b.dev !== file.dev || file.ino <= 0n) fail();
  return file;
}

function moveNewFile(source, dest) {
  try {
    const before = moveSource(source, dest);
    const result = nativeRequest({ source }, ['-MoveManifest']);
    if (result !== 'MOVED' && result !== 'EXISTS') fail();
    const leaf = name => verifyIdentity({ path: name, kind: 'file' });
    const after = leaf(dest); // The helper already rechecked the destination path chain.
    if (result === 'EXISTS' && sameSingleFile(before, leaf(source))) throw COLLISION;
    if (result !== 'MOVED' || !sameSingleFile(before, after)) fail();
  } catch (error) { reportFailure(error); }
}

module.exports = { assertPath, writeNewFile, moveNewFile };
