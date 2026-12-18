// The MCP owns its BrowserContext. This CLI owns the project journal.
// Neither side invents a successful operation on behalf of the other.
import { randomBytes } from 'node:crypto';
import { join } from 'node:path';
import { RECORDING_PROFILE, MAX_REQUESTS, MAX_STEPS, MiB, checkNextTf, digest, json,
  validLabel, validRecorderMode, validTf, validTfSequence } from './recorder-common.mjs';
import { finishRecording, inspectStagedPublication } from './finish-recording.mjs';
import { renderMcpAction } from './mcp-actions.mjs';
import { createSession, listSessionIds, readChecked, readLocalReceipt, replaceJournal, resolveSession,
  sealNativeRaw, withSessionLock, writeNew } from './mcp-store.mjs';

const file = 'state.json';
const hex = () => randomBytes(16).toString('hex');
const check = (v,code) => { if (!v) throw new Error(code); };
const encode = value => Buffer.from(JSON.stringify(value));
const time = v => Number.isSafeInteger(v) && v > 0 && v <= 8_640_000_000_000_000;
const awaiting = {start:'awaiting_start',stop:'awaiting_stop',abort:'awaiting_abort'};
const pending = state => Object.values(awaiting).includes(state.status);
const tagged = tf => tf == null ? {} : {tf};
const DEFAULT_PAGE = 50, MAX_PAGE = 100;

function validTicket(s) {
  if (!pending(s)) return check(s.ticket === null,'INVALID_MCP_JOURNAL');
  check(s.ticket && Object.hasOwn(awaiting,s.ticket.op) &&
    awaiting[s.ticket.op] === s.status && /^[a-f0-9]{32}$/.test(s.ticket.nonce) &&
    /^[a-f0-9]{64}$/.test(s.ticket.sha256) && time(s.ticket.at),'INVALID_MCP_TICKET');
  check(s.ticket.tf === undefined && s.ticket.label === undefined,'INVALID_MCP_TICKET');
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

function makeTicket(session,s,op) {
  const nonce = hex();
  s.ticket = {op,nonce,sha256:digest(actionCode(session,s,op,nonce)),at:Date.now()};
  s.status = awaiting[op];
}

function issuedCode(session,s) {
  const code = actionCode(session,s,s.ticket.op,s.ticket.nonce);
  check(digest(code) === s.ticket.sha256,'MCP_ACTION_CHANGED');
  return code;
}

async function publishedManifest(dir, s) {
  try {
    const bytes = readChecked(dir,'manifest.json',64*1024);
    // Missing LF can mean a concurrent write, even if the JSON parses.
    if (bytes.at(-1) === 10) {
      const manifest = JSON.parse(bytes);
      check(bytes.equals(json(manifest)), 'INVALID_MANIFEST');
      return manifest;
    }
  } catch (error) {
    if (error.code === 'ENOENT') return undefined;
    if (!['UNSAFE_FILE','FILE_CHANGED'].includes(error.code)) throw error;
  }
  // Verify a changing snapshot or historical two-name publication in full.
  const manifest = await inspectStagedPublication(dir,s);
  check(digest(readChecked(dir,file,6*MiB)) === manifest.state_sha256,'INVALID_MANIFEST');
  return manifest;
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
    const code = issuedCode(session,s);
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
    const s = {...RECORDING_PROFILE,context,id:session.id,directory:session.dir,scenario,first_label:label,
      ...(tf === undefined ? {} : {first_tf:tf}),
      native_name:`native-${hex()}.har`,steps:[],closed_at:null,close_prepared:false,
      last_receipt:null};
    makeTicket(session,s,'start');
    await save(session,s,true);
    return view(session,s);
  });
}

function parseReceipt(s,value) {
  check(typeof value === 'string' && value.length < 200,'INVALID_MCP_RECEIPT');
  const [tag,nonce,op,...fields] = value.split(':');
  check(pending(s) && tag === 'h2l1' && nonce === s.ticket.nonce && op === s.ticket.op,'MCP_RECEIPT_MISMATCH');
  check(fields.length === ({start:1,stop:4,abort:0})[op] &&
    fields.every(f=>/^(0|[1-9]\d*)$/.test(f) && String(Number(f)) === f),'INVALID_MCP_RECEIPT');
  const [at,count,pendingCount,failed] = fields.map(Number);
  if (op !== 'abort') check(time(at) && at >= s.ticket.at && at <= Date.now(),'CLOCK_CONFLICT');
  // A failed request has already left the pending set.
  if (op === 'stop') check(at > s.steps.at(-1).at && count <= MAX_REQUESTS &&
    pendingCount + failed <= count,'INVALID_MCP_RECEIPT');
  return {op,at,count,pendingCount,failed};
}

function matchingReceipt(session,s,value,required=true) {
  issuedCode(session,s);
  if (value !== undefined) return {...parseReceipt(s,value),value};
  try {
    value = readLocalReceipt(session,s.native_name,s.ticket.op);
    return {...parseReceipt(s,value),value};
  } catch {
    if (required) throw new Error('RECEIPT_REQUIRED');
    return null;
  }
}

// The marker is part of the durable journal. Reads project it without writes;
// a mutation folds the start into the same locked save as the requested change.
function observeLifecycle(session,s,value,required=false) {
  if (s.status !== awaiting.start && s.status !== awaiting.abort) return s;
  const receipt = matchingReceipt(session,s,value,required);
  if (!receipt) return s;
  if (receipt.op === 'start') {
    s.steps.push({label:s.first_label,at:receipt.at,...tagged(s.first_tf)});
    s.status = 'recording';
  } else s.status = 'aborted';
  s.ticket = null;
  s.last_receipt = receipt.value;
  return s;
}

async function sealStop(session,s,value) {
  if (s.status === 'closed') {
    check(value === undefined || (value === s.last_receipt && value.split(':')[2] === 'stop'),
      'MCP_RECEIPT_MISMATCH');
    return s;
  }
  check(s.status === awaiting.stop,'MCP_STOP_REQUIRED');
  const receipt = matchingReceipt(session,s,value);
  const pin = await sealNativeRaw(session.dir,s.native_name);
  Object.assign(s,pin,{status:'closed',closed_at:receipt.at,close_prepared:true,
    request_count:receipt.count,pending_count:receipt.pendingCount,failed_count:receipt.failed,
    ticket:null,last_receipt:receipt.value});
  await save(session,s);
  return s;
}

function proposal(s) {
  if (s.status === awaiting.start) return {number:1,label:s.first_label,tf:s.first_tf ?? null};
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

async function markStep(session,s,label,tf) {
  check(s.status === 'recording','NOT_RECORDING');
  const current = s.steps.at(-1);
  if (tf === undefined) tf = current.tf;
  // Lost CLI reply: do not move the boundary or append the same step twice.
  if (s.steps.length > 1 && current.label === label && current.tf === tf) return view(session,s);
  check(validLabel(label) && s.steps.length < MAX_STEPS && !s.steps.some(x=>x.label === label),'INVALID_ARGUMENTS');
  checkNextTf(s,tf);
  const at = Date.now();
  check(time(at) && at > current.at,'CLOCK_CONFLICT');
  s.steps.push({label,at,...tagged(tf)});
  s.last_receipt = null;
  await save(session,s);
  return view(session,s);
}

async function requestClose(session,s,op) {
  check(op === 'prepare-close' || op === 'abort','INVALID_ARGUMENTS');
  const action = op === 'prepare-close' ? 'stop' : 'abort';
  if (s.status === awaiting[action]) return view(session,s);
  check(s.status === 'recording','NOT_RECORDING');
  makeTicket(session,s,action);
  if (action === 'stop') check(s.ticket.at > s.steps.at(-1).at,'CLOCK_CONFLICT');
  await save(session,s);
  return view(session,s);
}

export async function mcpCommand(session,op,arg,value) {
  if (op === 'steps' || op === 'status') {
    const s = observeLifecycle(session,await load(session));
    return op === 'steps' ? stepsView(s,arg) : view(session,s);
  }
  if (op === 'finish') {
    let s = await load(session);
    if (s.status === awaiting.stop || arg.receipt !== undefined) {
      s = await withSessionLock(session.dir,async () => sealStop(session,await load(session),arg.receipt));
    }
    check(s.status === 'closed','MCP_STOP_REQUIRED');
    return finishRecording(session.dir,s);
  }
  return withSessionLock(session.dir,async () => {
    const s = await load(session);
    if (op === 'abort' && s.status === awaiting.abort) {
      observeLifecycle(session,s,arg.receipt);
      if (s.status === 'aborted') await save(session,s);
      return view(session,s);
    }
    if (op === 'abort' && s.status === 'aborted') {
      check(arg.receipt === undefined || arg.receipt === s.last_receipt,'MCP_RECEIPT_MISMATCH');
      return view(session,s);
    }
    if (s.status === awaiting.start) observeLifecycle(session,s,arg.receipt,true);
    else check(arg.receipt === undefined,'MCP_RECEIPT_MISMATCH');
    if (op === 'step') return markStep(session,s,value,arg.tf);
    return requestClose(session,s,op);
  });
}

export async function listMcp(ids = listSessionIds()) {
  const recordings = [];
  let skipped = 0;
  for (const id of ids) {
    try {
      const session = await resolveSession(id);
      const row = await view(session,observeLifecycle(session,await load(session)));
      delete row.mcp_action;
      recordings.push(row);
    }
    catch { skipped++; }
  }
  return {recordings,skipped};
}

function uniqueId(ids,missing) {
  check(ids.length,missing);
  if (ids.length > 1) throw Object.assign(new Error('AMBIGUOUS_RECORDING'),{candidates:ids});
  return ids[0];
}

export async function selectSession(op,selector) {
  let id = selector;
  if (!id) {
    const ids = listSessionIds(true);
    const {recordings,skipped} = await listMcp(ids);
    check(!skipped && ids.join() === listSessionIds(true).join(),'INCOMPLETE_RECORDING_INDEX');
    // Count unfinished journals across all phases, not just those accepting op.
    // Otherwise an abort could target the wrong session during another start.
    const active = recordings.filter(r => pending(r) || r.status === 'recording' || r.status === 'closed');
    const retry = !active.length && ids.length === 1 && ['status','steps','finish','abort'].includes(op);
    id = uniqueId(retry ? ids : active.map(r => r.id),'NO_ACTIVE_RECORDING');
  } else if (id.length < 36) {
    // Match historical IDs too: finishing a session must not retarget a prefix.
    id = uniqueId(listSessionIds(true).filter(name => name.startsWith(selector)),'UNKNOWN_RECORDING');
  }
  const session = resolveSession(id);
  check(session,'UNKNOWN_RECORDING');
  return session;
}
