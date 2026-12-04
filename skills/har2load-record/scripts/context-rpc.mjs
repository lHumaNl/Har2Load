// One bounded exchange per connection: owner-private Unix socket or PSK-authenticated pipe.
import { constants, randomBytes } from 'node:crypto';
import { chmod, lstat, mkdtemp, rmdir } from 'node:fs/promises';
import { createConnection, createServer } from 'node:net';
import { dirname, join } from 'node:path';

const PREFIX = '/tmp/h2l-rpc-'; // Short even on Darwin; sockaddr_un has a small fixed path field.
const SOCKET = /^\/tmp\/h2l-rpc-[A-Za-z0-9]{6}\/control$/u;
const REQUEST_BYTES = 8 * 1024;
const REPLY_BYTES = 8 * 1024 * 1024;
const DEADLINE_MS = 15_000;
const MAX_CLIENTS = 8;
const PIPE_PREFIX = '\\\\.\\pipe\\h2l-rpc-';
const PIPE_SUFFIX = /^[a-f0-9]{32}$/u;
const PSK_HEX = /^[a-f0-9]{64}$/u;
const PSK_BYTES = 32;
const PIPE_ID_BYTES = 16;
const PSK_IDENTITY = 'h2l-rpc-v1'; // Public protocol identifier, not the credential.
const FRAME_HEADER = 4;
const TLS_VERSION = 'TLSv1.2';
const CIPHER = 'PSK-AES256-GCM-SHA384';
const tlsOptions = { minVersion: TLS_VERSION, maxVersion: TLS_VERSION, ciphers: CIPHER,
  enableTrace: false, secureOptions: constants.SSL_OP_NO_TICKET | constants.SSL_OP_NO_RENEGOTIATION };
const unavailable = () => ({ ok: false, error: 'CONTEXT_UNAVAILABLE' });
const invalid = () => ({ ok: false, error: 'INVALID_ARGUMENTS' });

// Only this JSON shape belongs in the private registry; never pass it to logging or to a page.
export function isWindowsEndpoint(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Reflect.ownKeys(value).length !== 2)
    return false;
  const prototype = Object.getPrototypeOf(value);
  if (prototype !== Object.prototype && prototype !== null) return false;
  const own = name => {
    const field = Object.getOwnPropertyDescriptor(value, name);
    return field?.enumerable ? field.value : undefined;
  };
  const pipe = own('pipe'), psk = own('psk');
  return typeof pipe === 'string' && pipe.startsWith(PIPE_PREFIX) &&
    PIPE_SUFFIX.test(pipe.slice(PIPE_PREFIX.length)) && typeof psk === 'string' && PSK_HEX.test(psk);
}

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

const decode = bytes => JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));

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
      try { resolve(decode(Buffer.concat(chunks))); }
      catch { reject(new Error('INVALID_ARGUMENTS')); }
    });
  });
}

// Named pipes cannot rely on Unix half-close. A u32be length precedes exactly one UTF-8 JSON body.
function readExactly(socket, length) {
  let readable, failed;
  return new Promise((resolve, reject) => {
    failed = () => reject(new Error('CONTEXT_UNAVAILABLE'));
    readable = () => {
      const bytes = socket.read(length);
      if (bytes?.length === length) { socket.off('readable', readable); resolve(bytes); }
      else if (bytes || socket.destroyed || socket.readableEnded) failed();
    };
    socket.once('close', failed).once('error', failed).once('end', failed);
    socket.on('readable', readable);
    readable();
  }).finally(() => {
    socket.off('readable', readable).off('close', failed).off('error', failed).off('end', failed);
  });
}

async function readFrame(socket, limit) {
  const length = (await readExactly(socket, FRAME_HEADER)).readUInt32BE();
  if (!length || length > limit) { socket.destroy(); throw new Error('INVALID_ARGUMENTS'); }
  return decode(await readExactly(socket, length));
}

function frame(text, limit) {
  const size = Buffer.byteLength(text);
  if (!size || size > limit) throw new Error('INVALID_ARGUMENTS');
  const bytes = Buffer.allocUnsafe(FRAME_HEADER + size);
  bytes.writeUInt32BE(size);
  bytes.write(text, FRAME_HEADER);
  return bytes;
}

function deadline(socket) {
  const timer = setTimeout(() => socket.destroy(), DEADLINE_MS);
  timer.unref();
  socket.once('close', () => clearTimeout(timer));
}

async function serve(socket, dispatch, framed = false) {
  if (!framed) deadline(socket); // Pipe lifetime is timed from accept, before TLS.
  const read = framed ? readFrame : readPacket;
  let reply;
  try { reply = await dispatch(await read(socket, REQUEST_BYTES), () => !socket.destroyed); }
  catch { reply = invalid(); }
  if (socket.destroyed) return;
  try {
    const text = JSON.stringify(reply);
    socket.end(framed ? frame(text, REPLY_BYTES) : text);
  } catch { socket.destroy(); }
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

function authenticated(socket) {
  // Only a fresh Finished exchange under the listener-specific PSK authorizes RPC bytes.
  return socket.getProtocol() === TLS_VERSION && socket.getCipher()?.name === CIPHER && !socket.isSessionReused();
}

async function serveWindows(dispatch) {
  const { createServer: createTlsServer } = await import('node:tls');
  const key = randomBytes(PSK_BYTES);
  const pipe = PIPE_PREFIX + randomBytes(PIPE_ID_BYTES).toString('hex');
  const server = createTlsServer({ ...tlsOptions, handshakeTimeout: DEADLINE_MS,
    pskCallback: (_, identity) => server.listening && identity === PSK_IDENTITY ? key : null }, socket => {
    socket.on('error', () => socket.destroy());
    if (!server.listening || !authenticated(socket)) return socket.destroy();
    void serve(socket, dispatch, true);
  });
  server.maxConnections = MAX_CLIENTS; // Includes sockets still negotiating TLS.
  server.on('connection', deadline); // Absolute, not reset by partial handshake or application bytes.
  await listen(server, pipe);
  return { path: { pipe, psk: key.toString('hex') }, stop: async () => {
    if (server.listening) server.close();
  } };
}

async function servePosix(dispatch) {
  if (typeof process.getuid !== 'function') throw new Error('CONTEXT_UNAVAILABLE');
  const dir = await mkdtemp(PREFIX);
  const path = join(dir, 'control');
  const server = createServer({ allowHalfOpen: true }, socket => { void serve(socket, dispatch); });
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

export async function serveContext(dispatch) {
  const bounded = boundedDispatch(dispatch);
  if (process.platform !== 'win32') return servePosix(bounded);
  try { return await serveWindows(bounded); } catch { throw new Error('CONTEXT_UNAVAILABLE'); }
}

async function callWindows(endpoint, packet) {
  if (!isWindowsEndpoint(endpoint)) throw new Error('CONTEXT_UNAVAILABLE');
  const key = Buffer.from(endpoint.psk, 'hex');
  const path = endpoint.pipe;
  const { connect } = await import('node:tls');
  const socket = connect({ ...tlsOptions, path, rejectUnauthorized: true,
    // PSK-only suite has no hostname certificate. TLS Finished authenticates the peer.
    checkServerIdentity: () => undefined, pskCallback: () => ({ identity: PSK_IDENTITY, psk: key }) });
  deadline(socket);
  try {
    await new Promise((resolve, reject) => {
      socket.once('secureConnect', resolve).once('error', reject);
      socket.once('close', () => reject(new Error('CONTEXT_UNAVAILABLE')));
    });
    if (!authenticated(socket)) throw new Error('CONTEXT_UNAVAILABLE');
    socket.write(frame(packet, REQUEST_BYTES));
    return await readFrame(socket, REPLY_BYTES);
  } finally { socket.destroy(); }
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
    if (process.platform === 'win32') {
      const reply = await callWindows(path, packet);
      return validReply(reply) ? reply : unavailable();
    }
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
