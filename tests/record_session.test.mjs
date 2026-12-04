import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { EventEmitter, once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import test from 'node:test';
import { promisify } from 'node:util';
import { startSession } from '../validation/record_browser/legacy_adapter/record.mjs';

const epoch = Date.UTC(2026, 0, 1);
const request = (name, offset = 0) => ({
  method: () => 'GET', url: () => `https://fixture.invalid/${name}`,
  timing: () => ({ startTime: epoch + offset }),
});
const row = r => ({ request: { method: r.method(), url: r.url() },
  startedDateTime: new Date(r.timing().startTime).toISOString() });
const get = (dir, file) => readFile(join(dir, file), 'utf8');
const read = async (dir, file) => JSON.parse(await get(dir, file));
const hash = text => createHash('sha256').update(text).digest('hex');
const absent = async (dir, file) => assert.rejects(get(dir, file), { code: 'ENOENT' });
const incomplete = /^Error: Recording incomplete;/;

async function mockAnnotation(dir) {
  await absent(dir, 'manifest.json');
  const har = await read(dir, 'raw.har');
  for (const step of (await read(dir, 'steps.json')).steps) {
    for (const i of step.entries) har.log.entries[i].comment = step.label;
  }
  await writeFile(join(dir, 'annotated.har'), JSON.stringify(har), { flag: 'wx' });
  return { capture_sha256: hash(await get(dir, 'raw.har')), steps_sha256: hash(await get(dir, 'steps.json')),
    output_sha256: hash(await get(dir, 'annotated.har')) };
}

function mockBrowser(t, context, raw, failClose) {
  return { newContext: t.mock.fn(async ({ recordHar }) => {
    assert.equal(basename(recordHar.path), 'raw.har');
    assert.equal(recordHar.mode, 'full');
    assert.equal(recordHar.content, 'embed');
    context.close = t.mock.fn(async () => {
      if (failClose) throw Error('private capture error');
      await writeFile(recordHar.path, raw);
      context.emit('close');
    });
    return context;
  }) };
}

async function fixture(t, rows, { callback = mockAnnotation, failClose } = {}) {
  const root = await mkdtemp(join(tmpdir(), 'display-session-test-'));
  t.after(() => rm(root, { force: true, recursive: true }));
  const directory = join(root, 'private');
  const context = new EventEmitter(); // No newPage(): the UI owner creates pages.
  const raw = JSON.stringify({ log: { entries: rows, version: '1.2' } }, null, 2);
  const browser = mockBrowser(t, context, raw, failClose);
  const annotate = t.mock.fn(callback);
  const options = { browser, directory, annotate };
  let time = epoch - 1000;
  const at = offset => { time = epoch + offset; };
  t.mock.method(Date, 'now', () => time);
  const session = await startSession(options);
  assert.equal(session.context, context);
  const finish = session.finish;
  session.finish = options => { at(1000); return finish(options); };
  return { directory, context, raw, options, session, at, send: r => context.emit('request', r) };
}

async function assertDigests(f, summary) {
  const files = { capture_sha256: 'raw.har', annotated_sha256: 'annotated.har',
    steps_sha256: 'steps.json', journal_sha256: 'journal.json' };
  for (const [field, name] of Object.entries(files)) {
    assert.equal(summary[field], hash(await get(f.directory, name)));
  }
  assert.equal(await get(f.directory, 'raw.har'), f.raw);
  assert.deepEqual(await read(f.directory, 'manifest.json'), summary);
  if (process.platform !== 'win32') {
    for (const name of ['', ...await readdir(f.directory)]) {
      assert.equal((await stat(join(f.directory, name))).mode & 0o077, 0);
    }
  }
}

async function driveTwoSteps(f, initial, late, poll, popup) {
  f.send(initial);
  await f.session.step('Open');
  f.send(late);
  f.at(10);
  await f.session.step('Confirm');
  f.context.emit('response', late);
  f.context.emit('page', new EventEmitter());
  f.send(popup);
  f.send(poll);
  return f.session.finish();
}

test('one context: background, popup and late response use request-start display, not proof', async t => {
  const [initial, late, poll, popup] = [request('private-initial', -1100), request('private-late'),
    request('poll', 20), request('popup', 21)];
  const f = await fixture(t, [poll, initial, popup, late].map(row));
  const result = await driveTwoSteps(f, initial, late, poll, popup);
  await assertDigests(f, result);
  assert.equal(result.status, 'recorded');
  assert.equal(result.assignment_policy, 'request_start_display_v1');
  assert.doesNotMatch(JSON.stringify(result), /private-|fixture.invalid|Open|Confirm|mark_count/);
  assert.equal(result.no_step_count, 1);
  assert.deepEqual((await read(f.directory, 'steps.json')).steps,
    [{ label: 'Open', entries: [3] }, { label: 'Confirm', entries: [0, 2] }]);
  assert.equal(f.options.browser.newContext.mock.callCount(), 1);
  assert.equal(f.context.close.mock.callCount(), 1);
  assert.deepEqual(f.options.annotate.mock.calls[0].arguments, [f.directory]);
});

test('ambiguous, unseen, no-step and conflicting rows stay unchanged at their original indices', async t => {
  const [a, b, good, unseen, conflict] = [request('dup'), request('dup'), request('good'),
    request('unseen'), request('conflict', 20)];
  const rows = [a, good, unseen, b, conflict].map(row);
  rows[4].comment = 'existing';
  const f = await fixture(t, rows);
  await f.session.step('One');
  for (const r of [a, good]) f.send(r);
  f.at(10);
  await f.session.step('Two');
  for (const r of [b, conflict]) f.send(r);
  const result = await f.session.finish();
  assert.equal(result.status, 'review_required');
  assert.equal(result.ambiguous_count, 2);
  assert.equal(result.unmatched_event_count, 2);
  assert.deepEqual((await read(f.directory, 'journal.json')).unassigned_entries,
    { ambiguous: [0, 3], unobserved: [2], no_step: [], comment_conflict: [4], boundary_conflict: [] });
  assert.deepEqual((await read(f.directory, 'annotated.har')).log.entries.map(r => r.comment),
    [undefined, 'One', undefined, undefined, 'existing']);
});

test('missing siblings or differing timestamps never use a guess or the legacy singleton fallback', async t => {
  const [a, a2, shifted, good] = [request('a'), request('a', 1), request('b'), request('good')];
  const f = await fixture(t, [a, a2, request('b', 1), good].map(row));
  await f.session.step('Step');
  [a, shifted, good].forEach(f.send);
  const result = await f.session.finish();
  assert.equal(result.ambiguous_count, 3);
  assert.deepEqual((await read(f.directory, 'steps.json')).steps, [{ label: 'Step', entries: [3] }]);
});

test('late timing data disambiguates distinct same-key requests without using HAR ordering', async t => {
  const a = request('same'), b = request('same', 2);
  const f = await fixture(t, [b, a].map(row));
  const timing = a.timing;
  a.timing = () => ({ startTime: 0 });
  await f.session.step('First');
  f.send(a);
  f.at(1);
  await f.session.step('Second');
  f.send(b);
  a.timing = timing;
  assert.equal((await f.session.finish()).status, 'recorded');
  assert.deepEqual((await read(f.directory, 'steps.json')).steps,
    [{ label: 'First', entries: [1] }, { label: 'Second', entries: [0] }]);
});

test('network-start times must agree with observed step, excluding edge ties and late deliveries', async t => {
  const traffic = [-1000, -1, 0, 1, 2, 1000, 3].map((n, i) => request(String(i), n));
  const f = await fixture(t, traffic.map(row));
  await f.session.step('First');
  f.send(traffic[0]); // Tied with opening.
  f.send(traffic[2]); // Tied with closing; request event was delivered before boundary.
  f.at(0);
  await f.session.step('Second');
  for (const i of [1, 3, 4, 5, 6]) f.send(traffic[i]);
  const summary = await f.session.finish();
  assert.equal(summary.boundary_conflict_count, 4);
  assert.equal(summary.status, 'review_required');
  const evidence = await read(f.directory, 'journal.json');
  assert.deepEqual(evidence.unassigned_entries.boundary_conflict, [0, 1, 2, 5]);
  assert.deepEqual((await read(f.directory, 'steps.json')).steps, [{ label: 'Second', entries: [3, 4, 6] }]);
});

test('delivery during close conflicts if network start was inside or tied with the recorded interval', async t => {
  for (const offset of [-1000, 0, 1000]) {
    const mapped = request('mapped'), delayed = request('late', offset), outside = request('outside', 1001);
    const f = await fixture(t, [mapped, delayed, outside].map(row));
    await f.session.step('Step');
    f.send(mapped);
    f.context.once('close', () => { f.send(delayed); f.send(outside); });
    const result = await f.session.finish();
    assert.equal(result.status, 'review_required');
    assert.equal(result.assigned_count, 1);
    assert.equal(result.boundary_conflict_count, 1);
    assert.equal(result.no_step_count, 1);
    const evidence = await read(f.directory, 'journal.json');
    assert.deepEqual(evidence.unassigned_entries.boundary_conflict, [1]);
    assert.deepEqual(evidence.unassigned_entries.no_step, [2]);
  }
});

test('wall clock rollback across steps invalidates interval membership for the session', async t => {
  const r = request('one', 5);
  const outside = request('outside', 1001);
  const f = await fixture(t, [r, outside].map(row));
  f.at(10);
  await f.session.step('One');
  f.at(0);
  await f.session.step('Two');
  f.send(r);
  f.context.once('close', () => f.send(outside));
  const result = await f.session.finish();
  assert.equal(result.status, 'review_required');
  assert.equal(result.boundary_conflict_count, 2);
  assert.equal(result.assigned_count, 0);
});

test('abort closes once, preserves raw bytes and excludes finish, even concurrently', async t => {
  const f = await fixture(t, []);
  const aborted = f.session.abort();
  await assert.rejects(f.session.finish());
  await assert.rejects(f.session.step('Late'));
  assert.deepEqual(await aborted, { status: 'aborted' });
  assert.equal(f.context.close.mock.callCount(), 1);
  assert.equal(await get(f.directory, 'raw.har'), f.raw);
  assert.equal(f.options.annotate.mock.callCount(), 0);
  await absent(f.directory, 'manifest.json');
  await assert.rejects(startSession(f.options), /New private directory/);
  assert.equal(f.options.browser.newContext.mock.callCount(), 1);
});

test('pre-cancelled or close-time cancellation flushes raw only', async t => {
  for (const phase of ['before', 'close']) {
    const r = request('one');
    const f = await fixture(t, [row(r)]);
    const controller = new AbortController();
    await f.session.step('One');
    f.send(r);
    if (phase === 'before') controller.abort();
    else f.context.once('close', () => controller.abort());
    await assert.rejects(f.session.finish({ signal: controller.signal }), incomplete);
    assert.equal(f.context.close.mock.callCount(), 1);
    assert.equal(f.options.annotate.mock.callCount(), 0);
    assert.deepEqual(await readdir(f.directory), ['raw.har']);
    assert.equal(await get(f.directory, 'raw.har'), f.raw);
  }
});

test('cancellation during an in-flight annotator never publishes a fresh manifest', async t => {
  const gate = new EventEmitter(), entered = once(gate, 'entered');
  const callback = async dir => {
    gate.emit('entered');
    await once(gate, 'resume');
    return mockAnnotation(dir);
  };
  const r = request('one');
  const f = await fixture(t, [row(r)], { callback });
  const controller = new AbortController();
  await f.session.step('One');
  f.send(r);
  const finishing = f.session.finish({ signal: controller.signal });
  await entered;
  controller.abort();
  gate.emit('resume');
  await assert.rejects(finishing, incomplete);
  assert.equal(await get(f.directory, 'raw.har'), f.raw);
  await absent(f.directory, 'manifest.json');
});

test('cancellation after manifest staging but before hardlink leaves a review-only partial', async t => {
  const f = await fixture(t, []);
  const controller = new AbortController();
  const { signal } = controller;
  const checkSignal = signal.throwIfAborted.bind(signal);
  t.mock.method(signal, 'throwIfAborted', () => {
    if (existsSync(join(f.directory, '.manifest.pending'))) controller.abort();
    checkSignal();
  });
  await f.session.step('One');
  await assert.rejects(f.session.finish({ signal }), incomplete);
  assert.ok(signal.aborted);
  assert.equal(await get(f.directory, 'raw.har'), f.raw);
  await absent(f.directory, 'manifest.json');
});

test('unexpected context close, page crash, disconnected browser or close failure excludes publication', async t => {
  for (const mode of ['closed', 'crash', 'disconnected', 'failed-close']) {
    const r = request('one');
    const f = await fixture(t, [row(r)], { failClose: mode === 'failed-close' });
    await f.session.step('One');
    f.send(r);
    if (mode === 'closed') await f.context.close();
    if (mode === 'disconnected') f.options.browser.isConnected = () => false;
    if (mode === 'crash') {
      const page = new EventEmitter();
      f.context.emit('page', page);
      page.emit('crash');
    }
    await assert.rejects(f.session.finish(), incomplete);
    assert.equal(f.options.annotate.mock.callCount(), 0);
    assert.equal(f.context.close.mock.callCount(), 1);
    await absent(f.directory, 'manifest.json');
  }
});

test('no step or invalid step excludes annotation and manifest', async t => {
  for (const mode of ['no-step', 'invalid', 'duplicate']) {
    const r = request('one');
    const f = await fixture(t, [row(r)]);
    if (mode !== 'no-step') await f.session.step('One');
    f.send(r);
    if (mode === 'invalid') await assert.rejects(f.session.step('line\nbreak'));
    if (mode === 'duplicate') await assert.rejects(f.session.step('One'));
    await assert.rejects(f.session.finish(), incomplete);
    assert.equal(await get(f.directory, 'raw.har'), f.raw);
    assert.equal(f.options.annotate.mock.callCount(), 0);
    await absent(f.directory, 'manifest.json');
  }
});

test('zero confident assignments finalize for review without inventing a CLI map or an annotated HAR', async t => {
  for (const mode of ['local-only', 'unobserved', 'ambiguous']) {
    const r = request('poll');
    const rows = { 'local-only': [], unobserved: [row(r)], ambiguous: [row(r), row(r)] };
    const f = await fixture(t, rows[mode]);
    await f.session.step('Step');
    if (mode === 'ambiguous') { f.send(r); f.send(request('poll')); }
    const result = await f.session.finish();
    assert.equal(result.status, 'review_required');
    assert.equal(result.assigned_count, 0);
    assert.equal(result.steps_sha256, null);
    assert.equal(result.annotated_sha256, null);
    assert.equal(result.capture_sha256, hash(f.raw));
    assert.equal(result.journal_sha256, hash(await get(f.directory, 'journal.json')));
    assert.deepEqual(await read(f.directory, 'manifest.json'), result);
    assert.deepEqual((await readdir(f.directory)).sort(), ['journal.json', 'manifest.json', 'raw.har']);
    assert.equal(f.options.annotate.mock.callCount(), 0);
  }
});

test('failed, missing, incorrect or input-mutating annotation cannot publish a manifest', async t => {
  for (const callback of [
    () => { throw Error('sensitive CLI error'); }, () => {},
    async dir => writeFile(join(dir, 'annotated.har'), await get(dir, 'raw.har')),
    async dir => { const r = await mockAnnotation(dir); await writeFile(join(dir, 'raw.har'), '{}'); return r; },
    async dir => { const r = await mockAnnotation(dir); await writeFile(join(dir, 'steps.json'), '{}'); return r; },
  ]) {
    const r = request('one');
    const f = await fixture(t, [row(r)], { callback });
    await f.session.step('One');
    f.send(r);
    await assert.rejects(f.session.finish(), incomplete);
    await absent(f.directory, 'manifest.json');
    await assert.rejects(f.session.abort());
  }
});

test('CLI must attest all three byte digests, including semantically equal but changed output', async t => {
  for (const key of ['capture_sha256', 'steps_sha256', 'output_sha256', 'changed-bytes', 'no-reply']) {
    const callback = async dir => {
      const reply = await mockAnnotation(dir);
      if (key === 'no-reply') return;
      if (key === 'changed-bytes') {
        await writeFile(join(dir, 'annotated.har'), `${await get(dir, 'annotated.har')}\n`);
      } else reply[key] = '0'.repeat(64);
      return reply;
    };
    const r = request('one');
    const f = await fixture(t, [row(r)], { callback });
    await f.session.step('One');
    f.send(r);
    await assert.rejects(f.session.finish(), incomplete);
    await absent(f.directory, 'manifest.json');
  }
});

test('raw/map/annotated/manifest names are never overwritten', async t => {
  for (const name of ['raw.har', 'steps.json', 'annotated.har', 'manifest.json']) {
    const r = request('one');
    const f = await fixture(t, [row(r)]);
    await writeFile(join(f.directory, name), 'untouched');
    await f.session.step('One');
    f.send(r);
    await assert.rejects(f.session.finish(), incomplete);
    assert.equal(await get(f.directory, name), 'untouched');
    if (name !== 'manifest.json') await absent(f.directory, 'manifest.json');
  }
});

test('real CLI applies digest-pinned display labels to a complete synthetic HAR', {
  skip: !process.env.HAR2LOAD_TEST_CLI,
}, async t => {
  const callback = async dir => JSON.parse((await promisify(execFile)(process.env.HAR2LOAD_TEST_CLI, [
    'annotate', join(dir, 'raw.har'), '--steps', join(dir, 'steps.json'),
    '--output', join(dir, 'annotated.har'),
  ])).stdout).data;
  const r = request('one');
  const f = await fixture(t, [row(r)], { callback });
  await f.session.step('One');
  f.send(r);
  await assertDigests(f, await f.session.finish());
  assert.equal((await read(f.directory, 'annotated.har')).log.entries[0].comment, 'One');
});
