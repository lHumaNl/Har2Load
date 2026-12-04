import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm, truncate, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../skills/har2load-record/scripts/check-bodies.mjs', import.meta.url));
const hash = data => createHash('sha256').update(data).digest('hex');
const har = entries => `${JSON.stringify({ log: { entries } }, null, 2)}\n`;
const row = (content, response = {}, entry = {}) => ({
  request: { url: 'https://private-fixture.invalid', method: 'GET' },
  time: 4, timings: { send: 0, wait: 3, receive: 1 },
  response: { status: 200, httpVersion: 'HTTP/2', bodySize: -1, content, ...response }, ...entry,
});

function run(args, exit) {
  const { stdout, stderr, status } = spawnSync(process.execPath, [script, ...args], { encoding: 'utf8' });
  assert.equal(stderr, '');
  assert.equal(status, exit);
  assert.doesNotMatch(stdout, /private-fixture|PRIVATE_TOKEN/);
  return JSON.parse(stdout);
}

async function fixture(t) {
  const dir = await mkdtemp(join(tmpdir(), 'private-fixture-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const path = join(dir, 'raw.har');
  async function check(bytes, exit) {
    await writeFile(path, bytes);
    const report = run([path], exit);
    assert.equal(report.capture_sha256, hash(bytes));
    assert.deepEqual(await readFile(path), Buffer.from(bytes));
    assert.deepEqual(await readdir(dir), ['raw.har']);
    return report;
  }
  return { path, check };
}

async function review(t, entries, reasons) {
  const { check } = await fixture(t);
  const report = await check(har(entries), 3);
  assert.equal(report.status, 'review_required');
  assert.equal(report.entry_count, entries.length);
  assert.equal(report.gap_count, reasons.length);
  assert.deepEqual(report.issues, reasons.slice(0, 32).map((reason, index) => ({ index, reason })));
}

test('finite embedded responses, HTTP errors, empty strings and bodyless semantics', async t => {
  const { check } = await fixture(t);
  const entries = [
    row({ size: 2, text: '{}' }, { status: 404, httpVersion: 'HTTP/3' }),
    row({ size: 1, mimeType: 'text/plain; charset=iso-8859-1', text: 'é' }),
    row({ size: 3, encoding: 'base64', text: '/wAB' }, { bodySize: 23 }),
    row({ size: 0, text: '' }), row({ size: 0 }, { bodySize: 0 }),
    ...[101, 199, 204, 205, 304].map(status => row({ size: 0 }, { status })),
    row(undefined, { headers: [{ name: 'Content-Length', value: '800' }] }, { request: { method: 'HEAD' } }),
  ];
  assert.deepEqual(await check(har(entries), 0), { status: 'ok', entry_count: entries.length,
    gap_count: 0, issues: [], capture_sha256: hash(har(entries)) });
});

test('mock request-only row, unfinished placeholder, failed response with text, and missing status', async t => {
  await review(t, [
    { request: { url: 'https://private-fixture.invalid', method: 'GET' } },
    row({ size: 0 }, { bodySize: 0 }, { time: -1 }),
    row({ size: 3, text: 'yes' }, { _failureText: 'PRIVATE_TOKEN' }),
    row({ size: 0 }, { status: undefined }, { request: { method: 'HEAD' } }),
    row({ size: 0 }, { status: 0 }),
    row({ size: 0 }, { bodySize: 0 }, { timings: { send: 0, wait: 2, receive: -1 } }),
    row({ size: 0 }, { bodySize: -1 }), row({ size: 3 }),
  ], ['unknown_status', 'unconfirmed_empty', 'failed_request', 'unknown_status',
    'unknown_status', 'unconfirmed_empty', 'unconfirmed_empty', 'missing_text']);
});

test('malformed bodies and contradictions never become a bodyless success', async t => {
  const encoded = text => row({ size: 1, encoding: 'base64', text });
  await review(t, [encoded('!!!!'), encoded('YQ'), encoded('YR=='), encoded('YQ==\n'),
    encoded('YWJj'), row({ size: 5, text: '' }), row({ size: 0, text: 'x' }),
    row({ size: 2, mimeType: 'text/plain; charset=utf-8', text: 'abc' }),
    row({ size: 2, text: 'xx' }, { status: 204 }), row({ text: null }),
    row({ size: 0, text: '', encoding: 'PRIVATE_TOKEN' }), row({ size: -2, text: '' }),
    row({ size: 0, _file: '/private-fixture' }, { bodySize: 0 }),
    row({ size: 0 }, { bodySize: 0, headers: [{ name: 'content-length', value: '9' }] }),
  ], [...Array(4).fill('invalid_base64'), ...Array(4).fill('size_mismatch'), 'bodyless_conflict',
    'invalid_text', 'unknown_encoding', 'invalid_size', 'external_content', 'unconfirmed_empty']);
});

test('counts all affected rows but previews only the first 32 zero-based indices', async t => {
  await review(t, Array(38).fill(null), Array(38).fill('unknown_status'));
});

test('the recorder row limit itself is allowed and the entire array is audited', async t => {
  const { check } = await fixture(t);
  const report = await check(har(Array(65536).fill(null)), 3);
  assert.equal(report.entry_count, 65536);
  assert.equal(report.gap_count, 65536);
  assert.equal(report.issues.length, 32);
});

test('empty capture needs review without inventing an affected index', async t => {
  await review(t, [], []);
});

test('identity length conflicts are indexed; encoded wire lengths are not decoded sizes', async t => {
  const { check } = await fixture(t);
  const headers = [{ name: 'CONTENT-LENGTH', value: '38' }];
  const empty = { size: 0, text: '' };
  const rows = [
    row(empty, { bodySize: 38, headers: [...headers, { name: 'Content-Encoding', value: 'gzip' }] }),
    row(empty, { headers }), row(empty, { bodySize: 38, headers: [] }),
    row({ size: 7, text: 'PRIVATE' }, { headers }),
    row(empty, { headers }, { cache: { beforeRequest: {} } }),
    row(empty, { headers: [...headers, { name: 'Transfer-Encoding', value: 'chunked' }] }),
    row({ size: 0, text: '', encoding: 'base64' }, {}, { timings: { receive: -1 } }),
    row(empty, {}, { time: -1 }),
  ];
  const report = await check(har(rows), 3);
  assert.equal(report.gap_count, 5);
  assert.deepEqual(report.issues, [
    ...[1, 2, 3].map(index => ({ index, reason: 'size_mismatch' })),
    ...[6, 7].map(index => ({ index, reason: 'unconfirmed_empty' })),
  ]);
});

test('invalid input, row budget and malformed UTF-8 get value-free invalid reports', async t => {
  const { check } = await fixture(t);
  const invalidUtf8 = Buffer.concat([Buffer.from('{"log":{"entries":[]},"x":"'), Buffer.of(255), Buffer.from('"}')]);
  for (const bytes of ['PRIVATE_TOKEN', '{"log":{}}', invalidUtf8, har(Array(65537).fill(null))]) {
    const result = await check(bytes, 2);
    assert.equal(result.status, 'invalid');
    assert.deepEqual(result.issues, []);
  }
});

test('escaped duplicate entries cannot hide a missing body from the offline audit', async t => {
  const { check } = await fixture(t);
  const valid = JSON.stringify(row({size:1,text:'x'}));
  const raw = '{"log":{"entries":[{}],"entri\\u0065s":[' + valid + ']}}';
  const result = await check(raw, 2);
  assert.equal(result.status, 'invalid');
  assert.deepEqual(result.issues, []);
});

test('rejects missing/relative/extra paths, nonfiles and oversize inputs before hashing', async t => {
  const { path } = await fixture(t);
  await writeFile(path, '');
  await truncate(path, 64 * 1024 * 1024 + 1);
  for (const args of [[], ['private-fixture'], [path, path], [join(path, '..')], [path]]) {
    assert.deepEqual(run(args, 2), { status: 'invalid', entry_count: null, gap_count: null,
      issues: [], capture_sha256: null });
  }
});
