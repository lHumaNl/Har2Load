// Optional local helper. The caller owns the browser, authorization, UI actions and assertions.
import { createHash } from 'node:crypto';
import { chmod, link, mkdir, readFile, stat, unlink, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';

const MiB = 1024 * 1024;
const MAX_CAPTURE = 64 * MiB;
const MAX_STEPS = 4096;
const MAX_LABEL = 256;
const MAX_REQUESTS = 65536; // Also bounds raw rows and mark calls; never truncate evidence.
const PRIVATE_FILE = { flag: 'wx', mode: 0o600 };
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const json = value => Buffer.from(`${JSON.stringify(value)}\n`);
const check = condition => { if (!condition) throw new Error('Recorder contract not met.'); };

function validLabel(label) {
  return typeof label === 'string' && label.trim().length > 0 && label.length <= 2 * MAX_LABEL &&
    [...label].length <= MAX_LABEL && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(label);
}

class Journal {
  requests = new Map();
  steps = new Map();
  marks = 0;
  invalid = false;
  sealed = false;
  active = null;

  require(condition) {
    if (!condition) this.invalid = true;
    check(!this.invalid);
  }

  observe = request => {
    if (this.requests.size >= MAX_REQUESTS || this.requests.has(request)) this.invalid = true;
    else this.requests.set(request, { origin: this.active, marks: 0 });
  };

  mark(row, request) {
    this.require(!this.sealed && this.active === row && ++this.marks <= MAX_REQUESTS);
    row.mark_count++;
    const seen = this.requests.get(request);
    if (!seen) return;
    seen.marks++; // Repeated claims invalidate *all* assignments of this identity.
    if (seen.origin === row) seen.claim = row;
  }

  step = async (label, action) => {
    this.require(!this.sealed && !this.active && this.steps.size < MAX_STEPS);
    this.require(validLabel(label) && !this.steps.has(label) && typeof action === 'function');
    const row = { label, started_at: new Date().toISOString(), mark_count: 0, assigned_count: 0 };
    this.steps.set(label, row);
    this.active = row;
    try {
      await action(request => this.mark(row, request));
      row.outcome = 'completed';
    } catch {
      row.outcome = 'failed';
      this.require(false);
    } finally {
      row.ended_at = new Date().toISOString();
      this.active = null;
    }
  };
}

async function capture(browser, path, run, journal) {
  const context = await browser.newContext({ recordHar: { path, mode: 'full', content: 'embed' } });
  let closing = false;
  try {
    context.on('close', () => { if (!closing) journal.invalid = true; });
    context.on('request', journal.observe);
    const page = await context.newPage();
    await run({ page, context, step: journal.step });
    journal.require(!journal.active);
  } finally {
    journal.sealed = true;
    closing = true;
    await context.close();
  }
  journal.require(!journal.invalid);
}

function bucket(groups, method, url) {
  check(typeof method === 'string' && method.length && typeof url === 'string' && url.length);
  const key = JSON.stringify([method, url]);
  if (!groups.has(key)) groups.set(key, { events: new Map(), rows: new Map() });
  return groups.get(key);
}

function add(index, stamp, value) {
  if (!index.has(stamp)) index.set(stamp, []);
  index.get(stamp).push(value);
}

function indexTraffic(entries, requests) {
  const groups = new Map();
  for (const [request, seen] of requests) {
    const { events } = bucket(groups, request.method(), request.url());
    // Read final timing, not the initially unavailable timing at the request event.
    const ms = request.timing().startTime;
    const time = Number.isFinite(ms) && ms > 0 ? new Date(ms) : null;
    add(events, time && Number.isFinite(+time) ? time.toISOString() : null, seen);
  }
  entries.forEach((entry, i) => {
    const { rows } = bucket(groups, entry.request.method, entry.request.url);
    add(rows, entry.startedDateTime, i);
  });
  return groups;
}

function assignments(entries, journal) {
  const mapped = new Map([...journal.steps.keys()].map(label => [label, []]));
  let ambiguous = 0;
  let singletons = 0;
  for (const { events, rows } of indexTraffic(entries, journal.requests).values()) {
    ambiguous += ambiguousMarks(events, rows);
    for (const [seen, i, fallback] of counterparts(events, rows)) {
      if (!seen.claim || seen.marks !== 1) continue;
      const row = seen.claim;
      const comment = entries[i].comment;
      if (comment !== undefined && comment !== '' && comment !== row.label) continue;
      mapped.get(row.label).push(i);
      row.assigned_count++;
      if (fallback) singletons++;
    }
  }
  const steps = [...mapped].filter(([, indices]) => indices.length)
    .map(([label, indices]) => ({ label, entries: indices.sort((a, b) => a - b) }));
  return { steps, ambiguous, singletons };
}

function only(index) {
  if (index.size !== 1) return undefined;
  const [values] = index.values();
  return values.length === 1 ? values[0] : undefined;
}

function* counterparts(events, rows) {
  if (reconciled(events, rows)) {
    for (const [key, seen] of events) {
      if (seen.length === 1) yield [seen[0], rows.get(key)[0], false];
    }
    return;
  }
  // Same-context attribution, not universal network identity: clocks can differ,
  // but there is exactly one event AND one HAR row for this exact method and URL.
  const event = only(events);
  const index = only(rows);
  if (event !== undefined && index !== undefined) yield [event, index, true];
}

function reconciled(events, rows) {
  // Require both multisets to reconcile. An unknown/missing sibling can be the counterpart.
  return !events.has(null) && events.size === rows.size &&
    [...events].every(([key, seen]) => seen.length === rows.get(key)?.length);
}

function ambiguousMarks(events, rows) {
  let total = 0;
  for (const [key, seen] of events) {
    const collision = key !== null && (seen.length > 1 || rows.get(key)?.length > 1);
    for (const event of seen) if (collision || event.marks > 1) total += event.marks;
  }
  return total;
}

async function readCapture(path) {
  await chmod(path, 0o600);
  const info = await stat(path);
  check(info.isFile() && info.size <= MAX_CAPTURE);
  const raw = await readFile(path);
  check(raw.length === info.size);
  const document = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(raw));
  const entries = document.log.entries;
  check(Array.isArray(entries) && entries.length <= MAX_REQUESTS);
  return { capture_sha256: digest(raw), entries, document, size: raw.length };
}

function checkRenderedSize(size, entries, steps) {
  // Match annotate's insertion of one member and comma, or replacement of exactly "".
  for (const step of steps) {
    const quoted = Buffer.byteLength(JSON.stringify(step.label));
    for (const i of step.entries) {
      if (entries[i].comment === step.label) continue;
      size += entries[i].comment === '' ? quoted - 2 : quoted + '"comment":,'.length;
      check(size <= MAX_CAPTURE);
    }
  }
}

async function prepare(dir, path, journal) {
  const { capture_sha256, entries, size } = await readCapture(path);
  const { steps, ambiguous, singletons } = assignments(entries, journal);
  checkRenderedSize(size, entries, steps);
  const assigned = steps.reduce((total, step) => total + step.entries.length, 0);
  const sidecar = json({ schema_version: '1.0', capture_sha256, steps });
  check(sidecar.length <= MiB);
  if (steps.length) await writeFile(join(dir, 'steps.json'), sidecar, PRIVATE_FILE);
  const complete = steps.length && steps.length === journal.steps.size && assigned === journal.marks;
  return {
    status: complete ? 'recorded' : 'review_required',
    capture_sha256, steps_sha256: steps.length ? digest(sidecar) : null,
    step_count: journal.steps.size, mapped_step_count: steps.length, entry_count: entries.length,
    assigned_count: assigned, unassigned_count: entries.length - assigned,
    mark_count: journal.marks, unresolved_mark_count: journal.marks - assigned,
    ambiguous_mark_count: ambiguous, singleton_fallback_count: singletons,
  };
}

async function publish(dir, journal, result) {
  await writeFile(join(dir, 'journal.json'), json({ steps: [...journal.steps.values()] }), PRIVATE_FILE);
  await publishManifest(dir, result);
}

async function publishManifest(dir, result, signal) {
  // The final name is either absent or complete, even if a write fails.
  const pending = join(dir, '.manifest.pending');
  signal?.throwIfAborted();
  await writeFile(pending, json(result), PRIVATE_FILE);
  signal?.throwIfAborted();
  // Dispatching this atomic link is the commit point. Later cancellation is not rollback:
  // if the reply is lost, verify manifest.json and its digests in the private directory.
  await link(pending, join(dir, 'manifest.json'));
  await unlink(pending).catch(() => {}); // Publication already succeeded.
}

/**
 * Await run({page, context, step}); await each step(nonSensitiveLabel, async mark => ...).
 * Call mark(request) before returning, only for an action-proven request begun in this step.
 * Return values are ignored. Keep observed business results in separate non-sensitive notes.
 * Missing/failed manifest = incomplete. review_required may have a partial map, or no map.
 */
export async function recordUC({ browser, directory, run }) {
  check(typeof directory === 'string' && directory.trim() && typeof run === 'function');
  check(typeof browser?.newContext === 'function');
  const dir = resolve(directory);
  await mkdir(dir, { mode: 0o700 }).catch(() => { throw new Error('New private directory required.'); });
  const path = join(dir, 'raw.har');
  const journal = new Journal();
  let result = { status: 'failed' };
  try {
    await capture(browser, path, run, journal);
    result = await prepare(dir, path, journal);
  } catch {
    await chmod(path, 0o600).catch(() => {}); // A failed close may not leave a HAR.
  }
  await publish(dir, journal, result).catch(() => { throw new Error('Recorder publication incomplete.'); });
  if (result.status === 'failed') throw new Error('Recording failed; preserve the partial directory.');
  return result;
}

// Shared limits and HAR identity primitives, not a second causal-mark API.
export { MiB, MAX_STEPS, MAX_REQUESTS, PRIVATE_FILE, check, digest, json, validLabel,
  indexTraffic, reconciled, readCapture, checkRenderedSize, publishManifest };

// Keep the legacy standalone callback helper usable without loading the interactive module.
export async function startSession(options) {
  const session = await import('./session.mjs');
  return session.startSession(options);
}
