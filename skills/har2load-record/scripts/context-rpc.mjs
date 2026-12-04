// One bounded, EOF-framed exchange per owner-private Unix connection.
import { chmod, lstat, mkdtemp, rmdir } from 'node:fs/promises';
import { createConnection, createServer } from 'node:net';
import { dirname, join } from 'node:path';

const PREFIX = '/tmp/h2l-rpc-'; // Short even on Darwin; sockaddr_un has a small fixed path field.
const SOCKET = /^\/tmp\/h2l-rpc-[A-Za-z0-9]{6}\/control$/u;
const REQUEST_BYTES = 8 * 1024;
const REPLY_BYTES = 8 * 1024 * 1024;
const DEADLINE_MS = 15_000;
const MAX_CLIENTS = 8;
const unavailable = () => ({ ok: false, error: 'CONTEXT_UNAVAILABLE' });
const invalid = () => ({ ok: false, error: 'INVALID_ARGUMENTS' });

function isPrivate(info, mode) {
  return info.uid === process.getuid() && (info.mode & 0o777) === mode;
}

async function privateSocket(path) {
  if (typeof process.getuid !== 'function' || typeof path !== 'string' || !SOCKET.test(path)) return false;
  const parent = await lstat(dirname(path));
  if (!parent.isDirectory() || !isPrivate(parent, 0o700)) return false;
  const inode = await lstat(path);
  return inode.isSocket() && isPrivate(inode, 0o600);
}

function readPacket(socket, limit) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    socket.on('data', chunk => {
      size += chunk.length;
      if (size <= limit) chunks.push(chunk);
      else socket.destroy();
    });
    socket.once('error', reject);
    socket.once('close', () => reject(new Error('CONTEXT_UNAVAILABLE')));
    socket.once('end', () => {
      try { resolve(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)))); }
      catch { reject(new Error('INVALID_ARGUMENTS')); }
    });
  });
}

function deadline(socket) {
  const timer = setTimeout(() => socket.destroy(), DEADLINE_MS);
  timer.unref();
  socket.once('close', () => clearTimeout(timer));
}

async function serve(socket, dispatch) {
  deadline(socket);
  let reply;
  try { reply = await dispatch(await readPacket(socket, REQUEST_BYTES), () => !socket.destroyed); }
  catch { reply = invalid(); }
  if (!socket.destroyed) socket.end(JSON.stringify(reply));
}

function listen(server, path) {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(path, () => { server.off('error', reject); resolve(); });
  });
}

function boundedDispatch(dispatch) {
  let inFlight = 0;
  return async (...args) => {
    if (inFlight >= MAX_CLIENTS) return unavailable();
    inFlight++;
    try { return await dispatch(...args); }
    finally { inFlight--; }
  };
}

export async function serveContext(dispatch) {
  if (typeof process.getuid !== 'function') throw new Error('CONTEXT_UNAVAILABLE');
  const dir = await mkdtemp(PREFIX);
  const path = join(dir, 'control');
  const bounded = boundedDispatch(dispatch);
  const server = createServer({ allowHalfOpen: true }, socket => { void serve(socket, bounded); });
  server.maxConnections = MAX_CLIENTS;
  const stop = async () => {
    if (server.listening) server.close(); // Node unlinks the socket; existing replies may drain.
    await rmdir(dir);
  };
  try {
    if (!isPrivate(await lstat(dir), 0o700)) throw new Error();
    await listen(server, path);
    await chmod(path, 0o600);
    if (!await privateSocket(path)) throw new Error();
    return { path, stop };
  } catch {
    await stop().catch(() => {});
    throw new Error('CONTEXT_UNAVAILABLE');
  }
}

function validReply(reply) {
  return reply?.ok === true ? typeof reply.state === 'object' && reply.state !== null :
    reply?.ok === false && ['CONTEXT_UNAVAILABLE', 'INVALID_ARGUMENTS', 'ALREADY_CLAIMED',
      'CONTEXT_NOT_FRESH', 'RECORDING_MISMATCH', 'CLOCK_CONFLICT', 'CLOSE_PREPARED'].includes(reply.error);
}

export async function callContext(path, request) {
  let socket;
  try {
    const packet = JSON.stringify(request);
    if (Buffer.byteLength(packet) > REQUEST_BYTES) return invalid();
    if (!await privateSocket(path)) return unavailable();
    socket = createConnection({ path });
    deadline(socket);
    const reply = readPacket(socket, REPLY_BYTES);
    socket.end(packet);
    const parsed = await reply;
    return validReply(parsed) ? parsed : unavailable();
  } catch { return unavailable(); }
  finally { socket?.destroy(); }
}
