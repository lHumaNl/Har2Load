'use strict';

const childProcess = require('node:child_process');
const fs = require('node:fs');
const { win32: path } = require('node:path');

const FAILURE = 'UNSAFE_WINDOWS_PATH';
const COLLISION = Symbol('exclusive destination collision');
const MANIFEST = 'manifest.json';
const STAGE = /^\.finish-[A-Za-z0-9]{6}$/;
const MAX_BATCH = 128;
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

function checkedEntry({ path: name, kind, maxLinks = 1 }) {
  if (!localName(name) || !['file', 'directory'].includes(kind) || maxLinks !== 1) fail();
  return { path: name, kind };
}

function nativeRequest(data, args = []) {
  const system = process.env.SystemRoot;
  if (!localName(system)) fail();
  const exe = path.join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const helper = path.join(__dirname, 'windows-private.ps1');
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

// Snapshot of existing objects, not a durable capability. For creation: validate
// the existing immediate parent, create EXCLUSIVELY with ordinary inheritance
// (no supplied descriptor), then check the new object before writing secrets.
function checkedStats(entries) {
  try {
    if (process.platform !== 'win32' || !Array.isArray(entries) ||
        !entries.length || entries.length > MAX_BATCH) fail();
    const items = Array.from(entries, checkedEntry);
    if (nativeRequest(items) !== `PRIVATE:${items.length}`) fail();
    return items.map(verifyIdentity);
  } catch { fail(); } // Never disclose an OS diagnostic, path or descriptor.
}

function assertPrivateWindowsPaths(entries) {
  checkedStats(entries);
}

// Explicit 1 remains valid; no caller can relax the single-link policy.
function assertPrivateWindowsPath(name, kind, maxLinks = 1) {
  assertPrivateWindowsPaths([{ path: name, kind, maxLinks }]);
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
function writeNewPrivateFile(name, bytes) {
  try {
    if (!localName(name) || !(typeof bytes === 'string' || bytes instanceof Uint8Array)) fail();
    assertPrivateWindowsPath(path.dirname(name), 'directory');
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

function moveNewPrivateFile(source, dest) {
  try {
    const before = moveSource(source, dest);
    const result = nativeRequest({ source }, ['-MoveManifest']);
    if (result !== 'MOVED' && result !== 'EXISTS') fail();
    const leaf = name => verifyIdentity({ path: name, kind: 'file' });
    const after = leaf(dest); // The helper checked the actual destination DACL.
    if (result === 'EXISTS' && sameSingleFile(before, leaf(source))) throw COLLISION;
    if (result !== 'MOVED' || !sameSingleFile(before, after)) fail();
  } catch (error) { reportFailure(error); }
}

exports.assertPrivateWindowsPath = assertPrivateWindowsPath;
exports.assertPrivateWindowsPaths = assertPrivateWindowsPaths;
exports.writeNewPrivateFile = writeNewPrivateFile;
exports.moveNewPrivateFile = moveNewPrivateFile;
