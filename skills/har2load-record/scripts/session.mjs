// Interactive mode records display buckets, never claims which action caused traffic.
import { chmod, link, lstat, mkdir, mkdtemp, readFile, rmdir, unlink, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { MAX_REQUESTS, MAX_STEPS, MiB, PRIVATE_FILE, check, checkRenderedSize, digest,
  indexTraffic, json, publishManifest, readCapture, reconciled, validLabel } from './record.mjs';

const POLICY = 'request_start_display_v1';
const failure = () => new Error('Recording incomplete; preserve the private directory.');

class DisplayJournal {
  requests = new Map();
  steps = new Map();
  active = null;
  invalid = false;
  ordered = true;
  firstBoundary = null;
  lastBoundary = -Infinity;

  observe = request => {
    if (this.requests.size >= MAX_REQUESTS || this.requests.has(request)) this.invalid = true;
    else this.requests.set(request, this.active);
  };

  end() {
    const time = Date.now();
    this.firstBoundary ??= time;
    if (time < this.lastBoundary) this.ordered = false;
    this.lastBoundary = time;
    const stamp = new Date(time).toISOString();
    if (this.active) this.active.ended_at = stamp;
    this.active = null;
    return stamp;
  }

  begin(label) {
    if (this.steps.size >= MAX_STEPS || !validLabel(label) || this.steps.has(label)) this.invalid = true;
    check(!this.invalid);
    const stamp = this.end();
    this.active = { label, started_at: stamp, assigned_count: 0 };
    this.steps.set(label, this.active);
    return { step_count: this.steps.size };
  }
}

function intervalStatus(step, time, journal) {
  if (!journal.ordered) return 'boundary_conflict';
  // Steps are contiguous; a delivery without an active step must start strictly outside their union.
  if (!step) return time < journal.firstBoundary || time > journal.lastBoundary ? 'no_step' : 'boundary_conflict';
  return time > Date.parse(step.started_at) && time < Date.parse(step.ended_at) ? null : 'boundary_conflict';
}

function classify(group, stamp, indices, entries, result) {
  if (!group.events.size) return 'unobserved';
  // An untimed/missing/shifted sibling can be the counterpart. No ordering or clock fallback.
  if (!group.exact || indices.length !== 1) return 'ambiguous';
  result.matched++;
  const [step] = group.events.get(stamp);
  // Delivery can lag network start. Both observations must agree away from millisecond ties.
  const reason = intervalStatus(step, Date.parse(stamp), result.journal);
  if (reason) return reason;
  const [index] = indices;
  const { comment } = entries[index];
  if (comment !== undefined && comment !== '' && comment !== step.label) return 'comment_conflict';
  result.mapped.get(step.label).push(index);
  step.assigned_count++;
  return null;
}

function assignments(entries, journal) {
  const mapped = new Map([...journal.steps.keys()].map(label => [label, []]));
  const unassigned = { ambiguous: [], unobserved: [], no_step: [], comment_conflict: [], boundary_conflict: [] };
  const result = { mapped, matched: 0, journal };
  for (const group of indexTraffic(entries, journal.requests).values()) {
    group.exact = reconciled(group.events, group.rows);
    for (const [stamp, indices] of group.rows) {
      const reason = classify(group, stamp, indices, entries, result);
      if (reason) for (const index of indices) unassigned[reason].push(index);
    }
  }
  const ascending = (a, b) => a - b;
  for (const indices of Object.values(unassigned)) indices.sort(ascending);
  const steps = [...mapped].filter(([, indices]) => indices.length)
    .map(([label, indices]) => ({ label, entries: indices.sort(ascending) }));
  return { steps, unassigned, unmatched: journal.requests.size - result.matched };
}

async function writeJournal(dir, journal, mapping) {
  const evidence = json({ assignment_policy: POLICY, steps: [...journal.steps.values()],
    unassigned_entries: mapping.unassigned, unmatched_event_count: mapping.unmatched });
  await writeFile(join(dir, 'journal.json'), evidence, PRIVATE_FILE);
  return digest(evidence);
}

function counts(journal, { steps, unassigned, unmatched }, total) {
  const assigned = steps.reduce((sum, step) => sum + step.entries.length, 0);
  const review = unmatched || total - assigned !== unassigned.no_step.length || steps.length !== journal.steps.size;
  return { status: review ? 'review_required' : 'recorded', assignment_policy: POLICY,
    step_count: journal.steps.size, mapped_step_count: steps.length, entry_count: total,
    assigned_count: assigned, unassigned_count: total - assigned, unmatched_event_count: unmatched,
    ambiguous_count: unassigned.ambiguous.length, unobserved_count: unassigned.unobserved.length,
    no_step_count: unassigned.no_step.length, comment_conflict_count: unassigned.comment_conflict.length,
    boundary_conflict_count: unassigned.boundary_conflict.length };
}

async function guarded(signal, operation, ...args) {
  signal?.throwIfAborted();
  const result = await operation(...args);
  signal?.throwIfAborted();
  return result;
}

async function prepare(dir, journal, run) {
  check(journal.steps.size);
  const raw = await run(readCapture, join(dir, 'raw.har'));
  const mapping = assignments(raw.entries, journal);
  const journal_sha256 = await run(writeJournal, dir, journal, mapping);
  const { steps } = mapping;
  const summary = { ...counts(journal, mapping, raw.entries.length), journal_sha256,
    capture_sha256: raw.capture_sha256, steps_sha256: null, annotated_sha256: null };
  // A local-only or entirely ambiguous session is valid evidence, not an annotatable map.
  if (!steps.length) return { expected: null, summary };
  checkRenderedSize(raw.size, raw.entries, steps);
  const sidecar = json({ schema_version: '1.0', capture_sha256: raw.capture_sha256, steps });
  check(sidecar.length <= MiB);
  await run(writeFile, join(dir, 'steps.json'), sidecar, PRIVATE_FILE);
  for (const step of steps) for (const i of step.entries) raw.entries[i].comment = step.label;
  summary.steps_sha256 = digest(sidecar);
  return { expected: raw.document, summary };
}

async function verifyAnnotation(dir, annotate, expected, summary, run) {
  const reply = await run(annotate, dir); // Trusted launcher returns the real CLI's data envelope.
  const derivedPath = join(dir, 'annotated.har');
  check((await run(lstat, derivedPath)).isFile());
  const derived = await run(readCapture, derivedPath);
  check(isDeepStrictEqual(derived.document, expected));
  check(digest(await run(readFile, join(dir, 'steps.json'))) === summary.steps_sha256);
  summary.annotated_sha256 = derived.capture_sha256;
  check(reply?.output_sha256 === summary.annotated_sha256 && reply.capture_sha256 === summary.capture_sha256 &&
    reply.steps_sha256 === summary.steps_sha256);
}

async function annotateAndPublish(dir, journal, annotate, signal) {
  const run = guarded.bind(null, signal);
  for (const name of ['steps.json', 'annotated.har']) await run(requireMissing, join(dir, name));
  const { expected, summary } = await run(prepare, dir, journal, run);
  if (expected !== null) await run(verifyAnnotation, dir, annotate, expected, summary, run);
  check((await run(readCapture, join(dir, 'raw.har'))).capture_sha256 === summary.capture_sha256);
  check(digest(await run(readFile, join(dir, 'journal.json'))) === summary.journal_sha256);
  await publishManifest(dir, summary, signal);
  return summary;
}

async function requireMissing(path) {
  try { await lstat(path); }
  catch (error) { if (error.code === 'ENOENT') return; throw error; }
  throw failure();
}

async function preserveRaw(dir, staging) {
  const path = join(staging, 'raw.har');
  check((await lstat(path)).isFile());
  await chmod(path, 0o600);
  // Playwright writes its own path on close; never let it overwrite the published name.
  await link(path, join(dir, 'raw.har'));
  await unlink(path);
  await rmdir(staging);
}

function monitor(context, journal, state) {
  const invalidate = () => { journal.invalid = true; };
  const onClose = () => { if (!state.closing) invalidate(); state.closed = true; };
  const onPage = page => page.once('crash', invalidate);
  context.on('page', onPage);
  context.on('request', journal.observe);
  context.once('close', onClose);
  for (const page of context.pages?.() ?? []) onPage(page);
}

function controller(context, browser, dir, staging, annotate) {
  const journal = new DisplayJournal();
  const state = { terminal: false, closing: false, closed: false };
  monitor(context, journal, state);
  const step = async label => {
    check(!state.terminal && !state.closed);
    return journal.begin(label);
  };
  const env = { context, browser, dir, staging, annotate, journal, state };
  return { context, step, finish: ({ signal } = {}) => endSession(env, true, signal), abort: () => endSession(env, false) };
}

async function endSession({ context, browser, dir, staging, annotate, journal, state }, finish, signal) {
  check(!state.terminal);
  state.terminal = true;
  journal.end();
  try {
    // Even an already-cancelled finish must close once and preserve the raw capture.
    try { signal?.throwIfAborted(); }
    finally { await flush(context, state, dir, staging); }
    signal?.throwIfAborted();
    if (!finish) return { status: 'aborted' };
    check(!journal.invalid && browser.isConnected?.() !== false);
    return await annotateAndPublish(dir, journal, annotate, signal);
  } catch { throw failure(); }
  finally {
    context.off('request', journal.observe);
    journal.requests.clear();
  }
}

async function flush(context, state, dir, staging) {
  state.closing = true;
  if (!state.closed) await context.close();
  check(state.closed);
  await preserveRaw(dir, staging);
}

/** Reserve a new private destination before exposing one fresh, HAR-enabled context. */
export async function startSession({ browser, directory, annotate }) {
  check(typeof directory === 'string' && directory.trim() && typeof annotate === 'function');
  check(typeof browser?.newContext === 'function');
  const dir = resolve(directory);
  await mkdir(dir, { mode: 0o700 }).catch(() => { throw new Error('New private directory required.'); });
  let context;
  try {
    const staging = await mkdtemp(join(dir, '.capture-'));
    const recordHar = { path: join(staging, 'raw.har'), mode: 'full', content: 'embed' };
    context = await browser.newContext({ recordHar });
    return controller(context, browser, dir, staging, annotate);
  } catch {
    await context?.close().catch(() => {});
    throw failure();
  }
}
