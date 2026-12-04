import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { mkdtemp, readFile, readdir, rm, stat, truncate, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { recordUC } from '../validation/record_browser/legacy_adapter/record.mjs';

const epoch = Date.UTC(2026, 0, 1);
const req = (name, offset = 0) => ({
  method: () => 'GET', url: () => `https://fixture.invalid/${name}`,
  timing: () => ({ startTime: epoch + offset }),
});
const entry = r => ({
  request: { url: r.url(), method: r.method() },
  startedDateTime: new Date(r.timing().startTime).toISOString(),
});
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const readJson = async (dir, file) => JSON.parse(await readFile(join(dir, file), 'utf8'));

async function fixture(t, entries, finalize) {
  const root = await mkdtemp(join(tmpdir(), 'har2load-recorder-test-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const directory = join(root, 'private');
  const path = join(directory, 'raw.har');
  const context = new EventEmitter();
  context.newPage = async () => ({});
  context.close = t.mock.fn(async () => {
    context.emit('close');
    await writeFile(path, JSON.stringify({ log: { entries } }));
    await finalize?.(path);
  });
  const browser = { newContext: t.mock.fn(async opts => {
    assert.deepEqual(opts, { recordHar: { path, mode: 'full', content: 'embed' } });
    return context;
  }) };
  return { directory, context, browser, record: run => recordUC({ browser, directory, run }) };
}

test('writes digest-pinned original indices, not event order; journals no traffic or results', async t => {
  const [a, b, poll] = ['private-first', 'private-second', 'unmarked'].map(name => req(name));
  const entries = [entry(b), entry(poll), entry(a)];
  const f = await fixture(t, entries);
  const result = await f.record(async ({ context, step }) => {
    await step('01 Open', async mark => {
      for (const r of [a, poll, b]) context.emit('request', r);
      mark(a);
      mark(b);
      return { body: 'private-output' };
    });
  });
  await assertComplete(f, result, entries);
  const map = await readJson(f.directory, 'steps.json');
  assert.deepEqual(map, { schema_version: '1.0', capture_sha256: result.capture_sha256,
    steps: [{ label: '01 Open', entries: [0, 2] }] });
  assert.equal(result.unassigned_count, 1);
});

async function assertComplete(f, result, entries) {
  assert.equal(result.status, 'recorded');
  assert.equal(f.context.close.mock.callCount(), 1);
  const raw = await readFile(join(f.directory, 'raw.har'));
  assert.deepEqual(JSON.parse(raw).log.entries, entries);
  assert.equal(result.capture_sha256, hash(raw));
  assert.equal(result.steps_sha256, hash(await readFile(join(f.directory, 'steps.json'))));
  assert.deepEqual(await readJson(f.directory, 'manifest.json'), result);
  const journal = await readJson(f.directory, 'journal.json');
  assert.equal(journal.steps[0].outcome, 'completed');
  assert.ok(journal.steps[0].started_at && journal.steps[0].ended_at);
  assert.doesNotMatch(JSON.stringify([result, journal]), /private-|fixture\.invalid/);
  if (process.platform === 'win32') return;
  for (const file of ['', ...await readdir(f.directory)]) {
    assert.equal((await stat(join(f.directory, file))).mode & 0o077, 0);
  }
}

test('missed, unmarked and late prior-step requests do not become assignments', async t => {
  const [late, other, proven] = ['late', 'never-seen', 'proven'].map(name => req(name));
  const f = await fixture(t, [entry(other), entry(late), entry(proven)]);
  const result = await f.record(async ({ context, step }) => {
    await step('01 Start', () => { context.emit('request', late); });
    await step('02 Confirm', mark => {
      context.emit('request', proven);
      for (const r of [late, other, proven]) mark(r);
    });
  });
  assert.equal(result.status, 'review_required');
  assert.equal(result.unresolved_mark_count, 2);
  assert.equal(result.ambiguous_mark_count, 0);
  assert.equal(result.step_count, 2);
  assert.deepEqual((await readJson(f.directory, 'steps.json')).steps,
    [{ label: '02 Confirm', entries: [2] }]);
  assert.deepEqual((await readJson(f.directory, 'journal.json')).steps.map(s => s.assigned_count), [0, 1]);
});

test('duplicates on either side, repeat claims and same-ms collisions remain unassigned', async t => {
  const [a, b, c, d, e] = ['a', 'b', 'c', 'd', 'e'].map(name => req(name));
  const f = await fixture(t, [a, a, b, c, d, d, e].map(entry));
  const result = await f.record(async ({ context, step }) => {
    await step('01 Submit', mark => {
      for (const r of [a, b, req('b'), c, d, req('d', 0.25), e]) context.emit('request', r);
      for (const r of [a, b, c, c, d, e]) mark(r);
    });
    await step('02 Finish', mark => mark(e));
  });
  assert.equal(result.status, 'review_required');
  assert.equal(result.unresolved_mark_count, 7);
  assert.equal(result.ambiguous_mark_count, 7);
  assert.equal(result.steps_sha256, null);
  assert.equal(result.assigned_count, 0);
  assert.deepEqual((await readdir(f.directory)).sort(), ['journal.json', 'manifest.json', 'raw.har']);
});

test('uses exact singleton method/URL when clocks differ; repeated keys need final timings', async t => {
  const [final, mismatch, verb, query] = ['f', 'm', 'v', 'q'].map(name => req(name));
  const sibling = req('f', 10);
  const entries = [entry(final), entry(req('m', 1)), entry(verb), entry(req('q?more')), entry(sibling)];
  entries[2].request.method = 'get';
  const f = await fixture(t, entries);
  final.timing = () => ({ startTime: 0 });
  const result = await f.record(async ({ context, step }) => {
    await step('01', mark => {
      context.emit('request', sibling);
      for (const r of [final, mismatch, verb, query]) { context.emit('request', r); mark(r); }
      final.timing = () => ({ startTime: epoch });
    });
  });
  assert.equal(result.unresolved_mark_count, 2);
  assert.equal(result.singleton_fallback_count, 1);
  assert.deepEqual((await readJson(f.directory, 'steps.json')).steps, [{ label: '01', entries: [0, 1] }]);
});

test('a shifted, untimed, missing event or missing HAR sibling blocks the entire repeated key', async t => {
  for (const variant of ['shifted', 'untimed', 'missing-event', 'missing-row']) {
    const [markMe, sibling] = [req('same'), req('same', 3)];
    const rows = [entry(markMe), entry(req('same', variant === 'shifted' ? 4 : 3))];
    if (variant === 'untimed') sibling.timing = () => ({ startTime: 0 });
    if (variant === 'missing-row') rows.pop();
    const f = await fixture(t, rows);
    const result = await f.record(({ context, step }) => step('01', mark => {
      context.emit('request', markMe);
      if (variant !== 'missing-event') context.emit('request', sibling);
      mark(markMe);
    }));
    assert.equal(result.steps_sha256, null, variant);
    assert.equal(result.singleton_fallback_count, 0, variant);
    assert.equal(result.unresolved_mark_count, 1, variant);
  }
});

test('failed callback is value-free and closes once, even if run catches the error', async t => {
  const f = await fixture(t, []);
  await assert.rejects(f.record(async ({ step }) => {
    await step('01', () => { throw Error('private-output'); }).catch(() => {});
  }), /^Error: Recording failed;/);
  assert.deepEqual(await readJson(f.directory, 'manifest.json'), { status: 'failed' });
  assert.equal(f.context.close.mock.callCount(), 1);
  const row = (await readJson(f.directory, 'journal.json')).steps[0];
  assert.equal(row.outcome, 'failed');
  assert.doesNotMatch(JSON.stringify(row), /private-output/);
});

test('close failure and oversized finalized HAR never receive a map', async t => {
  for (const finalize of [
    () => { throw Error('private-close'); }, path => truncate(path, 64 * 1024 * 1024 + 1),
  ]) {
    const f = await fixture(t, [], finalize);
    await assert.rejects(f.record(async () => {}), /^Error: Recording failed;/);
    assert.deepEqual(await readJson(f.directory, 'manifest.json'), { status: 'failed' });
    assert.ok(!(await readdir(f.directory)).includes('steps.json'));
  }
});

test('overlapping steps, duplicate/invalid labels and request cap latch failure', async t => {
  for (const run of [
    ({ step }) => step('01', () => step('02', () => {}).catch(() => {})),
    async ({ step }) => { await step('01', () => {}); await step('01', () => {}); },
    async ({ step }) => { for (let i = 0; i <= 4096; i++) await step(String(i), () => {}); },
    ({ step }) => step('line\nbreak', () => {}),
    ({ context }) => { for (let i = 0; i <= 65536; i++) context.emit('request', {}); },
  ]) {
    const f = await fixture(t, []);
    await assert.rejects(f.record(run), /^Error: Recording failed;/);
    assert.equal(f.context.close.mock.callCount(), 1);
    assert.deepEqual(await readJson(f.directory, 'manifest.json'), { status: 'failed' });
  }
});

test('rejects oversize map as a whole rather than silently truncating it', async t => {
  const requests = Array.from({ length: 2048 }, (_, i) => req('repeated', i));
  const f = await fixture(t, requests.map(entry));
  await assert.rejects(f.record(async ({ context, step }) => {
    for (const [i, r] of requests.entries()) {
      await step(`${i}${'✓'.repeat(250)}`, mark => { context.emit('request', r); mark(r); });
    }
  }), /^Error: Recording failed;/);
  assert.deepEqual(await readJson(f.directory, 'manifest.json'), { status: 'failed' });
  assert.ok(!(await readdir(f.directory)).includes('steps.json'));
});

test('no overwrite, no new context for existing destination, no map when nothing marked', async t => {
  const f = await fixture(t, []);
  const first = await f.record(async ({ step }) => { await step('01', async () => {}); });
  assert.equal(first.status, 'review_required');
  assert.equal(first.steps_sha256, null);
  await assert.rejects(f.record(async () => {}), /^Error: New private directory required/);
  assert.equal(f.browser.newContext.mock.callCount(), 1);
  assert.deepEqual(await readJson(f.directory, 'manifest.json'), first);
});
