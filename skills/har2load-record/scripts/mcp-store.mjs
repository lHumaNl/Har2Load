// Project storage for local, cooperating CLI processes. A stop receipt is a
// protocol precondition of sealing, not something the filesystem can attest.
import fs from 'node:fs';
import path from 'node:path';
import { randomBytes } from 'node:crypto';
import windows from './windows-project.cjs';
import { renderMcpAction } from './mcp-actions.mjs';
import { digest, json, MiB } from './recorder-common.mjs';

const WIN = process.platform === 'win32';
const INDEX = '.har2load-record-index', LOCK = '.session.lock';
const RAW = 'raw.har', SEAL = '.raw-seal.json';
const JOURNAL = 'state.json', NATIVE = /^native-[a-f0-9]{32}\.har$/;
const MAX_HAR = 64 * MiB, MAX_META = 256 * 1024;
const STATS = { bigint: true };
const ID = /^rec_[0-9a-f]{32}$/, CONTEXT = /^ctx_[0-9a-f]{32}$/;
const DEVICE = /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|(?:COM|LPT)[0-9¹²³]) *(?:\.|$)/i;
const token = () => randomBytes(16).toString('hex');
const locks = new Map();
const knownSessions = new Map();

function need(ok, code = 'UNSAFE_PATH') {
  if (!ok) throw Object.assign(new Error(code), { code });
}

function io(action) {
  try { return action(); }
  catch (e) {
    // Filesystem diagnostics can include private paths. Preserve collision and
    // absence codes without leaking the diagnostic through CLI errors.
    const code = e.code || (e.message === 'UNSAFE_WINDOWS_PATH' ? e.message : 'STORE_FAILURE');
    throw Object.assign(new Error(code), { code });
  }
}

function optionalStat(name) {
  return fs.lstatSync(name, { ...STATS, throwIfNoEntry: false });
}

function legalWindowsPart(s) {
  return s && !/[<>:"/\\|?*\x00-\x1f\p{Cs}]/u.test(s) && !/[. ]$/.test(s) && !DEVICE.test(s);
}

function outputPath(input) {
  need(typeof input === 'string' && input.length && !input.includes('\0'));
  const parts = input.split(WIN ? /[\\/]/ : '/');
  need(!parts.includes('..') && !parts.some(p => p.toLowerCase() === INDEX));
  if (WIN) {
    need(!/^[\\/]/.test(input) && (!/^[a-z]:/i.test(input) || /^[a-z]:[\\/]/i.test(input)));
    const names = /^[a-z]:[\\/]/i.test(input) ? parts.slice(1) : parts;
    need(names.every(p => p === '.' || legalWindowsPart(p)));
  }
  const absolute = path.resolve(input);
  need(absolute !== path.parse(absolute).root);
  return absolute;
}

function child(dir, name) {
  need(typeof name === 'string' && /^[.a-zA-Z0-9_-]{1,255}$/.test(name) &&
    name !== '.' && legalWindowsPart(name), 'INVALID_BASENAME');
  return path.join(dir, name);
}

function systemAlias(dir) {
  // macOS ships these root-owned aliases. Never canonicalize arbitrary links.
  if (process.platform !== 'darwin') return dir;
  const match = /^\/(tmp|var)(?:\/|$)/.exec(dir);
  if (!match) return dir;
  const prefix = `/${match[1]}`, st = fs.lstatSync(prefix, STATS);
  if (!st.isSymbolicLink()) return dir;
  need(st.uid === 0n && fs.readlinkSync(prefix) === `private${prefix}`);
  return `/private${dir}`;
}

function posixDirectory(dir) {
  for (let p = dir;; p = path.dirname(p)) {
    const st = fs.lstatSync(p, STATS);
    need(st.isDirectory());
    if (p === path.dirname(p)) break;
  }
}

function directory(dir) {
  need(typeof dir === 'string' && path.isAbsolute(dir) && path.resolve(dir) === dir);
  const canonical = systemAlias(dir);
  if (WIN) windows.assertPath(canonical, 'directory');
  else posixDirectory(canonical);
  const pinned = knownSessions.get(canonical);
  if (pinned) need(identity(fs.lstatSync(canonical, STATS)) === pinned, 'DIRECTORY_CHANGED');
  return canonical;
}

function fileStat(file) {
  if (WIN) windows.assertPath(file, 'file');
  const st = fs.lstatSync(file, STATS);
  need(st.isFile() && st.nlink === 1n && st.ino > 0n, 'UNSAFE_FILE');
  return st;
}

const identity = st => `${st.dev}:${st.ino}:${st.birthtimeNs}`;
const stamp = st => `${identity(st)}:${st.nlink}:${st.size}:${st.mtimeNs}:${st.ctimeNs}`;

function readBytes(fd, size) {
  const bytes = Buffer.alloc(size);
  for (let pos = 0; pos < size;) {
    const n = fs.readSync(fd, bytes, pos, size - pos, pos);
    need(n > 0, 'FILE_CHANGED');
    pos += n;
  }
  return bytes;
}

function snapshot(dir, name, max) {
  need(Number.isSafeInteger(max) && max >= 0, 'INVALID_READ_LIMIT');
  const file = child(directory(dir), name);
  if (!optionalStat(file)) need(false, 'ENOENT');
  const before = fileStat(file);
  need(before.size <= BigInt(max), 'FILE_TOO_LARGE');
  const { O_RDONLY, O_NOFOLLOW, O_NONBLOCK } = fs.constants;
  const fd = fs.openSync(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
  try {
    const expected = stamp(before);
    need(stamp(fs.fstatSync(fd, STATS)) === expected, 'FILE_CHANGED');
    const bytes = readBytes(fd, Number(before.size));
    need(stamp(fs.fstatSync(fd, STATS)) === expected && stamp(fileStat(file)) === expected, 'FILE_CHANGED');
    return { bytes, stamp: expected };
  } finally { fs.closeSync(fd); }
}

function createFile(dir, name, bytes) {
  need(typeof bytes === 'string' || bytes instanceof Uint8Array, 'INVALID_BYTES');
  const file = child(directory(dir), name);
  // Keep the exclusive handle across the child identity check and write;
  // verify the name still denotes that handle's object after close.
  const fd = fs.openSync(file, 'wx');
  let original;
  try {
    const opened = fs.fstatSync(fd, STATS);
    original = identity(opened);
    need(opened.size === 0n && stamp(opened) === stamp(fileStat(file)), 'FILE_CHANGED');
    fs.writeFileSync(fd, bytes);
    need(fs.fstatSync(fd, STATS).nlink === 1n, 'FILE_CHANGED');
  } finally { fs.closeSync(fd); }
  const after = fileStat(file);
  need(identity(after) === original && after.size === BigInt(Buffer.byteLength(bytes)), 'FILE_CHANGED');
  return stamp(after);
}

export function writeNew(dir, name, bytes) {
  io(() => {
    const created = createFile(dir, name, bytes);
    locks.get(dir)?.set(name, created);
  });
}

export function readChecked(dir, name, maxBytes) {
  return io(() => {
    const read = snapshot(dir, name, maxBytes);
    locks.get(dir)?.set(name, read.stamp);
    return read.bytes;
  });
}

export function replaceJournal(dir, name, bytes) {
  io(() => {
    const expected = locks.get(dir)?.get(name);
    need(expected && name === JOURNAL, 'LOCKED_READ_REQUIRED');
    const target = child(directory(dir), name), temp = `.journal-${token()}`;
    need(stamp(fileStat(target)) === expected, 'FILE_CHANGED');
    const created = createFile(dir, temp, bytes), source = child(dir, temp);
    need(stamp(fileStat(source)) === created && stamp(fileStat(target)) === expected, 'FILE_CHANGED');
    fs.renameSync(source, target);
    const after = fileStat(target);
    need(created.startsWith(`${identity(after)}:`), 'FILE_CHANGED');
    locks.get(dir).set(name, stamp(after));
  });
}

export async function withSessionLock(dir, fn) {
  const held = io(() => createFile(dir, LOCK, token()));
  locks.set(dir, new Map());
  try { return await fn(); }
  finally {
    locks.delete(dir);
    io(() => {
      const file = child(directory(dir), LOCK);
      need(stamp(fileStat(file)) === held, 'LOCK_CHANGED');
      fs.unlinkSync(file);
    });
  }
}

function registry(create) {
  const cwd = process.cwd();
  // A read-only lookup in a new project does not create an index.
  // lstat also detects a dangling index link; never treat it as absent.
  if (!create && !optionalStat(path.join(cwd, INDEX))) return null;
  const root = path.join(directory(cwd), INDEX);
  if (create && !optionalStat(root)) {
    try { fs.mkdirSync(root); }
    catch (e) { if (e.code !== 'EEXIST') throw e; }
  }
  return directory(root);
}

function valid(value, regex) {
  return typeof value === 'string' && value.length === 36 && regex.test(value);
}

const claim = (id, context, dir) => digest(json([id, context, dir]));

function requireRenderableExport(dir, id, context) {
  // The recorder chooses its own token later; all token spellings have the
  // same length and permitted characters. Render only, never run the action.
  const nonce = token(), raw = path.join(dir, `native-${nonce}.har`);
  try { renderMcpAction({ op: 'start', context, id, nonce, raw }); }
  catch { need(false, 'INVALID_NATIVE_EXPORT_PATH'); }
}

export function createSession(outputDir, context) {
  return io(() => {
    need(valid(context, CONTEXT), 'INVALID_CONTEXT_ID');
    const output = outputPath(outputDir), parent = directory(path.dirname(output));
    const dir = path.join(parent, path.basename(output)), id = `rec_${token()}`;
    requireRenderableExport(dir, id, context);
    need(!optionalStat(dir), 'EEXIST');
    const root = registry(true);
    // Never reclaim an uncertain claim after a crash. A losing claimant
    // cannot create its output; an existing output is never opened for writing.
    createFile(root, context, claim(id, context, dir));
    fs.mkdirSync(dir);
    directory(dir);
    const key = identity(fs.lstatSync(dir, STATS));
    createFile(root, id, json({ id, dir, context, key }));
    knownSessions.set(dir, key);
    return { dir, id };
  });
}

function metadata(root, name) {
  const { bytes } = snapshot(root, name, MAX_META);
  try { return JSON.parse(bytes.toString('utf8')); }
  catch { need(false, 'INVALID_METADATA'); }
}

export function resolveSession(id) {
  return io(() => {
    need(valid(id, ID), 'INVALID_RECORDING_ID');
    const root = registry(false);
    if (!root || !optionalStat(child(root, id))) return null;
    const record = metadata(root, id);
    need(record?.id === id && valid(record.context, CONTEXT), 'INVALID_INDEX');
    const { dir, context } = record;
    need(outputPath(dir) === dir, 'INVALID_INDEX');
    const binding = claim(id, context, dir);
    need(snapshot(root, context, binding.length).bytes.toString() === binding, 'INVALID_CLAIM');
    need(directory(path.dirname(dir)) === path.dirname(dir) && directory(dir) === dir, 'INVALID_INDEX');
    need(identity(fs.lstatSync(dir, STATS)) === record.key, 'DIRECTORY_CHANGED');
    knownSessions.set(dir, record.key);
    return { dir, id, context };
  });
}

export function listSessionIds(requireComplete = false) {
  return io(() => {
    const root = registry(false);
    if (!root) return [];
    const names = fs.readdirSync(root);
    const ids = names.filter(name => valid(name, ID)).sort();
    if (requireComplete) {
      // A new claim precedes its index row. Never guess during that window
      // or after an interrupted start.
      need(names.filter(name => valid(name, CONTEXT)).length === ids.length &&
        names.every(name => !/^(?:rec|ctx)_/i.test(name) || valid(name,ID) || valid(name,CONTEXT)),
      'INCOMPLETE_RECORDING_INDEX');
    }
    return ids;
  });
}

const captureInfo = bytes => ({ capture_sha256: digest(bytes), capture_bytes: bytes.length });

// The marker is a private transport, not independent proof of a native action.
// Validate the envelope here; the journal still has to accept the receipt.
export function readLocalReceipt(session, nativeName, op) {
  return io(() => {
    need(['start','stop','abort'].includes(op),'INVALID_RECEIPT_FILE');
    const prefix = `.h2l-${op}-`;
    const entries = fs.opendirSync(directory(session.dir));
    let name;
    try {
      for (let count = 0; ; count++) {
        const entry = entries.readSync();
        if (!entry) break;
        need(count < 256,'INVALID_RECEIPT_FILE');
        if (!entry.name.startsWith(prefix)) continue;
        need(!name && /^[a-f0-9]{64}\.json$/.test(entry.name.slice(prefix.length)),'INVALID_RECEIPT_FILE');
        name = entry.name;
      }
    } finally { entries.closeSync(); }
    need(name,'MISSING_RECEIPT_FILE');
    const bytes = snapshot(session.dir,name,4096).bytes;
    const text = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(bytes);
    const hash = digest(JSON.stringify([session.context,session.id,nativeName,text]));
    need(name === `${prefix}${hash}.json`,'INVALID_RECEIPT_FILE');
    const state = JSON.parse(text), cookie = state?.cookies?.[0];
    const cookiePrefix = `h2l_${op}_`;
    need(Array.isArray(state.cookies) && state.cookies.length === 1 &&
      Array.isArray(state.origins) && !state.origins.length &&
      cookie?.name?.startsWith(cookiePrefix) && /^[a-f0-9]{32}$/.test(cookie.name.slice(cookiePrefix.length)) &&
      cookie.domain === 'receipt.invalid' &&
      cookie.path === '/' && cookie.expires === -1 && cookie.httpOnly === true &&
      cookie.secure === true && cookie.sameSite === 'Strict' && typeof cookie.value === 'string' &&
      Object.keys(state).length === 2 && Object.keys(cookie).length === 8 &&
      JSON.stringify(state,null,2) === text,'INVALID_RECEIPT_FILE');
    return cookie.value;
  });
}

function verifySeal(dir, name) {
  const record = metadata(dir, SEAL);
  need(record?.name === name && stamp(fileStat(child(dir, name))) === record.native, 'SEAL_MISMATCH');
  const raw = snapshot(dir, RAW, MAX_HAR);
  const result = captureInfo(raw.bytes);
  need(raw.stamp === record.raw && result.capture_sha256 === record.capture_sha256 &&
    result.capture_bytes === record.capture_bytes, 'SEAL_MISMATCH');
  return result;
}

export function sealNativeRaw(dir, name) {
  return io(() => {
    const file = child(directory(dir), name);
    need(NATIVE.test(name), 'INVALID_NATIVE_NAME');
    if (optionalStat(child(dir, SEAL))) return verifySeal(dir, name);
    need(!optionalStat(child(dir, RAW)), 'RAW_ALREADY_EXISTS');
    const native = snapshot(dir, name, MAX_HAR);
    need(native.bytes.length > 0, 'EMPTY_NATIVE_HAR');
    const info = captureInfo(native.bytes), raw = createFile(dir, RAW, native.bytes);
    const copy = snapshot(dir, RAW, MAX_HAR);
    need(copy.stamp === raw && copy.bytes.equals(native.bytes), 'FILE_CHANGED');
    need(stamp(fileStat(file, true)) === native.stamp, 'FILE_CHANGED');
    // Publish proof last. Ambiguous partial output is preserved, never adopted.
    createFile(dir, SEAL, json({ name, native: native.stamp, raw, ...info }));
    return info;
  });
}
