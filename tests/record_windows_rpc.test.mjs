import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { createConnection, createServer } from 'node:net';
import { connect } from 'node:tls';
import test from 'node:test';
import { callContext, isWindowsEndpoint, serveContext } from '../skills/har2load-record/scripts/context-rpc.mjs';

const windows = (name, fn) => test(name, { skip: process.platform !== 'win32', timeout: 25_000 }, fn);
const unavailable = { ok: false, error: 'CONTEXT_UNAVAILABLE' };
const invalid = { ok: false, error: 'INVALID_ARGUMENTS' };
const request = { op: 'status' };
const ready = { ok: true, state: { status: 'ready' } };
const DEADLINE_MS = 15_000;
const mockEndpoint = () => ({ pipe: '\\\\.\\pipe\\h2l-rpc-' + randomBytes(16).toString('hex'),
  psk: randomBytes(32).toString('hex') });

async function listener(t, dispatch = () => ready) {
  const rpc = await serveContext(dispatch);
  t.after(() => rpc.stop());
  return rpc;
}

async function fakePipe(t, handler) {
  const endpoint = mockEndpoint();
  const server = createServer(handler);
  server.listen(endpoint.pipe);
  await once(server, 'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  return endpoint;
}

test('only a canonical local pipe and a 256-bit lowercase hex PSK form a Windows endpoint', () => {
  const { pipe, psk } = mockEndpoint();
  assert.ok(isWindowsEndpoint({ pipe, psk }));
  for (const other of [null, [], pipe, {}, { pipe }, { psk }, { pipe, psk, port: 1 }, { pipe, psk: [psk] },
    { pipe: pipe.replace('\\\\.', '\\\\remote'), psk }, { pipe: '127.0.0.1:42', psk }, { pipe: pipe + '\n', psk },
    { pipe, psk: psk.slice(1) }, { pipe, psk: psk + '\n' }, { pipe: [pipe], psk },
    Object.create({ pipe, psk }), { get pipe() { throw Error('unexpected getter'); }, psk }])
    assert.equal(isWindowsEndpoint(other), false);
});

windows('one authenticated request dispatches once; replies span TLS records and retain UTF-8', async t => {
  const state = { label: 'Résumé'.repeat(10_000) };
  const calls = [];
  const { path } = await listener(t, (req, connected) => {
    calls.push({ req, connected: connected() }); return { ok: true, state };
  });
  assert.ok(isWindowsEndpoint(path));
  assert.deepEqual(await callContext(path, request), { ok: true, state });
  assert.deepEqual(await callContext(path, { extra: 'x'.repeat(8 * 1024) }), invalid);
  assert.deepEqual(calls, [{ req: request, connected: true }]);
});

windows('a stale key at another legitimate listener gets no state and does not dispatch', async t => {
  const dispatch = t.mock.fn(() => ready);
  const a = await listener(t, dispatch), b = await listener(t, dispatch);
  assert.ok(a.path.psk !== b.path.psk && a.path.pipe !== b.path.pipe);
  assert.deepEqual(await callContext({ ...b.path, psk: a.path.psk }, request), unavailable);
  assert.equal(dispatch.mock.callCount(), 0);
  assert.deepEqual(await callContext(b.path, request), ready);
  await a.stop();
  assert.deepEqual(await callContext(a.path, request), unavailable);
});

windows('a non-TLS listener receives a handshake, not the private request or the PSK', async t => {
  const chunks = [];
  const endpoint = await fakePipe(t, socket => {
    socket.once('data', chunk => { chunks.push(chunk); socket.end(); });
  });
  const label = 'synthetic-only-private-label';
  assert.deepEqual(await callContext(endpoint, { op: 'step', label }), unavailable);
  const observed = Buffer.concat(chunks);
  assert.ok(observed.length > 0);
  for (const value of [label, endpoint.psk, Buffer.from(endpoint.psk, 'hex')]) assert.ok(!observed.includes(value));
});

function openAuthenticated(path, session) {
  return connect({ path: path.pipe, ciphers: 'PSK-AES256-GCM-SHA384', minVersion: 'TLSv1.2',
    maxVersion: 'TLSv1.2', checkServerIdentity: () => undefined, session,
    pskCallback: () => ({ identity: 'h2l-rpc-v1', psk: Buffer.from(path.psk, 'hex') }) });
}

windows('consecutive connections complete fresh PSK handshakes even when offered a previous session', async t => {
  const { path } = await listener(t);
  let session;
  for (let attempt = 0; attempt < 2; attempt++) {
    const socket = openAuthenticated(path, session);
    try {
      await once(socket, 'secureConnect');
      assert.equal(socket.getProtocol(), 'TLSv1.2');
      assert.equal(socket.getCipher().name, 'PSK-AES256-GCM-SHA384');
      assert.equal(socket.isSessionReused(), false);
      session = socket.getSession();
      assert.ok(session?.length);
    } finally { socket.destroy(); }
  }
});

function lengthPrefix(length) {
  const header = Buffer.alloc(4);
  header.writeUInt32BE(length);
  return header;
}

async function sendFragments(path, chunks) {
  const client = openAuthenticated(path);
  try {
    await once(client, 'secureConnect');
    const data = [];
    client.on('data', chunk => data.push(chunk));
    const closed = new Promise(resolve => client.once('close', resolve));
    client.on('error', () => {});
    for (const chunk of chunks) client.write(chunk);
    await closed;
    return Buffer.concat(data);
  } finally { client.destroy(); }
}

windows('frame reads tolerate split headers/bodies and reject bad UTF-8 or an excessive declared size', async t => {
  const dispatch = t.mock.fn(() => ready);
  const { path } = await listener(t, dispatch);
  const data = Buffer.from(JSON.stringify(request)), header = lengthPrefix(data.length);
  for (const [parts, expected] of [
    [[header.subarray(0, 1), header.subarray(1), data.subarray(0, 1), data.subarray(1)], ready],
    [[lengthPrefix(3), Buffer.from([0x22, 0xff, 0x22])], invalid],
  ]) {
    const reply = await sendFragments(path, parts);
    assert.equal(reply.readUInt32BE(), reply.length - 4);
    assert.deepEqual(JSON.parse(reply.subarray(4)), expected);
  }
  assert.equal((await sendFragments(path, [lengthPrefix(8193)])).length, 0);
  assert.equal(dispatch.mock.callCount(), 1);
});

windows('an invalid or oversized authenticated reply is not returned as recorder state', async t => {
  for (const reply of [{ ok: false, error: 'private' }, { ok: true, state: { label: 'x'.repeat(8 * 1024 * 1024) } }]) {
    const { path } = await listener(t, () => reply);
    assert.deepEqual(await callContext(path, request), unavailable);
  }
});

function observeDeadlines(t) {
  // Capture the absolute JS deadlines, independently of TLS's native inactivity timer.
  const deadlines = [], schedule = globalThis.setTimeout;
  t.mock.method(globalThis, 'setTimeout', (callback, ms, ...args) => {
    if (ms === DEADLINE_MS) deadlines.push(callback);
    return schedule(callback, ms, ...args);
  });
  return deadlines;
}

windows('a silent listener cannot keep the client waiting beyond its connection deadline', async t => {
  let received;
  const hello = new Promise(resolve => { received = resolve; });
  const endpoint = await fakePipe(t, socket => socket.once('data', received));
  const deadlines = observeDeadlines(t);
  const pending = callContext(endpoint, request);
  await hello;
  assert.equal(deadlines.length, 1);
  deadlines[0]();
  assert.deepEqual(await pending, unavailable);
});

windows('idle pre-handshake connections are capped and expire without application dispatch', async t => {
  const dispatch = t.mock.fn(() => ready);
  const { path } = await listener(t, dispatch);
  const deadlines = observeDeadlines(t);
  const clients = Array.from({ length: 8 }, () => createConnection(path.pipe));
  t.after(() => clients.forEach(socket => socket.destroy()));
  const closed = clients.map(socket => once(socket, 'close'));
  await Promise.all(clients.map(socket => once(socket, 'connect')));
  assert.deepEqual(await callContext(path, request), unavailable);
  assert.equal(dispatch.mock.callCount(), 0);
  // Eight accepts and one outgoing call. Excess connections never acquired a TLS slot.
  assert.equal(deadlines.length, clients.length + 1);
  deadlines.forEach(expire => expire());
  await Promise.all(closed);
  assert.deepEqual(await callContext(path, request), ready);
});
