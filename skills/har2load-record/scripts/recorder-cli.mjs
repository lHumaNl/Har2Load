import { parseArgs } from 'node:util';
import { fileURLToPath } from 'node:url';
import { MAX_TFS, validLabel, validTf } from './recorder-common.mjs';
import { beginMcp, listMcp, mcpCommand, selectSession } from './mcp-recording.mjs';

const help = `har2load-record — mark steps in the existing Playwright MCP context
  bootstrap-path                                      trusted filename for MCP on a fresh isolated about:blank
  start --context ctx_… --output-dir NEW "Scenario" --step "Label" [--tf TF_Name]
  step [--id ID] "Label" [--tf TF_Name] [--receipt RECEIPT]  mark next step before its UI action
  steps [--id ID] [--offset N] [--limit N]            list committed steps, current and pending (read-only)
  list                                                list this project's recordings
  status [--id ID]                                    recover the journal and any pending action
  prepare-close [--id ID] [--receipt RECEIPT]         request stop after draining finite work
  finish [--id ID] [--receipt RECEIPT]                use local stop receipt and verify; explicit receipt as fallback
  abort [--id ID] [--receipt RECEIPT]                 abandon capture without driving the UI
Use the same writable, trusted local project directory for all commands.
Omit --id for one unfinished recording. Otherwise use list and --id with the full
recording ID or a unique prefix of 6–32 lowercase hex digits (rec_ optional).
Prefer --id on Windows in projects with history to avoid scanning old journals.
Only start can opt into TF tags. Each step inherits the current TF; use --tf to switch.
Each TF must be one contiguous run.
TF names must match ^TF_[A-Za-z][A-Za-z0-9_.-]{0,59}$ (63 characters maximum).
At most ${MAX_TFS} distinct TFs per recording. Names are unique ignoring case; repeat the exact spelling within a run.
Finish leaves unmapped HAR entries unassigned and returns review_required (exit 3).
Step numbers start at 1. Page offsets start at 0; limit defaults to 50 (maximum 100).
Pass mcp_action.code directly to the owning MCP. Require recording before navigation,
aborted on cancellation, and run finish after the stop result. Local receipts are automatic.
Fallback only: use the exact start receipt on the first step, prepare-close or abort;
use the abort receipt on abort, or the stop receipt on finish.
Do not execute files from the output directory.
Exit 0: success; 2: invalid/refused/failed; 3: finalized but requires review.`;
const specs = {
  'bootstrap-path': [[], 0], start: [['context', 'output-dir', 'step'], 1], step: [[], 1],
  'prepare-close': [[], 0], finish: [[], 0],
  list: [[], 0], status: [[], 0], abort: [[], 0], steps: [[], 0],
};
const optional = {start:['tf'],step:['id','tf','receipt'],steps:['id','offset','limit'],
  'prepare-close':['id','receipt'],finish:['id','receipt'],status:['id'],abort:['id','receipt']};
const check = (v,code) => { if (!v) throw new Error(code); };

function parse([op, ...rest]) {
  check(Object.hasOwn(specs,op),'UNKNOWN_COMMAND');
  const [required,n] = specs[op], keys = [...required,...(optional[op] ?? [])];
  const options = Object.fromEntries(keys.map(k=>[k,{type:'string',multiple:true}]));
  let a;
  try { a = parseArgs({args:rest,options,allowPositionals:true,strict:true}); }
  catch { throw new Error('INVALID_ARGUMENTS'); }
  check(a.positionals.length === n && required.every(k=>a.values[k]) &&
    Object.values(a.values).every(v=>v.length === 1),'INVALID_ARGUMENTS');
  const arg = Object.fromEntries(Object.entries(a.values).map(([k,v])=>[k,v[0]]));
  if ('tf' in arg) check(validTf(arg.tf),'INVALID_TF');
  if ('context' in arg) check(arg.context.length === 36 && /^ctx_[a-f0-9]{32}$/.test(arg.context),'INVALID_CONTEXT_ID');
  if ('id' in arg) {
    check(/^(?:rec_)?[a-f0-9]{6,32}$/.test(arg.id),'INVALID_RECORDING_ID');
    if (!arg.id.startsWith('rec_')) arg.id = `rec_${arg.id}`;
  }
  if (n) check(validLabel(a.positionals[0]),'INVALID_LABEL');
  if (op === 'start') {
    check(validLabel(arg.step),'INVALID_LABEL');
    check(arg['output-dir'].trim(),'INVALID_ARGUMENTS');
  }
  return {op,arg,value:a.positionals[0]};
}

async function dispatch({op,arg,value}) {
  if (op === 'start') return beginMcp(arg.context,arg['output-dir'],value,arg.step,arg.tf);
  if (op === 'list') {
    const {recordings,skipped} = await listMcp();
    return {recordings,...(skipped ? {partial:true,skipped_count:skipped} : {})};
  }
  const session = await selectSession(op,arg.id);
  return mcpCommand(session,op,arg,value);
}

export async function main(argv) {
  if (argv.length === 1 && ['--help','-h','help'].includes(argv[0])) {
    process.stdout.write(`${help}\n`); return;
  }
  let result;
  try {
    const parsed = parse(argv);
    if (parsed.op === 'bootstrap-path') {
      const file = fileURLToPath(new URL('./mcp-bootstrap.js',import.meta.url));
      check(!/[\r\n]/.test(file),'INVALID_BOOTSTRAP_PATH');
      process.stdout.write(`${file}\n`); return;
    }
    result = await dispatch(parsed);
    if (parsed.op === 'finish' && result.status === 'review_required') process.exitCode = 3;
  } catch (e) {
    result = {error: typeof e.message === 'string' && /^[A-Z][A-Z0-9_]{0,80}$/.test(e.message) ?
      e.message : 'RECORDING_FAILED'};
    if (result.error === 'AMBIGUOUS_RECORDING') {
      result.candidates = e.candidates;
      result.hint = 'Multiple recordings match. Run list and specify --id with a unique prefix or full ID.';
    }
    if (result.error === 'INCOMPLETE_RECORDING_INDEX')
      result.hint = 'Cannot safely select a recording. Verify the project and specify the full --id.';
    if (result.error === 'RECEIPT_REQUIRED')
      result.hint = `No valid local receipt. Use ${argv[0]} --receipt RECEIPT with the exact matching MCP result.`;
    process.exitCode = 2;
  }
  process.stdout.write(`${JSON.stringify(result)}\n`);
}
