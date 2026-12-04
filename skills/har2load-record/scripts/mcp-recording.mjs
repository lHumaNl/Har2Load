// The MCP owns its BrowserContext. This CLI owns the private disk journal.
// Neither side invents a successful operation on behalf of the other.
import { randomBytes } from 'node:crypto';
import { join } from 'node:path';
import { MAX_REQUESTS, MAX_STEPS, MiB, digest, validLabel } from './recorder-common.mjs';
import { finishRecording } from './finish-recording.mjs';
import { renderMcpAction } from './mcp-actions.mjs';
import { createSession, listSessionIds, readPrivate, replacePrivate, resolveSession,
  sealNativeRaw, withSessionLock, writeNew } from './mcp-store.mjs';

const policy = 'private_export_at_stop_ack_v1';
const mode = 'mcp_native_v1';
const file = 'state.json';
const hex = () => randomBytes(16).toString('hex');
const check = (v,code) => { if (!v) throw new Error(code); };
const encode = value => Buffer.from(JSON.stringify(value));
const time = v => Number.isSafeInteger(v) && v > 0 && v <= 8_640_000_000_000_000;
const awaiting = {start:'awaiting_start',step:'awaiting_step',stop:'awaiting_stop',abort:'awaiting_abort'};
const pending = state => Object.values(awaiting).includes(state.status);
const actionName = (s,op) => op === 'step' ? `step-${s.steps.length+1}.mcp.js` : `${op}.mcp.js`;

function valid(session,s) {
  check(s?.mode === mode && s.context === session.context && s.id === session.id &&
    s.directory === session.dir && validLabel(s.scenario) && validLabel(s.first_label) &&
    /^native-[a-f0-9]{32}\.har$/.test(s.native_name) && Array.isArray(s.steps) &&
    s.steps.length <= MAX_STEPS && s.steps.every((x,i) => validLabel(x?.label) && time(x.at) &&
      (!i || s.steps[i-1].at < x.at)) && new Set(s.steps.map(x=>x.label)).size === s.steps.length &&
    ['recording','closed','aborted','unavailable',...Object.values(awaiting)].includes(s.status),
  'INVALID_MCP_JOURNAL');
  if (pending(s)) check(s.ticket && Object.hasOwn(awaiting,s.ticket.op) &&
    awaiting[s.ticket.op] === s.status && /^[a-f0-9]{32}$/.test(s.ticket.nonce) &&
    /^[a-f0-9]{64}$/.test(s.ticket.sha256) && time(s.ticket.at),'INVALID_MCP_TICKET');
  else check(s.ticket === null,'INVALID_MCP_JOURNAL');
  if (s.status === 'awaiting_step') check(validLabel(s.ticket.label) &&
    !s.steps.some(x=>x.label === s.ticket.label),'INVALID_MCP_TICKET');
  if (s.status !== 'awaiting_start') check(s.steps.length > 0,'INVALID_MCP_JOURNAL');
  return s;
}

async function load(session) {
  return valid(session, JSON.parse(await readPrivate(session.dir,file,6*MiB)));
}

async function save(session,s,first=false) {
  valid(session,s);
  const bytes = encode(s);
  check(bytes.length <= 6*MiB,'STATE_TOO_LARGE');
  await (first ? writeNew : replacePrivate)(session.dir,file,bytes);
}

async function makeTicket(session,s,op,label) {
  const nonce = hex();
  const action = renderMcpAction({op,nonce,context:s.context,id:s.id,
    ...(op === 'start' ? {raw:join(session.dir,s.native_name)} : {})});
  const bytes = Buffer.from(action);
  await writeNew(session.dir,actionName(s,op),bytes);
  s.ticket = {op,nonce,sha256:digest(bytes),at:Date.now(),...(op === 'step' ? {label} : {})};
  s.status = awaiting[op];
}

async function view(session,s) {
  const result = {id:s.id,context:s.context,scenario:s.scenario,status:s.status,mode,liveness:'not_probed',
    step_number:s.steps.length,step_label:s.steps.at(-1)?.label ?? null};
  if (pending(s)) {
    const name = actionName(s,s.ticket.op);
    const bytes = await readPrivate(session.dir,name,256*1024);
    check(digest(bytes) === s.ticket.sha256,'MCP_ACTION_CHANGED');
    result.mcp_action = {tool:'browser_run_code_unsafe',filename:join(session.dir,name),sha256:s.ticket.sha256};
  }
  if (s.status === 'closed') {
    let m;
    try { m = JSON.parse(await readPrivate(session.dir,'manifest.json',64*1024)); }
    catch(e) { if(e.code !== 'ENOENT') throw e; }
    if (m) {
      check(m.id === s.id && m.context === s.context && m.directory === session.dir &&
        m.capture_sha256 === s.capture_sha256 && ['recorded','review_required'].includes(m.status),
      'INVALID_MANIFEST');
      result.status = m.status;
    }
  }
  return result;
}

export async function beginMcp(context,output,scenario,label) {
  const created = await createSession(output,context);
  const session = {...created,context};
  return withSessionLock(session.dir,async () => {
    const s = {mode,context,id:session.id,directory:session.dir,scenario,first_label:label,
      native_name:`native-${hex()}.har`,steps:[],closed_at:null,close_prepared:false,
      capture_identity_policy:policy,clock_policy:'mcp_observed_boundaries_v1',last_receipt:null};
    await makeTicket(session,s,'start');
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
    s.steps.push({label:receipt.op === 'start' ? s.first_label : s.ticket.label,at:receipt.at});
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

export async function mcpCommand(session,op,arg,value) {
  if (op === 'status') return view(session,await load(session));
  if (op === 'finish') {
    const s = await load(session);
    check(s.status === 'closed','MCP_STOP_ACK_REQUIRED');
    return finishRecording(session.dir,s);
  }
  return withSessionLock(session.dir,async () => {
    const s = await load(session);
    if (op === 'ack') return acknowledge(session,s,arg.receipt);
    const action = op === 'prepare-close' ? 'stop' : op === 'abort' || op === 'step' ? op : null;
    check(action,'INVALID_ARGUMENTS');
    if (s.status === awaiting[action]) {
      check(op !== 'step' || value === s.ticket.label,'DIFFERENT_PENDING_STEP');
      return view(session,s);
    }
    check(s.status === 'recording' || (op === 'abort' && s.status === 'awaiting_step'),'NOT_RECORDING');
    if (op === 'step') {
      check(validLabel(value) && s.steps.length < MAX_STEPS && !s.steps.some(x=>x.label === value),
        'INVALID_ARGUMENTS');
    }
    await makeTicket(session,s,action,value);
    await save(session,s);
    return view(session,s);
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
