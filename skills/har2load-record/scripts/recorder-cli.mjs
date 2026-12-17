import { parseArgs } from 'node:util';
import { fileURLToPath } from 'node:url';
import { MAX_TFS, validLabel, validTf } from './recorder-common.mjs';
import { beginMcp, listMcp, mcpCommand, resolveSession } from './mcp-recording.mjs';

const help = `har2load-record — mark steps in the existing Playwright MCP context
  bootstrap-path                                      trusted filename for MCP on a fresh isolated about:blank
  start --context ctx_… --output-dir NEW "Scenario" --step "Label" [--tf TF_Name]
  step --id rec_… "Label" [--tf TF_Name]               commit next step before its UI action; no ack in v2
  steps --id rec_… [--offset N] [--limit N]            list committed steps, current and pending (read-only)
  ack --id rec_… --receipt RECEIPT                     acknowledge start/stop/abort (also steps in v1)
  list                                                list this project's recordings
  status --id rec_…                                   recover the journal and any pending action
  prepare-close --id rec_…                            request stop after draining finite work
  finish --id rec_…                                   verify sealed artifacts; tagged runs also publish tf-map.json
  abort --id rec_…                                    abandon capture without driving the UI
Use the same writable, trusted local project directory for all commands.
Only start can opt into TF tags. In v2, step inherits the current TF; use --tf to switch.
Each TF must be one contiguous run. Legacy mcp_native_v1 requires explicit tags on every tagged step.
TF names must match ^TF_[A-Za-z][A-Za-z0-9_.-]{0,59}$ (63 characters maximum).
At most ${MAX_TFS} distinct TFs per recording. Names are unique ignoring case; repeat the exact spelling within a run.
Finish leaves unmapped HAR entries unassigned and returns review_required (exit 3).
Step numbers start at 1. Page offsets start at 0; limit defaults to 50 (maximum 100).
Only when mcp_action is returned, pass its code directly to the owning MCP, then ack.
Do not execute files from the output directory.
Exit 0: success; 2: invalid/refused/failed; 3: finalized but requires review.`;
const specs = {
  'bootstrap-path': [[], 0], start: [['context', 'output-dir', 'step'], 1], step: [['id'], 1],
  ack: [['id', 'receipt'], 0], 'prepare-close': [['id'], 0], finish: [['id'], 0],
  list: [[], 0], status: [['id'], 0], abort: [['id'], 0],
  steps: [['id'], 0],
};
const optional = {start:['tf'], step:['tf'], steps:['offset','limit']};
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
  if ('id' in arg) check(arg.id.length === 36 && /^rec_[a-f0-9]{32}$/.test(arg.id),'INVALID_RECORDING_ID');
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
  const session = await resolveSession(arg.id);
  check(session,'UNKNOWN_RECORDING');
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
    process.exitCode = 2;
  }
  process.stdout.write(`${JSON.stringify(result)}\n`);
}
