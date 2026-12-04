// Only the trusted MCP hook writes live state. Clients address a private registry
// by opaque IDs, never by a supplied PID, HAR filename, URL or scenario name.
import { randomUUID } from 'node:crypto';
import { closeSync, constants, fstatSync, lstatSync, openSync, readSync, renameSync,
  unlinkSync, writeFileSync } from 'node:fs';
import { mkdir, opendir, realpath } from 'node:fs/promises';
import { homedir } from 'node:os';
import path from 'node:path';
import { validLabel as valid } from './recorder-common.mjs';
import windowsPrivate from './windows-private.cjs';
import { isWindowsEndpoint } from './context-rpc.mjs';

export const isContext = s => typeof s === 'string' && /^ctx_[a-f0-9]{32}$/.test(s) && s.length === 36;
export const isRecording = s => typeof s === 'string' && /^rec_[a-f0-9]{32}$/.test(s) && s.length === 36;
export const validLabel = valid;
const uuid = () => randomUUID().replaceAll('-', '');
export const newRecordingId = () => `rec_${uuid()}`;
export function requireThat(condition, code) { if (!condition) throw new Error(code); }
const own = st => st.uid === process.getuid() && !(st.mode & 0o077);
const MAX_STATE = 6 * 1024 * 1024;
const options = { mode: 0o600, flag: 'wx' };
const windows = process.platform === 'win32';
function writeNew(file, data) {
  if (windows) windowsPrivate.writeNewPrivateFile(file, data);
  else writeFileSync(file, data, options);
}
const privateDir = dir => {
  if (windows) return windowsPrivate.assertPrivateWindowsPath(dir, 'directory');
  const st = lstatSync(dir);
  requireThat(st.isDirectory() && own(st), 'UNSAFE_DIRECTORY');
};

function registryPath() {
  if (windows) requireThat(process.env.HAR2LOAD_RECORD_HOME, 'PRIVATE_HOME_REQUIRED');
  else requireThat(typeof process.getuid === 'function', 'POSIX_REQUIRED');
  const root = process.env.HAR2LOAD_RECORD_HOME ?? path.join(homedir(), '.har2load-record');
  requireThat(path.isAbsolute(root) && path.resolve(root) !== path.parse(root).root, 'INVALID_HOME');
  return root;
}
export async function existingRoot() {
  const root = registryPath();
  try { privateDir(root); }
  catch (e) { if (e.code === 'ENOENT') return null; throw e; }
  return realpath(root);
}
export async function rootDir() {
  const root = registryPath();
  if (!windows) await mkdir(root, { mode: 0o700, recursive: true });
  privateDir(root);
  return realpath(root);
}
export async function newContextDir(root) {
  privateDir(root);
  const context = `ctx_${uuid()}`, dir = path.join(await realpath(root), context);
  await mkdir(dir, { mode: 0o700 });
  if (windows) privateDir(dir);
  return { context, dir };
}
export async function findContext(root, context) {
  requireThat(isContext(context), 'INVALID_CONTEXT_ID');
  const dir = path.join(await realpath(root), context);
  try { privateDir(dir); }
  catch (e) { if (e.code === 'ENOENT') throw new Error('UNKNOWN_CONTEXT'); throw e; }
  return dir;
}

function bytes(file, max) {
  if (windows) {
    // Preserve ENOENT on a missing index. Callers supply fixed children of
    // verified directories, never a path from the contents of an index.
    requireThat(lstatSync(file).isFile(), 'INVALID_REGISTRY_FILE');
    windowsPrivate.assertPrivateWindowsPath(file, 'file');
  }
  const fd = openSync(file, constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW);
  try {
    const st = fstatSync(fd);
    requireThat(st.isFile() && (windows ? st.nlink === 1 : own(st)) && st.size <= max, 'INVALID_REGISTRY_FILE');
    const data = Buffer.alloc(st.size);
    let offset = 0;
    while (offset < data.length) {
      const count = readSync(fd, data, offset, data.length - offset, offset);
      requireThat(count > 0, 'INVALID_REGISTRY_FILE');
      offset += count;
    }
    return data.toString('utf8');
  } finally { closeSync(fd); }
}
export function privateJson(file, max = MAX_STATE) { return JSON.parse(bytes(file, max)); }
function validate(dir, s) {
  requireThat(s && isContext(s.context) && path.basename(dir) === s.context &&
    ['ready','recording','closed','aborted','unavailable'].includes(s.status) &&
    (s.id === null || isRecording(s.id)) &&
    (s.id === null ? s.scenario === null : validLabel(s.scenario)) &&
    Array.isArray(s.steps) && s.steps.length <= 4096 &&
    s.steps.every(x => validLabel(x?.label) && Number.isSafeInteger(x.at) && x.at > 0) &&
    (s.id === null ? !s.steps.length : s.steps.length > 0) &&
    (!['recording','closed'].includes(s.status) || isRecording(s.id)) &&
    (s.status !== 'closed' || Number.isSafeInteger(s.closed_at)), 'INVALID_STATE');
  return s;
}
export function readState(dir) {
  privateDir(dir);
  return validate(dir, privateJson(path.join(dir, 'state.json')));
}
export function saveStateSync(dir, s) {
  if (windows && s?.id) {
    windowsPrivate.assertPrivateWindowsPaths([dir, path.dirname(dir)].map(p => ({ path: p, kind: 'directory' })));
  } else privateDir(dir);
  validate(dir, s);
  if (s.id) {
    const key = path.join(path.dirname(dir), s.id);
    try { writeNew(key, s.context); }
    catch (e) {
      if (e.code !== 'EEXIST') throw e;
      requireThat(bytes(key, 36) === s.context, 'ID_COLLISION');
    }
  }
  const temp = path.join(dir, `.state-${uuid()}`);
  const data = JSON.stringify(s);
  requireThat(Buffer.byteLength(data) <= MAX_STATE, 'STATE_TOO_LARGE');
  writeNew(temp, data);
  try { renameSync(temp, path.join(dir, 'state.json')); }
  catch (e) { unlinkSync(temp); throw e; }
}
export async function saveState(dir, state) { saveStateSync(dir, state); }
export async function saveEndpoint(dir, socketPath) {
  privateDir(dir);
  requireThat(windows ? isWindowsEndpoint(socketPath) : path.isAbsolute(socketPath), 'INVALID_ENDPOINT');
  writeNew(path.join(dir, 'endpoint.json'), JSON.stringify({ socket: socketPath }));
}
export function readEndpoint(dir) {
  const {socket} = privateJson(path.join(dir,'endpoint.json'), 8192);
  if (windows) {
    requireThat(isWindowsEndpoint(socket), 'INVALID_ENDPOINT');
    return socket;
  }
  requireThat(typeof socket === 'string' && path.isAbsolute(socket), 'INVALID_ENDPOINT');
  privateDir(path.dirname(socket));
  const st = lstatSync(socket);
  requireThat(st.isSocket() && st.uid === process.getuid(), 'INVALID_ENDPOINT');
  return socket;
}
export async function findRecording(root, id) {
  requireThat(isRecording(id), 'INVALID_RECORDING_ID');
  let context;
  try { context = bytes(path.join(root,id), 36); }
  catch (e) { if (e.code === 'ENOENT') throw new Error('UNKNOWN_RECORDING'); throw e; }
  const dir = await findContext(root, context);
  requireThat(readState(dir).id === id, 'RECORDING_INDEX_MISMATCH');
  return dir;
}
export async function* unclaimedDirs(root) {
  if (!root) return;
  for await (const f of await opendir(root)) {
    if (!isContext(f.name)) continue;
    try {
      const dir = await findContext(root, f.name);
      const state = readState(dir);
      if (state.id === null && state.status === 'ready') yield { dir, context: state.context };
    } catch (e) {
      // The hook publishes state last. An initializing directory is not a candidate.
      if (e.code !== 'ENOENT') yield null;
    }
  }
}
export async function* recordingDirs(root) {
  // An ID index outlives a damaged context directory. Count it even if the
  // state is gone; don't invent a label or discard unrelated healthy rows.
  const referenced = new Set(), contexts = [];
  for await (const f of await opendir(root)) {
    if (isContext(f.name)) { contexts.push(f.name); continue; }
    if (!isRecording(f.name)) continue;
    let dir = null;
    try {
      const context = bytes(path.join(root, f.name), 36);
      if (isContext(context)) referenced.add(context);
      dir = await findRecording(root, f.name);
    } catch { /* Report a skipped, unverified index, not its contents. */ }
    yield dir;
  }
  for (const context of contexts) {
    if (referenced.has(context)) continue;
    try {
      const dir = await findContext(root, context);
      let state;
      try { state = readState(dir); }
      catch (e) { if (e.code === 'ENOENT') continue; throw e; } // Still registering the blank context.
      if (!state.id) continue;
      // The atomic claim may have completed since our directory scan.
      yield await findRecording(root, state.id);
    } catch { yield null; }
  }
}
export function manifestSummary(dir, state) {
  try {
    const m = privateJson(path.join(dir, 'manifest.json'));
    requireThat(m.context === state.context && m.id === state.id && ['recorded','review_required'].includes(m.status) &&
      m.directory === dir && m.paths?.raw === path.join(dir,'raw.har') &&
      typeof m.capture_sha256 === 'string' && /^[a-f0-9]{64}$/.test(m.capture_sha256) &&
      m.capture_sha256 === state.capture_sha256 && Number.isSafeInteger(m.entry_count) && m.entry_count >= 0,
      'INVALID_MANIFEST');
    return m.status;
  } catch (e) { if (e.code === 'ENOENT') return null; throw e; }
}
