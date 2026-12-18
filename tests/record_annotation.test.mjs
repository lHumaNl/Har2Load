import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import fsPromises, { lstat, mkdir, mkdtemp, readFile, readdir, readlink, rm, symlink, writeFile } from 'node:fs/promises';
import { syncBuiltinESMExports } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { publishAnnotation, renderAnnotation, validateHarBytes } from '../skills/har2load-record/scripts/annotation.mjs';

const digest = data => createHash('sha256').update(data).digest('hex');
const har = (entries = '{}') => Buffer.from(`{"log":{"entries":[${entries}]}}`);
const steps = (raw, rows = [{ entries: [0], label: 'x' }]) =>
  Buffer.from(JSON.stringify({ schema_version: '1.0', steps: rows, capture_sha256: digest(raw) }));
const refuses = (raw, map, code) => assert.throws(() => renderAnnotation(raw, map), { code });
const MiB = 1024 * 1024;

test('raw-only validation counts all rows and checks duplicate keys even after an empty entries array', () => {
  assert.equal(validateHarBytes(har('')), 0);
  assert.equal(validateHarBytes(har('{},null,{"comment":false},3')), 4);
  const duplicate = Buffer.from('{"log":{"entries":[]},"tail":{"key":1,"\\u006bey":2}}');
  assert.throws(() => validateHarBytes(duplicate), { code: 'HAR_DUPLICATE_KEY' });
  assert.throws(() => validateHarBytes(har('{"id":1,"\\u0069d":2}')), { code: 'HAR_DUPLICATE_KEY' });
});

test('only assigned comment byte ranges change, including escaped keys and nested decoys', () => {
  const label = '\u0416🪻 "\\/\uFEFF';
  const prefix = '\uFEFF\r\n{"decoy":{"log":{"entries":[]}}, "l\\u006fg":{"entries":[\r\n';
  const first = '{ "x":{"comment":null}, "c\\u006fmment" : "" }';
  const last = '{"n":123456789012345678901234.000000000000001e+100,"q":"\\uD800"}';
  const suffix = ',false, {"comment":"\\u0078"}]} }\r\n';
  const raw = Buffer.from(`${prefix}${first},{ \n},${last}${suffix}`);
  const map = steps(raw, [{ label, entries: [2, 0] }, { label: 'x', entries: [4, 1] }]);
  const quoted = JSON.stringify(label);
  const bytes = Buffer.from(prefix + first.replace('""', () => quoted) + ',{"comment":"x" \n},' +
    last.replace('{', () => `{"comment":${quoted},`) + suffix);
  assert.deepEqual(renderAnnotation(raw, map), { bytes, capture_sha256: digest(raw), steps_sha256: digest(map),
    output_sha256: digest(bytes), entry_count: 5, step_count: 2, assigned_count: 4, changed_count: 3 });
});

test('existing identical comments do not normalize; -0 is an integer zero', () => {
  const raw = har('{"comment":"\\u0078"}');
  const map = Buffer.from(steps(raw).toString().replace('[0]', '[-0]'));
  const { bytes, changed_count } = renderAnnotation(raw, map);
  assert.deepEqual(bytes, raw);
  assert.equal(changed_count, 0);
});

test('Python counts Unicode scalar values and considers FEFF a non-blank label', () => {
  for (const label of ['\uFEFF', '🪻'.repeat(256)]) {
    const raw = har();
    assert.equal(renderAnnotation(raw, steps(raw, [{ entries: [0], label }])).changed_count, 1);
  }
  for (const label of ['', ' \u3000', '🪻'.repeat(257), 'z\u0085', '\u2028', '\u2029', '\uD800']) {
    const raw = har();
    refuses(raw, steps(raw, [{ entries: [0], label }]), 'ANNOTATION_MAP_INVALID');
  }
});

test('map requires exact schema, unique labels and indices, and matching raw bytes', () => {
  const raw = har(), map = steps(raw).toString();
  for (const token of ['true', 'false', 'null', '0.0', '0E0', '"0"', '-1', '0, -0', '', '{}']) {
    refuses(raw, Buffer.from(map.replace('[0]', `[${token}]`)), 'ANNOTATION_MAP_INVALID');
  }
  for (const changed of [map.replace('"x"', '"x","l\\u0061bel":"x"'),
    map.replace('"steps"', '"__proto__":{},"steps"'), map.replace('"1.0"', '1.0'), '\uFEFF' + map]) {
    refuses(raw, Buffer.from(changed), 'ANNOTATION_MAP_INVALID');
  }
  for (const [label, i] of [['x', 1], ['y', 0]]) {
    refuses(raw, steps(raw, [{ label: 'x', entries: [0] }, { label, entries: [i] }]), 'ANNOTATION_MAP_INVALID');
  }
  refuses(raw, Buffer.from(map.replace('[0]', '[900719925474099300001]')), 'ANNOTATION_INDEX_INVALID');
  refuses(Buffer.concat([raw, Buffer.from(' ')]), Buffer.from(map), 'ANNOTATION_STALE');
  refuses(raw, Buffer.concat([steps(raw), Buffer.from([255])]), 'ANNOTATION_MAP_INVALID');
});

test('checks duplicates throughout the document, strictly within each object', () => {
  for (const text of ['{"log":{"entries":[{},{"q":[{"🌱":0,"\\ud83c\\udf31":1}]}]}}',
    '{"log":{"entries":[{}]},"l\\u006fg":false}', '{"log":{"entries":[{}]},"tail":{"a":1,"a":2}}']) {
    const raw = Buffer.from(text);
    refuses(raw, steps(raw), 'HAR_DUPLICATE_KEY');
  }
  const raw = har('{"__proto__":{},"a":{"a":1}},{"a":2}');
  assert.equal(renderAnnotation(raw, steps(raw)).entry_count, 2);
});

test('rejects invalid lexemes even in unassigned values and after the entries array', () => {
  for (const tail of ['01', '.1', '1e-', '1.', '"\\u0xx0"', '"\\a"', '"\n"', '[null,]', '{"a":1,}', 'tru']) {
    const raw = har(`{},${tail}`);
    refuses(raw, steps(raw), 'HAR_INVALID_JSON');
  }
  for (const text of ['{}', 'null', '{"log":[]}', '{"log":{"entries":null}}']) {
    const raw = Buffer.from(text);
    refuses(raw, steps(raw), 'HAR_INVALID_STRUCTURE');
  }
  const raw = Buffer.concat([har(), Buffer.from([255])]);
  refuses(raw, steps(raw), 'HAR_INVALID_UTF8');
});

test('default Python integer and 64-bit Decimal limits do not depend on JS floating point', () => {
  for (const token of ['9'.repeat(4300), '1e1000', '1e-1999999999999999997', '0.1e1000000000000000000']) {
    const raw = har(`{},${token}`);
    assert.deepEqual(renderAnnotation(raw, steps(raw)).bytes, har(`{"comment":"x"},${token}`));
  }
  for (const token of ['9'.repeat(4301), '12e999999999999999999', '1e-1999999999999999998']) {
    const raw = har(`{},${token}`);
    refuses(raw, steps(raw), 'HAR_INVALID_JSON');
  }
  for (const token of ['Infinity', '-Infinity', 'NaN']) {
    const raw = har(`{},${token}`);
    refuses(raw, steps(raw), 'HAR_NONFINITE_NUMBER');
  }
});

test('fails closed outside recording navigation limits', () => {
  const deep = har(`{},${'['.repeat(1024)}0${']'.repeat(1024)}`);
  refuses(deep, steps(deep), 'HAR_INVALID_JSON');
  const crowded = har('{}' + ',0'.repeat(65536));
  refuses(crowded, steps(crowded), 'HAR_ENTRY_LIMIT');
});

test('refuses non-object assignments and conflicting existing comments without disclosing values', () => {
  const raw = har('false');
  refuses(raw, steps(raw), 'ANNOTATION_ENTRY_INVALID');
  for (const value of ['null', 'false', '0', '[]', '{}', '" "', '"private-value"']) {
    const other = har(`{},{"comment":${value}}`);
    const map = steps(other, [{ label: 'private-label', entries: [0, 1] }]);
    assert.throws(() => renderAnnotation(other, map), e =>
      e.code === 'ANNOTATION_COMMENT_CONFLICT' && !e.message.includes('private'));
  }
});

test('byte and step ceilings reject oversized inputs and expansion past the HAR ceiling', () => {
  const raw = har();
  refuses(raw, Buffer.alloc(MiB + 1), 'INPUT_TOO_LARGE');
  refuses(Buffer.alloc(64 * MiB + 1), steps(raw), 'INPUT_TOO_LARGE');
  const full = Buffer.alloc(64 * MiB, 32);
  raw.copy(full);
  refuses(full, steps(full), 'ANNOTATION_LIMIT');
  const rows = Array.from({ length: 4097 }, (_, i) => ({ label: `s${i}`, entries: [i] }));
  refuses(raw, steps(raw, rows), 'ANNOTATION_MAP_INVALID');
});

test('publish exclusively claims one private destination without hard links', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'h2l-annotate-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const dest = join(dir, 'result');
  const unavailable = t.mock.method(fsPromises, 'link', () => { throw new Error('unsupported'); });
  let results;
  try {
    syncBuiltinESMExports();
    results = await Promise.allSettled(['first', 'second'].map(s => publishAnnotation(dest, Buffer.from(s))));
    assert.equal(unavailable.mock.callCount(), 0);
  } finally {
    unavailable.mock.restore();
    syncBuiltinESMExports();
  }
  const winner = results.findIndex(r => r.status === 'fulfilled');
  assert.notEqual(winner, -1);
  assert.equal(results[1 - winner].reason.code, 'ANNOTATION_DESTINATION_EXISTS');
  assert.equal(await readFile(dest, 'utf8'), ['first', 'second'][winner]);
  if (process.platform !== 'win32') assert.equal((await lstat(dest)).mode & 0o077, 0);
  assert.deepEqual(await readdir(dir), ['result']);
});

test('publish refuses live and dangling symlinks, with fixed diagnostics', { skip: process.platform === 'win32' }, async t => {
  const dir = await mkdtemp(join(tmpdir(), 'h2l-annotate-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const target = join(dir, 'private-target'), dest = join(dir, 'private-link');
  await symlink(target, dest);
  for (const live of [false, true]) {
    if (live) await writeFile(target, 'sentinel');
    await assert.rejects(publishAnnotation(dest, Buffer.from('x')), { code: 'ANNOTATION_DESTINATION_EXISTS' });
    assert.equal(await readlink(dest), target);
    if (live) assert.equal(await readFile(target, 'utf8'), 'sentinel');
    else await assert.rejects(lstat(target), { code: 'ENOENT' });
  }
  await assert.rejects(publishAnnotation(join(target, 'x'), Buffer.from('x')),
    { code: 'ANNOTATION_WRITE_FAILED', message: 'Could not publish the output file.' });
});

test('output follows the actual destination parent, not a lexically collapsed alias', { skip: process.platform === 'win32' }, async t => {
  const dir = await mkdtemp(join(tmpdir(), 'h2l-annotate-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  await mkdir(join(dir, 'real', 'child'), { recursive: true });
  await mkdir(join(dir, 'real', 'output'));
  await symlink(join(dir, 'real', 'child'), join(dir, 'alias'));
  const bytes = Buffer.from('sentinel');
  await publishAnnotation(`${dir}/alias/../output/test.har`, bytes);
  assert.deepEqual(await readFile(join(dir, 'real', 'output', 'test.har')), bytes);
});
