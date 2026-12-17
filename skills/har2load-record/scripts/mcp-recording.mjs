// The MCP owns its BrowserContext. This CLI owns the project journal.
// Neither side invents a successful operation on behalf of the other.
import { randomBytes } from 'node:crypto';
import { join } from 'node:path';
import { CLI_STEPS_CLOCK, CLI_STEPS_MODE, MAX_REQUESTS, MAX_STEPS, MiB, checkNextTf, digest,
  validLabel, validRecorderMode, validTf, validTfSequence } from './recorder-common.mjs';
import { finishRecording, inspectStagedPublication } from './finish-recording.mjs';
import { renderMcpAction } from './mcp-actions.mjs';
import { createSession, listSessionIds, readChecked, replaceJournal, resolveSession,
  sealNativeRaw, withSessionLock, writeNew } from './mcp-store.mjs';

const policy = 'project_export_at_stop_ack_v1';
const file = 'state.json';
const hex = () => randomBytes(16).toString('hex');
const check = (v,code) => { if (!v) throw new Error(code); };
const encode = value => Buffer.from(JSON.stringify(value));
const time = v => Number.isSafeInteger(v) && v > 0 && v <= 8_640_000_000_000_000;
const awaiting = {start:'awaiting_start',step:'awaiting_step',stop:'awaiting_stop',abort:'awaiting_abort'};
const pending = state => Object.values(awaiting).includes(state.status);
const tagged = tf => tf == null ? {} : {tf};
const DEFAULT_PAGE = 50, MAX_PAGE = 100;

function validTicket(s) {
  if (!pending(s)) return check(s.ticket === null,'INVALID_MCP_JOURNAL');
  check(s.ticket && Object.hasOwn(awaiting,s.ticket.op) &&
    awaiting[s.ticket.op] === s.status && /^[a-f0-9]{32}$/.test(s.ticket.nonce) &&
    /^[a-f0-9]{64}$/.test(s.ticket.sha256) && time(s.ticket.at),'INVALID_MCP_TICKET');
  if (s.status !== 'awaiting_step') return check(s.ticket.tf === undefined,'INVALID_MCP_TICKET');
  check(validLabel(s.ticket.label) && s.steps.length < MAX_STEPS &&
    !s.steps.some(x=>x.label === s.ticket.label),'INVALID_MCP_TICKET');
  checkNextTf(s,s.ticket.tf);
}

function valid(session,s) {
  check(validRecorderMode(s) && s.context === session.context && s.id === session.id &&
    s.directory === session.dir && validLabel(s.scenario) && validLabel(s.first_label) &&
    /^native-[a-f0-9]{32}\.har$/.test(s.native_name) && Array.isArray(s.steps) &&
    s.steps.length <= MAX_STEPS && s.steps.every((x,i) => validLabel(x?.label) && time(x.at) &&
      (!i || s.steps[i-1].at < x.at)) && new Set(s.steps.map(x=>x.label)).size === s.steps.length &&
    ['recording','closed','aborted','unavailable',...Object.values(awaiting)].includes(s.status),
  'INVALID_MCP_JOURNAL');
  check(validTfSequence(s) && (s.status === 'awaiting_start' ? s.steps.length === 0 :
    s.steps[0]?.label === s.first_label),'INVALID_MCP_JOURNAL');
  validTicket(s);
  return s;
}

async function load(session) {
  return valid(session, JSON.parse(await readChecked(session.dir,file,6*MiB)));
}

async function save(session,s,first=false) {
  valid(session,s);
  const bytes = encode(s);
  check(bytes.length <= 6*MiB,'STATE_TOO_LARGE');
  await (first ? writeNew : replaceJournal)(session.dir,file,bytes);
}

function actionCode(session,s,op,nonce) {
  return renderMcpAction({op,nonce,context:session.context,id:session.id,
    ...(op === 'start' ? {raw:join(session.dir,s.native_name)} : {})});
}

function makeTicket(session,s,op,label,tf) {
  const nonce = hex();
  s.ticket = {op,nonce,sha256:digest(actionCode(session,s,op,nonce)),at:Date.now(),
    ...(op === 'step' ? {label,...tagged(tf)} : {})};
  s.status = awaiting[op];
}

async function publishedManifest(dir, s) {
  try { return JSON.parse(readChecked(dir,'manifest.json',64*1024)); }
  catch (error) {
    if (error.code === 'ENOENT') return undefined;
    if (process.platform === 'win32' || !['UNSAFE_FILE','FILE_CHANGED'].includes(error.code)) throw error;
    // The ordinary metadata reader permits only one name. Verify the complete
    // publication, then recheck its indexed directory and journal identity.
    const manifest = await inspectStagedPublication(dir,s);
    check(digest(readChecked(dir,file,6*MiB)) === manifest.state_sha256,'INVALID_MANIFEST');
    return manifest;
  }
}

async function view(session,s) {
  const result = {id:s.id,context:s.context,scenario:s.scenario,status:s.status,mode:s.mode,liveness:'not_probed',
    step_number:s.steps.length,step_label:s.steps.at(-1)?.label ?? null};
  if (s.first_tf !== undefined) {
    result.step_tf = s.steps.at(-1)?.tf ?? null;
    result.pending_tf = proposal(s)?.tf ?? null;
  }
  if (pending(s)) {
    // Generate from the installed template and validated scalar arguments.
    // Never use program text (including old *.mcp.js files) from the output directory.
    const code = actionCode(session,s,s.ticket.op,s.ticket.nonce);
    check(digest(code) === s.ticket.sha256,'MCP_ACTION_CHANGED');
    result.mcp_action = {tool:'browser_run_code_unsafe',code,sha256:s.ticket.sha256};
  }
  if (s.status === 'closed') {
    const m = await publishedManifest(session.dir,s);
    if (m) {
      check(m.id === s.id && m.context === s.context && m.directory === session.dir &&
        m.capture_sha256 === s.capture_sha256 && ['recorded','review_required'].includes(m.status),
      'INVALID_MANIFEST');
      result.status = m.status;
    }
  }
  return result;
}

export async function beginMcp(context,output,scenario,label,tf) {
  check(tf === undefined || validTf(tf),'INVALID_TF');
  const created = await createSession(output,context);
  const session = {...created,context};
  return withSessionLock(session.dir,async () => {
    const s = {mode:CLI_STEPS_MODE,context,id:session.id,directory:session.dir,scenario,first_label:label,
      ...(tf === undefined ? {} : {first_tf:tf}),
      native_name:`native-${hex()}.har`,steps:[],closed_at:null,close_prepared:false,
      capture_identity_policy:policy,clock_policy:CLI_STEPS_CLOCK,last_receipt:null};
    makeTicket(session,s,'start');
    await save(session,s,true);
    return view(session,s);
  });
}

function parseReceipt(s,value) {
  check(typeof value === 'string' && value.length < 200,'INVALID_MCP_RECEIPT');
  const [tag,nonce,op,...fields] = value.split(':');
  check(pending(s) && tag === 'h2l1' && nonce === s.ticket.nonce && op === s.ticket.op,'MCP_RECEIPT_MISMATCH');
  check(fields.length === ({start:1,step:1,stop:4,abort:0})[op] &&
    fields.every(f=>/^(0|[1-9]\d*)$/.test(f) && String(Number(f)) === f),'INVALID_MCP_RECEIPT');
  const [at,count,pendingCount,failed] = fields.map(Number);
  if (op !== 'abort') check(time(at) && at >= s.ticket.at && at <= Date.now(),'CLOCK_CONFLICT');
  if (op === 'step') check(at > s.steps.at(-1).at,'CLOCK_CONFLICT');
  if (op === 'stop') check(at > s.steps.at(-1).at && count <= MAX_REQUESTS &&
    pendingCount <= count && failed <= count,'INVALID_MCP_RECEIPT');
  return {op,at,count,pendingCount,failed};
}

async function acknowledge(session,s,value) {
  if (!pending(s) && s.last_receipt === value) return view(session,s);
  const receipt = parseReceipt(s,value);
  await view(session,s); // Recheck the issued action even if its output looks plausible.
  if (receipt.op === 'start' || receipt.op === 'step') {
    const {label,tf} = proposal(s);
    s.steps.push({label,at:receipt.at,...tagged(tf)});
    s.status = 'recording';
  } else if (receipt.op === 'stop') {
    const pin = await sealNativeRaw(session.dir,s.native_name);
    Object.assign(s,pin,{status:'closed',closed_at:receipt.at,close_prepared:true,
      request_count:receipt.count,pending_count:receipt.pendingCount,failed_count:receipt.failed});
  } else s.status = 'aborted';
  s.ticket = null; s.last_receipt = value;
  await save(session,s);
  return view(session,s);
}

function proposal(s) {
  if (s.status === awaiting.start) return {number:1,label:s.first_label,tf:s.first_tf ?? null};
  if (s.status === awaiting.step) return {number:s.steps.length+1,label:s.ticket.label,tf:s.ticket.tf ?? null};
  return null;
}

function pageNumber(text,defaultValue,min,max) {
  if (text === undefined) return defaultValue;
  const number = Number(text);
  check(/^(0|[1-9]\d*)$/.test(text) && number >= min && number <= max,'INVALID_PAGE');
  return number;
}

function stepsView(s,arg) {
  const offset = pageNumber(arg.offset,0,0,MAX_STEPS), limit = pageNumber(arg.limit,DEFAULT_PAGE,1,MAX_PAGE);
  const total = s.steps.length, end = Math.min(total,offset+limit);
  const row = i => ({number:i+1,label:s.steps[i].label,tf:s.steps[i].tf ?? null});
  return {id:s.id,status:s.status,total,offset,next_offset:end < total ? end : null,
    steps:s.steps.slice(offset,end).map((_,i)=>row(offset+i)),
    current:total ? row(total-1) : null,pending:proposal(s)};
}

async function requestAction(session,s,op,value,tf) {
  const action = op === 'prepare-close' ? 'stop' : op === 'abort' || op === 'step' ? op : null;
  check(action,'INVALID_ARGUMENTS');
  if (s.status === awaiting[action]) {
    check(op !== 'step' || (value === s.ticket.label && tf === s.ticket.tf),'DIFFERENT_PENDING_STEP');
    return view(session,s);
  }
  check(s.status === 'recording' || (op === 'abort' && s.status === 'awaiting_step'),'NOT_RECORDING');
  if (op === 'step') {
    const current = s.steps.at(-1);
    if (s.mode === CLI_STEPS_MODE) {
      if (tf === undefined) tf = current.tf;
      // Lost CLI reply: do not move the boundary or append the same step twice.
      if (s.steps.length > 1 && current.label === value && current.tf === tf)
        return view(session,s);
    }
    check(validLabel(value) && s.steps.length < MAX_STEPS && !s.steps.some(x=>x.label === value),'INVALID_ARGUMENTS');
    checkNextTf(s,tf);
    if (s.mode === CLI_STEPS_MODE) {
      // One shared-clock marker ends the previous interval and opens this one.
      // No browser operation was issued, so no receipt is required or synthesized.
      const at = Date.now();
      check(time(at) && at > current.at,'CLOCK_CONFLICT');
      s.steps.push({label:value,at,...tagged(tf)});
      s.last_receipt = null;
      await save(session,s);
      return view(session,s);
    }
  }
  makeTicket(session,s,action,value,tf);
  if (action === 'stop' && s.mode === CLI_STEPS_MODE)
    check(s.ticket.at > s.steps.at(-1).at,'CLOCK_CONFLICT');
  await save(session,s);
  return view(session,s);
}

export async function mcpCommand(session,op,arg,value) {
  if (op === 'steps') return stepsView(await load(session),arg);
  if (op === 'status') return view(session,await load(session));
  if (op === 'finish') {
    const s = await load(session);
    check(s.status === 'closed','MCP_STOP_ACK_REQUIRED');
    return finishRecording(session.dir,s);
  }
  return withSessionLock(session.dir,async () => {
    const s = await load(session);
    return op === 'ack' ? acknowledge(session,s,arg.receipt) : requestAction(session,s,op,value,arg.tf);
  });
}

export { resolveSession };
export async function listMcp() {
  const recordings = [];
  let skipped = 0;
  for (const id of await listSessionIds()) {
    try {
      const session = await resolveSession(id);
      const row = await view(session,await load(session));
      delete row.mcp_action;
      recordings.push(row);
    }
    catch { skipped++; }
  }
  return {recordings,skipped};
}
