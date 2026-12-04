import { parseArgs } from 'node:util';
import { fileURLToPath } from 'node:url';
import { existingRoot, findContext, findRecording, isContext, isRecording, manifestSummary, readEndpoint,
  readState, recordingDirs, requireThat, rootDir, unclaimedDirs, validLabel } from './registry.mjs';

const help = `har2load-record — local HAR step journal; use Playwright MCP for all browser actions
  bootstrap-path                                      trusted filename for MCP on a fresh isolated about:blank
  start --context ctx_… --output-dir NEW "Scenario" --step "Label"   prepare native MCP start
  ack --id rec_… --receipt RECEIPT                     acknowledge an issued start/step/stop/abort action
  hook-path                                           print the absolute stock MCP --init-page hook path (plain text)
  contexts                                            discover free contexts registered by legacy hooks
  start --context ctx_… "Scenario" --step "Label"      compatibility: claim via configured hook
  step --id rec_… "Label"                              open the next display step before its action
  list                                                list this user's recordings and current steps
  status --id rec_…                                   recover a recording's state
  prepare-close --id rec_…                            mark intended close after draining finite work
  finish --id rec_…                                   verify sealed HAR and publish annotated copy
  abort --id rec_…                                    mark a live attempt aborted; does not drive the UI
No PID, default active session, CDP attachment, manual JSON or second MCP.
No-config mode: use the same private CLI working directory for start/step/finish.
Run issued mcp_action.filename in the same MCP, then ack before navigation or finish.
Only legacy init-page hook mode uses HAR2LOAD_RECORD_HOME.
Exit 0: success; 2: invalid/refused/failed; 3: finalized but requires review.`;
const specs = {
  start: [['context', 'step'], 1], step: [['id'], 1], finish: [['id'], 0], 'prepare-close': [['id'], 0],
  list: [[], 0], status: [['id'], 0], abort: [['id'], 0], 'hook-path': [[], 0], contexts: [[], 0],
  'bootstrap-path': [[],0], ack: [['id','receipt'],0],
};
function parse(argv) {
  const [op, ...rest] = argv;
  requireThat(Object.hasOwn(specs, op), 'UNKNOWN_COMMAND');
  const [keys, n] = specs[op];
  const options = Object.fromEntries(keys.map(k => [k, { type: 'string', multiple: true }]));
  if (op === 'start') options['output-dir'] = { type:'string',multiple:true };
  let a;
  try { a = parseArgs({ args: rest, options, allowPositionals: true, strict: true }); }
  catch { throw new Error('INVALID_ARGUMENTS'); }
  requireThat(a.positionals.length === n && keys.every(k => a.values[k]?.length === 1), 'INVALID_ARGUMENTS');
  const arg = Object.fromEntries(keys.map(k => [k, a.values[k][0]]));
  if (Object.hasOwn(a.values,'output-dir')) {
    requireThat(a.values['output-dir'].length === 1 && a.values['output-dir'][0]?.trim(), 'INVALID_ARGUMENTS');
    arg.output = a.values['output-dir'][0];
  }
  if ('context' in arg) requireThat(isContext(arg.context), 'INVALID_CONTEXT_ID');
  if ('id' in arg) requireThat(isRecording(arg.id), 'INVALID_RECORDING_ID');
  if (n) requireThat(validLabel(a.positionals[0]), 'INVALID_LABEL');
  if (op === 'start') requireThat(validLabel(arg.step), 'INVALID_LABEL');
  return { op, arg, value: a.positionals[0] };
}
async function rpc(dir, request) {
  const { callContext } = await import('./context-rpc.mjs');
  let reply;
  try { reply = await callContext(readEndpoint(dir), request); }
  catch { throw new Error('CONTEXT_UNREACHABLE'); }
  requireThat(reply?.ok, /^[A-Z][A-Z_0-9]{0,80}$/.test(reply?.error) ? reply.error : 'CONTEXT_REFUSED');
  const s = reply.state;
  requireThat(s?.context === request.context && (!request.id || s.id === request.id), 'BINDING_MISMATCH');
  return s;
}
const view = (s, status = s.status) => ({ id: s.id, context: s.context, scenario: s.scenario, status,
  step_number: s.steps.length, step_label: s.steps.at(-1)?.label ?? null,
  close_prepared: s.close_prepared === true,
  ...(['pending', 'stopped', 'failed'].includes(s.cleanup) ? { cleanup: s.cleanup } : {}) });
async function describe(dir) {
  let s = readState(dir);
  if (s.status === 'recording') {
    try { s = await rpc(dir, { op: 'status', context: s.context, id: s.id }); }
    catch {
      s = readState(dir);
      if (s.status === 'recording') return view(s, 'unreachable');
    }
  }
  return view(s, s.status === 'closed' ? manifestSummary(dir, s) ?? 'closed' : s.status);
}
async function listContexts() {
  const contexts = [];
  let skipped = 0;
  for await (const candidate of unclaimedDirs(await existingRoot())) {
    if (!candidate) { skipped++; continue; }
    const { dir, context } = candidate;
    try {
      const live = await rpc(dir, { op: 'claim-status', context });
      if (live.status === 'ready') contexts.push({ context, status: 'ready' });
    } catch { skipped++; }
  }
  contexts.sort((a, b) => a.context.localeCompare(b.context));
  return { contexts, ...(skipped ? { partial: true, skipped_count: skipped } : {}) };
}
async function dispatch({ op, arg, value }) {
  const legacyConfigured = process.platform !== 'win32' || !!process.env.HAR2LOAD_RECORD_HOME;
  if (op === 'contexts') return legacyConfigured ? listContexts() : {contexts:[]};
  const native = await import('./mcp-recording.mjs');
  if (op === 'start' && arg.output) return native.beginMcp(arg.context,arg.output,value,arg.step);
  if (arg.id) {
    const session = await native.resolveSession(arg.id);
    if (session) return native.mcpCommand(session,op,arg,value);
    requireThat(op !== 'ack' && legacyConfigured,'UNKNOWN_RECORDING');
  }
  if (op === 'list') {
    let nativeList, nativeFailure;
    try { nativeList = await native.listMcp(); }
    catch(e) { nativeFailure = e; nativeList = {recordings:[],skipped:1}; }
    const recordings = nativeList.recordings;
    let skipped = nativeList.skipped;
    try {
      const root = legacyConfigured ? await existingRoot() : null;
      if (root) for await (const dir of recordingDirs(root)) {
        if (!dir) { skipped++; continue; }
        try { recordings.push(await describe(dir)); } catch { skipped++; }
      }
    } catch (e) {
      if (!recordings.length) throw e;
      skipped++;
    }
    if (nativeFailure && !recordings.length) throw nativeFailure;
    recordings.sort((a, b) => a.id.localeCompare(b.id));
    return { recordings, ...(skipped ? { partial: true, skipped_count: skipped } : {}) };
  }
  const root = await rootDir();
  if (op === 'start') {
    const dir = await findContext(root, arg.context);
    return view(await rpc(dir, { op, context: arg.context, scenario: value, label: arg.step }));
  }
  const dir = await findRecording(root, arg.id), s = readState(dir);
  if (op === 'status') return describe(dir);
  if (op === 'finish') {
    requireThat(s.status === 'closed', s.status === 'recording' ? 'CLOSE_REQUIRED' : 'NOT_FINALIZABLE');
    const { finishRecording } = await import('./finish-recording.mjs');
    return finishRecording(dir, s);
  }
  requireThat(s.status === 'recording', 'NOT_RECORDING');
  return view(await rpc(dir, { op, id: arg.id, context: s.context, ...(op === 'step' ? { label: value } : {}) }));
}
export async function main(argv) {
  if (argv.length === 1 && ['--help', '-h', 'help'].includes(argv[0])) {
    process.stdout.write(`${help}\n`); return;
  }
  let result;
  try {
    const parsed = parse(argv);
    if (parsed.op === 'hook-path' || parsed.op === 'bootstrap-path') {
      const hook = fileURLToPath(new URL(parsed.op === 'hook-path' ? './context-hook.cjs' : './mcp-bootstrap.js', import.meta.url));
      requireThat(!/[\r\n]/.test(hook), 'INVALID_HOOK_PATH');
      process.stdout.write(`${hook}\n`);
      return;
    }
    result = await dispatch(parsed);
    if (parsed.op === 'finish' && result.status === 'review_required') process.exitCode = 3;
  } catch (e) {
    result = { error: typeof e.message === 'string' && /^[A-Z][A-Z0-9_]{0,80}$/.test(e.message) ?
      e.message : 'RECORDING_FAILED' };
    process.exitCode = 2;
  }
  process.stdout.write(`${JSON.stringify(result)}\n`);
}
