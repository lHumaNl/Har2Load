// Offline only. A window is a display bucket, not evidence that a step caused a request.
import { randomBytes } from 'node:crypto';
import { constants } from 'node:fs';
import { link, lstat, mkdir, open, opendir, realpath, rm, unlink, writeFile } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { MAX_REQUESTS, MAX_STEPS, MiB, digest, json, validLabel, validTfSequence } from './recorder-common.mjs';
import { renderAnnotation, validateHarBytes } from './annotation.mjs';
import { auditBodies } from './body-audit.mjs';
import windowsProject from './windows-project.cjs';

const LIMIT = { har: 64 * MiB, state: 6 * MiB, map: MiB, tfMap: 8 * MiB, manifest: 64 * 1024 };
const GENERATION = '.finish-';
const STAGE_NAME = /^\.finish-[a-zA-Z0-9]{6}$/;
const OLD_POLICY = 'private_export_at_stop_ack_v1';
const PROJECT_POLICY = 'project_export_at_stop_ack_v1';
const WINDOWS = process.platform === 'win32';
const failure = () => new Error('Offline finalization failed; preserve the recording directory.');
const check = ok => { if (!ok) throw failure(); };
const parse = bytes => JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
const natural = value => Number.isSafeInteger(value) && value >= 0;
const epoch = value => natural(value) && Number.isFinite(new Date(value).getTime());

async function checkDir(dir) {
  check(isAbsolute(dir) && !/^[/\\]{2}/.test(dir) && resolve(dir) === dir);
  if (WINDOWS) return windowsProject.assertPath(dir, 'directory');
  const resolved = await realpath(dir);
  // macOS's system temporary directory has an OS-owned /var -> /private/var alias.
  check(resolved === dir || (process.platform === 'darwin' && /^\/(?:tmp|var)\//.test(dir) &&
    resolved === `/private${dir}`));
  check((await lstat(dir)).isDirectory());
}

async function createStage(dir) {
  // Match historical stage names without mkdtemp's owner-only mode.
  const stage = join(dir, GENERATION + randomBytes(3).toString('hex'));
  await mkdir(stage);
  return stage;
}

async function writeNew(path, bytes) {
  if (WINDOWS) return windowsProject.writeNewFile(path, bytes);
  await writeFile(path, bytes, { flag: 'wx' });
}

async function commit(source, dest) {
  return WINDOWS ? windowsProject.moveNewFile(source, dest) : link(source, dest);
}

async function boundedBytes(file, limit, maxLinks) {
  const info = await file.stat();
  check(info.isFile() && info.size <= limit && info.nlink >= 1 && info.nlink <= maxLinks);
  const bytes = Buffer.alloc(info.size);
  let offset = 0;
  while (offset < bytes.length) {
    const { bytesRead } = await file.read(bytes, offset, bytes.length - offset, offset);
    check(bytesRead > 0);
    offset += bytesRead;
  }
  const after = await file.stat();
  // The winning publisher may unlink its staging name while another process verifies its manifest.
  check(after.nlink >= 1 && after.nlink <= maxLinks && after.size === info.size && after.mtimeMs === info.mtimeMs &&
    (after.ctimeMs === info.ctimeMs || (info.nlink === 2 && after.nlink === 1)));
  return bytes;
}

async function read(path, limit, maxLinks = 1, expected) {
  check((await lstat(path)).isFile());
  if (WINDOWS) windowsProject.assertPath(path, 'file');
  const file = await open(path, constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW);
  try {
    if (expected) check(sameManifest(expected, await file.stat({ bigint: true })));
    return await boundedBytes(file, limit, maxLinks);
  } finally { await file.close(); }
}

function validSteps(steps) {
  check(Array.isArray(steps) && steps.length <= MAX_STEPS);
  const labels = new Set();
  for (const { at, label } of steps) {
    check(epoch(at) && validLabel(label) && !labels.has(label));
    labels.add(label);
  }
}

async function sealed(dir, supplied) {
  check(supplied?.status === 'closed');
  const bytes = await read(join(dir, 'state.json'), LIMIT.state);
  const state = parse(bytes);
  check(state.mode === 'mcp_native_v1' && [OLD_POLICY, PROJECT_POLICY].includes(state.capture_identity_policy));
  check(isDeepStrictEqual(state, supplied) && typeof state.context === 'string' && state.context.length === 36 &&
    /^ctx_[0-9a-f]{32}$/.test(state.context) && typeof state.id === 'string' && state.id.length === 36 &&
    /^rec_[0-9a-f]{32}$/.test(state.id) && typeof state.scenario === 'string' && epoch(state.closed_at));
  check([state.request_count, state.pending_count, state.failed_count].every(natural));
  check(state.close_prepared === true && natural(state.capture_bytes) && state.capture_bytes <= LIMIT.har);
  check(typeof state.capture_sha256 === 'string' && /^[a-f0-9]{64}$/.test(state.capture_sha256));
  check(state.clock_conflict === undefined || typeof state.clock_conflict === 'boolean');
  validSteps(state.steps);
  check(validTfSequence(state) && (state.first_tf === undefined || state.steps.length > 0));
  return { state, state_sha256: digest(bytes) };
}

function stamp(value) {
  // Do not normalize impossible dates, infer a timezone, or truncate finer precision
  // onto a millisecond endpoint. Stock Playwright emits the UTC case.
  if (typeof value !== 'string' || value.length > 29) return NaN;
  const m = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,3}))?(Z|[+-]\d\d:\d\d)$/.exec(value);
  if (!m) return NaN;
  const iso = `${m[1]}.${(m[2] ?? '').padEnd(3, '0')}Z`;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms) || new Date(ms).toISOString() !== iso) return NaN;
  return m[3] === 'Z' ? ms : Date.parse(value);
}

function bucket(steps, time, closed) {
  if (!Number.isFinite(time) || time >= closed) return -1;
  let lo = 0, hi = steps.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (steps[mid].at === time) return -1;
    if (steps[mid].at < time) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

// Also exercised by the standalone live fixture without manufacturing a closed recorder journal.
export function assignStepIntervals(entries, state) {
  const { steps, closed_at } = state;
  const clock_conflict = state.clock_conflict === true || steps.some(({ at }, i) =>
    at >= closed_at || (i > 0 && at <= steps[i - 1].at));
  const mapped = steps.map(({ label }) => ({ label, entries: [] }));
  let assigned_count = 0;
  if (!clock_conflict) entries.forEach((entry, index) => {
    const slot = bucket(steps, stamp(entry?.startedDateTime), closed_at);
    if (slot < 0) return;
    const group = mapped[slot];
    if (Object.hasOwn(entry, 'comment') && entry.comment !== '' && entry.comment !== group.label) return;
    group.entries.push(index);
    assigned_count++;
  });
  return { groups: mapped.filter(group => group.entries.length), assigned_count, clock_conflict };
}

function summary(state, mapping, body) {
  const { clock_conflict, assigned_count, groups } = mapping;
  const { pending_count, failed_count, request_count } = state;
  const unassigned_count = body.entry_count - assigned_count;
  const incomplete = !!(pending_count || failed_count || request_count !== body.entry_count || body.gap_count);
  const review = incomplete || clock_conflict || unassigned_count || body.status !== 'ok';
  return { status: review ? 'review_required' : 'recorded', incomplete, clock_conflict,
    assignment_policy: 'request_start_interval_display_v1', pending_count, failed_count, request_count,
    entry_count: body.entry_count, step_count: state.steps.length, mapped_step_count: groups.length,
    assigned_count, unassigned_count, body_audit_status: body.status, body_gap_count: body.gap_count };
}

// Only the live closer establishes this identity. A first finish or retry cannot
// adopt a raw file merely because its row count and timestamps look plausible.
async function readPinned(path, { capture_bytes, capture_sha256 }) {
  const bytes = await read(path, capture_bytes);
  check(bytes.length === capture_bytes && digest(bytes) === capture_sha256);
  return bytes;
}

function renderSteps(bytes, entries, mapping, capture_sha256) {
  const map = mapping.groups.length ? json({ schema_version: '1.0', capture_sha256, steps: mapping.groups }) : null;
  check(!map || map.length <= LIMIT.map);
  const rendered = map ? renderAnnotation(bytes, map) : null;
  if (rendered) check(rendered.capture_sha256 === capture_sha256 && rendered.steps_sha256 === digest(map) &&
    rendered.entry_count === entries.length && rendered.assigned_count === mapping.assigned_count &&
    rendered.step_count === mapping.groups.length);
  else check(validateHarBytes(bytes) === entries.length); // Even a mapless review must not hide duplicate keys.
  return { map, rendered };
}

function renderTfMap(state, groups, annotated_sha256, entry_count) {
  if (state.first_tf === undefined) return null;
  const byLabel = new Map(groups.map(({label,entries}) => [label,entries]));
  const steps = state.steps.map(({label,tf}, i) => ({number:i+1,label,tf,entries:byLabel.get(label) ?? []}));
  const bytes = json({schema_version:'1.0',capture_sha256:state.capture_sha256,annotated_sha256,entry_count,steps});
  check(bytes.length <= LIMIT.tfMap);
  return bytes;
}

async function prepare(dir, state, state_sha256) {
  const raw = join(dir, 'raw.har');
  const bytes = await readPinned(raw, state);
  const { capture_sha256, capture_bytes } = state;
  const entries = parse(bytes)?.log?.entries;
  check(Array.isArray(entries) && entries.length <= MAX_REQUESTS);
  const mapping = assignStepIntervals(entries, state);
  const body = auditBodies(entries);
  const { map, rendered } = renderSteps(bytes, entries, mapping, capture_sha256);
  const tfMap = renderTfMap(state,mapping.groups,rendered?.output_sha256 ?? null,entries.length);
  const base = { id: state.id, context: state.context, directory: dir, ...summary(state, mapping, body),
    state_sha256, capture_sha256, capture_bytes, steps_sha256: map && digest(map),
    capture_identity_policy: state.capture_identity_policy };
  if (state.clock_policy === 'mcp_observed_boundaries_v1') base.clock_policy = state.clock_policy;
  if (tfMap) base.tf_map_sha256 = digest(tfMap);
  return { base, rendered, raw, map, tfMap };
}

function pathsFor(plan, stage) {
  return { raw: plan.raw, steps: plan.map && join(stage, 'steps.json'),
    annotated: plan.map && join(stage, 'annotated.har'),
    ...(plan.tfMap ? {tf_map:join(stage,'tf-map.json')} : {}) };
}

async function verifyTfMap(plan, paths) {
  if (plan.tfMap) check(digest(await read(paths.tf_map, LIMIT.tfMap)) === plan.base.tf_map_sha256);
}

async function derivedDigest(plan, paths) {
  check(digest(await read(paths.steps, LIMIT.map)) === plan.base.steps_sha256);
  const annotated = await read(paths.annotated, LIMIT.har);
  const sha = digest(annotated);
  check(sha === plan.rendered.output_sha256 && annotated.equals(plan.rendered.bytes));
  return sha;
}

async function annotate(plan, paths) {
  await writeNew(paths.steps, plan.map);
  await writeNew(paths.annotated, plan.rendered.bytes);
  return derivedDigest(plan, paths);
}

async function unchanged(plan) {
  await readPinned(plan.raw, plan.base);
  const state = await read(join(plan.base.directory, 'state.json'), LIMIT.state);
  check(digest(state) === plan.base.state_sha256);
}

function sameManifest(before, after) {
  return after.isFile() && before.ino > 0n && after.ino === before.ino && after.dev === before.dev &&
    after.size === before.size && after.mtimeNs === before.mtimeNs &&
    ((after.ctimeNs === before.ctimeNs && after.birthtimeNs === before.birthtimeNs && after.nlink === before.nlink) ||
      (!WINDOWS && before.nlink === 2n && after.nlink === 1n));
}

async function terminal(path) {
  let info;
  try { info = await lstat(path, { bigint: true }); }
  catch (error) { if (error.code === 'ENOENT') return undefined; throw error; }
  check(info.isFile());
  return { bytes: await read(path, LIMIT.manifest, WINDOWS ? 1 : 2, info), info };
}

async function sameStagedManifest(stage, info) {
  try {
    if (!(await lstat(stage)).isDirectory()) return false;
    const pending = await lstat(join(stage, 'manifest.json'), { bigint: true });
    return pending.isFile() && pending.nlink === 2n && pending.ino === info.ino && pending.dev === info.dev;
  } catch (error) { if (['ENOENT','ENOTDIR','EACCES'].includes(error.code)) return false; throw error; }
}

async function hasMaplessStage(dir, info) {
  // Mapless historical manifests do not name their stage. Stream candidates;
  // unrelated entries cannot impose an ordering-dependent cutoff on recovery.
  for await (const item of await opendir(dir)) {
    if (item.isDirectory() && STAGE_NAME.test(item.name) && await sameStagedManifest(join(dir, item.name), info))
      return true;
  }
  return false;
}

async function checkProjectManifestLinks(dir, stage, original) {
  const path = join(dir, 'manifest.json');
  const info = await lstat(path, { bigint: true });
  check(sameManifest(original, info));
  if (info.nlink === 1n) return;
  // POSIX link-then-unlink can briefly (or after interruption, persistently)
  // leave the winner's staging name. Never accept an unrelated second link.
  check(!WINDOWS && info.nlink === 2n);
  if (stage ? await sameStagedManifest(stage, info) : await hasMaplessStage(dir, info)) return;
  const after = await lstat(path, { bigint: true });
  check(sameManifest(info, after) && after.nlink === 1n);
}

async function verify(plan, { bytes: manifestBytes, info }) {
  const found = parse(manifestBytes);
  const dir = plan.base.directory;
  let stage;
  if (plan.map || plan.tfMap) {
    stage = dirname(plan.map ? found.paths.steps : found.paths.tf_map);
    check(dirname(stage) === dir && STAGE_NAME.test(basename(stage)));
    await checkDir(stage);
  }
  const paths = pathsFor(plan, stage);
  check(isDeepStrictEqual(paths, found.paths));
  const annotated_sha256 = plan.map ? await derivedDigest(plan, paths) : null;
  await verifyTfMap(plan, paths);
  const expected = { ...plan.base, paths, annotated_sha256 };
  check(manifestBytes.equals(json(expected)));
  await unchanged(plan);
  await checkProjectManifestLinks(dir, stage, info);
  return expected;
}

async function stageManifest(plan, stage) {
  await checkDir(stage);
  const paths = pathsFor(plan, stage);
  const annotated_sha256 = plan.map ? await annotate(plan, paths) : null;
  if (plan.tfMap) {
    await writeNew(paths.tf_map, plan.tfMap);
    await verifyTfMap(plan, paths);
  }
  const result = { ...plan.base, paths, annotated_sha256 };
  const pending = join(stage, 'manifest.json');
  await writeNew(pending, json(result));
  await unchanged(plan);
  return { result, pending };
}

async function publish(plan, dest) {
  const stage = await createStage(plan.base.directory);
  let keepStage = false;
  try {
    const { result, pending } = await stageManifest(plan, stage);
    try { await commit(pending, dest); }
    catch (err) {
      if (err.code === 'EEXIST') return await verify(plan, await terminal(dest));
      // The helper could have moved the manifest before its acknowledgement
      // was lost. Never delete outputs referenced by a possible winner.
      keepStage = WINDOWS;
      throw err;
    }
    keepStage = !!(plan.map || plan.tfMap);
    if (!WINDOWS) await unlink(pending).catch(() => {});
    return result;
  } finally {
    if (!keepStage) await rm(stage, { recursive: true, force: true }).catch(() => {});
  }
}

async function sealedPlan(dir, state) {
  const source = await sealed(dir, state);
  return prepare(dir, source.state, source.state_sha256);
}

// Strict read-only fallback for discovery during a POSIX link-then-unlink
// commit. Absence or invalid evidence never enters the publisher.
export async function inspectStagedPublication(dir, state) {
  try {
    await checkDir(dir);
    const published = await terminal(join(dir, 'manifest.json'));
    check(published !== undefined);
    return await verify(await sealedPlan(dir, state), published);
  } catch { throw failure(); }
}

export async function finishRecording(dir, state) {
  try {
    await checkDir(dir);
    const plan = await sealedPlan(dir, state);
    const dest = join(dir, 'manifest.json');
    const found = await terminal(dest);
    return found === undefined ? await publish(plan, dest) : await verify(plan, found);
  } catch { throw failure(); } // Parser, subprocess and filesystem messages may contain private data.
}
