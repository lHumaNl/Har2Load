import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { link, mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { validTf } from '../skills/har2load-record/scripts/recorder-common.mjs';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record',import.meta.url));
const run = promisify(execFile);
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const auth = 'TF_Auth', search = 'TF_Search';
const first = {number:1,label:'Log in',tf:auth}, second = {number:2,label:'Choose',tf:auth};
const third = {number:3,label:'Find',tf:search};
const tags = tf => tf ? ['--tf',tf] : [];

async function fixture(t) {
  const cwd = await realpath(await mkdtemp(join(tmpdir(),'record-fragments-')));
  t.after(() => rm(cwd,{recursive:true,force:true}));
  const dir = join(cwd,'project output'), journal = join(dir,'state.json');
  const state = async () => JSON.parse(await readFile(journal));
  let now = Date.UTC(2026,0,1);
  async function cli(code,...args) {
    let response;
    const clock = `data:text/javascript,${encodeURIComponent(`Date.now = () => ${++now}`)}`;
    try { response = await run(process.execPath,['--import',clock,bin,...args],{cwd}); }
    catch (error) { response = error; }
    assert.equal(response.code ?? 0,code,response.stdout);
    return JSON.parse(response.stdout);
  }
  const start = (code,...extras) => cli(code,'start','--context',`ctx_${'a'.repeat(32)}`,
    '--output-dir',dir,'Scenario','--step',first.label,...extras);
  return {cli,start,state,dir,cwd,journal,setTime:at=>{now=at-1;}};
}

async function session(t,tf) {
  const f = await fixture(t);
  const {id} = await f.start(0,...tags(tf));
  const cmd = (code,op,...args) => f.cli(code,op,'--id',id,...args);
  const mark = (code,label,...extras) => cmd(code,'step',label,...extras);
  async function started() {
    // Seed a recorded first step for the isolated journal/TF checks. Real
    // bootstrap markers are exercised by the CLI round-trip tests.
    const state = await f.state();
    const {ticket} = state;
    state.steps.push({label:first.label,at:ticket.at,...(tf ? {tf} : {})});
    state.status = 'recording';
    state.last_receipt = `h2l1:${ticket.nonce}:start:${ticket.at}`;
    state.ticket = null;
    await writeFile(f.journal,JSON.stringify(state));
    f.setTime(ticket.at+2);
  }
  return {...f,id,cmd,mark,started};
}

test('TF identifiers are exact bounded ASCII tokens and bad starts do not claim a context', async t => {
  for (const tf of ['TF_A','TF_a9._-',`TF_${'A'.repeat(60)}`]) assert.equal(validTf(tf),true);
  for (const tf of ['tf_A','TF_','TF_1A','TF_A/B','TF_A\n','TF_é',`TF_${'A'.repeat(61)}`,null])
    assert.equal(validTf(tf),false);
  const f = await fixture(t);
  assert.deepEqual(await f.start(2,'--tf',' TF_A'),{error:'INVALID_TF'});
  assert.deepEqual(await f.start(2,'--tf',auth,'--tf',search),{error:'INVALID_ARGUMENTS'});
  assert.deepEqual(await readdir(f.cwd),[]);
});

test('untagged journals never gain tag fields or accept a later opt-in', async t => {
  const f = await session(t);
  assert.equal((await f.cmd(0,'steps')).pending.tf,null);
  await f.started();
  assert.deepEqual(await f.mark(2,second.label,...tags(auth)),{error:'UNTAGGED_RECORDING'});
  assert.equal((await f.mark(0,second.label)).status,'recording');
  const state = await f.state();
  assert.ok(!Object.hasOwn(state,'first_tf') && state.steps.every(step => !Object.hasOwn(step,'tf')));
  assert.equal((await f.cmd(0,'steps')).current.tf,null);
});

test('one command commits a marker and inherits the current TF until an explicit switch', async t => {
  const f = await session(t,auth);
  assert.equal((await f.mark(2,second.label)).error,'RECEIPT_REQUIRED');
  const {ticket} = await f.state();
  await f.started();
  const step = await f.mark(0,second.label);
  assert.equal(step.mode,'mcp_native_v2');
  assert.equal(step.status,'recording');
  assert.equal(step.step_number,2);
  assert.equal(step.step_tf,auth);
  assert.equal(step.step_label,second.label);
  assert.equal(step.pending_tf,null);
  assert.ok(!Object.hasOwn(step,'mcp_action'));
  const bytes = await readFile(f.journal);
  assert.deepEqual(await f.mark(0,second.label),step);
  assert.deepEqual(await f.mark(0,second.label,...tags(auth)),step);
  await f.mark(2,second.label,...tags(search));
  await f.mark(2,'Unexpected','--receipt',`h2l1:${ticket.nonce}:start:${ticket.at}`);
  assert.deepEqual(await readFile(f.journal),bytes);
  await f.mark(0,third.label,...tags(search));
  assert.equal((await f.mark(0,'Details')).step_tf,search);
  assert.deepEqual((await f.cmd(0,'steps')).steps,[first,second,third,
    {number:4,label:'Details',tf:search}]);
  assert.equal((await f.state()).ticket,null);
  await f.mark(2,second.label);
  assert.equal((await f.mark(2,'Back',...tags(auth))).error,'TF_NOT_CONTIGUOUS');
  await f.cmd(0,'prepare-close');
  await f.mark(2,'After stop');
});

test('local marker refuses a tied or regressing clock without journal changes', async t => {
  const f = await session(t,auth);
  await f.started();
  const at = (await f.state()).steps[0].at, bytes = await readFile(f.journal);
  for (const invalid of [at,at-1]) {
    f.setTime(invalid);
    assert.deepEqual(await f.mark(2,second.label),{error:'CLOCK_CONFLICT'});
    assert.deepEqual(await readFile(f.journal),bytes);
  }
  f.setTime(at+100);
  await f.mark(0,second.label);
  assert.equal((await f.state()).steps[1].at,at+100);
  const marked = await readFile(f.journal);
  for (const invalid of [at+10,at+100]) {
    f.setTime(invalid);
    assert.deepEqual(await f.cmd(2,'prepare-close'),{error:'CLOCK_CONFLICT'});
    assert.deepEqual(await readFile(f.journal),marked);
  }
  f.setTime(at+101);
  assert.equal((await f.cmd(0,'prepare-close')).status,'awaiting_stop');
});

test('unsupported journals never issue an action, accept a receipt or change on disk', async t => {
  const f = await session(t,auth);
  assert.deepEqual(await f.cmd(0,'steps'),{id:f.id,status:'awaiting_start',total:0,offset:0,
    next_offset:null,steps:[],current:null,pending:first});
  const {ticket} = await f.state();
  await f.started();
  const active = await f.state();
  const old = {mode:'mcp_native_v1',clock_policy:'mcp_observed_boundaries_v1'};
  const pending = {status:'awaiting_step',ticket:{...ticket,op:'step',label:second.label,tf:auth}};
  const receipt = `h2l1:${ticket.nonce}:step:${ticket.at+1}`;
  for (const patch of [old,{...old,...pending},pending,{clock_policy:undefined},
    {capture_identity_policy:'private_export_at_stop_ack_v1'}]) {
    const bytes = JSON.stringify({...active,...patch});
    await writeFile(f.journal,bytes);
    for (const args of [['status'],['step',second.label,...tags(auth)],['abort','--receipt',receipt],
      ['prepare-close'],['abort'],['finish']])
      assert.deepEqual(await f.cmd(2,...args),{error:'INVALID_MCP_JOURNAL'});
    assert.equal(await readFile(f.journal,'utf8'),bytes);
  }
  assert.deepEqual(await f.cli(0,'list'),{recordings:[],partial:true,skipped_count:1});
  assert.deepEqual(await readdir(f.dir),['state.json']);
});

test('4096 local steps include start; a retry at the limit is still safe', async t => {
  const f = await session(t);
  await f.started();
  const state = await f.state(), start = state.steps[0].at;
  for (let i=1;i<4095;i++) state.steps.push({label:`Step ${i+1}`,at:start+i});
  state.last_receipt = null;
  await writeFile(f.journal,JSON.stringify(state));
  f.setTime(start+4095);
  const last = await f.mark(0,'Step 4096');
  assert.equal(last.step_number,4096);
  assert.deepEqual(await f.mark(0,'Step 4096'),last);
  assert.deepEqual(await f.mark(2,'Step 4097'),{error:'INVALID_ARGUMENTS'});
  assert.equal((await f.cmd(0,'prepare-close')).step_number,4096);
});

test('a stale step receipt cannot pass through abort recovery', async t => {
  const f = await session(t,auth);
  await f.started();
  const state = await f.state();
  const receipt = state.last_receipt.replace(':start:',':step:');
  const bytes = JSON.stringify({...state,last_receipt:receipt});
  await writeFile(f.journal,bytes);
  assert.deepEqual(await f.cmd(2,'abort','--receipt',receipt),{error:'MCP_RECEIPT_MISMATCH'});
  assert.equal(await readFile(f.journal,'utf8'),bytes);
});

async function threeSteps(t) {
  const f = await session(t,auth);
  await f.started();
  await f.mark(0,second.label);
  await f.mark(0,third.label,...tags(search));
  return f;
}

test('pages retain absolute step numbers and current; switched TF cannot recur', async t => {
  const f = await threeSteps(t);
  assert.deepEqual(await f.mark(2,'Repeat',...tags(auth)),{error:'TF_NOT_CONTIGUOUS'});
  for (const alias of ['TF_AUTH','TF_search'])
    assert.deepEqual(await f.mark(2,'Repeat',...tags(alias)),{error:'TF_CASE_CONFLICT'});
  assert.deepEqual(await f.cmd(0,'steps','--offset','1','--limit','1'),{id:f.id,status:'recording',
    total:3,offset:1,next_offset:2,steps:[second],current:third,pending:null});
  for (const args of [['--offset','1.5'],['--limit','101'],['--limit','0'],['--offset','4097']])
    assert.deepEqual(await f.cmd(2,'steps',...args),{error:'INVALID_PAGE'});
  await f.cmd(0,'prepare-close');
  assert.equal((await f.cmd(0,'steps')).pending,null);
});

test('64 distinct TFs are allowed; a 65th fails as a new or committed step', async t => {
  const f = await session(t,auth);
  await f.started();
  const state = await f.state(), firstAt = state.steps[0].at;
  state.steps[0].at -= 63;
  for (let i=2;i<=63;i++) state.steps.push({label:`Phase ${i}`,tf:`TF_Phase${i}`,at:firstAt-64+i});
  await writeFile(f.journal,JSON.stringify(state));
  await f.mark(0,'Phase 64','--tf','TF_Phase64');
  assert.deepEqual(await f.mark(2,'Another','--tf','TF_Phase65'),{error:'TF_LIMIT'});
  assert.equal((await f.mark(0,'Another')).step_tf,'TF_Phase64');
  const invalid = await f.state();
  invalid.steps.at(-1).tf = 'TF_Phase65';
  await writeFile(f.journal,JSON.stringify(invalid));
  assert.deepEqual(await f.cmd(2,'steps'),{error:'INVALID_MCP_JOURNAL'});
});

test('journal reads reject missing, invalid, recurring and incompatible tags', async t => {
  const f = await threeSteps(t);
  await f.mark(0,'Details',...tags(search));
  await f.cmd(0,'prepare-close');
  const original = await f.state();
  for (const edit of [s=>delete s.first_tf, s=>delete s.steps[0].tf, s=>{s.first_tf='bad'},
    s=>{s.steps[1].tf=search;s.steps[2].tf=auth}, s=>{s.steps[1].tf='TF_auth'}, s=>{s.ticket.tf='TF_SEARCH'},
    s=>{s.ticket.label='Unexpected'}, s=>delete s.steps.at(-1).tf]) {
    const changed = structuredClone(original);
    edit(changed);
    const bytes = JSON.stringify(changed);
    await writeFile(f.journal,bytes);
    assert.ok((await f.cmd(2,'steps')).error);
    assert.equal(await readFile(f.journal,'utf8'),bytes);
  }
});

async function closedFixture(t,assigned) {
  const f = await threeSteps(t);
  const {steps,native_name} = await f.state();
  const times = assigned ? [steps[2].at+1,steps[0].at,steps[0].at+1] : [steps[0].at];
  f.setTime(steps[2].at+2);
  const entries = times.map(at => ({startedDateTime:new Date(at).toISOString(),
    request:{method:'GET',url:'https://synthetic.invalid/'},response:{status:200,content:{size:2,text:'ok'}}}));
  const raw = Buffer.from(JSON.stringify({log:{version:'1.2',entries}}));
  await f.cmd(0,'prepare-close');
  await writeFile(join(f.dir,native_name),raw);
  const state = await f.state();
  const {nonce,at} = state.ticket;
  await writeFile(join(f.dir,'raw.har'),raw);
  await writeFile(f.journal,JSON.stringify({...state,ticket:null,status:'closed',closed_at:at,
    close_prepared:true,capture_bytes:raw.length,capture_sha256:digest(raw),request_count:entries.length,
    pending_count:0,failed_count:0,last_receipt:`h2l1:${nonce}:stop:${at}:${entries.length}:0:0`}));
  return {...f,raw};
}

for (const assigned of [true,false]) {
  test(`finish seals the exact TF map and rejects tampering (has mapped entries: ${assigned})`, async t => {
    const f = await closedFixture(t,assigned), manifest = await f.cmd(3,'finish');
    const {tf_map,steps,annotated} = manifest.paths;
    assert.equal(manifest.status,'review_required');
    assert.equal(manifest.clock_policy,'mcp_start_stop_cli_steps_v1');
    assert.equal(manifest.unassigned_count,1);
    assert.equal(basename(tf_map),'tf-map.json');
    if (assigned) assert.equal(dirname(tf_map),dirname(steps));
    else assert.deepEqual([steps,annotated],[null,null]);
    const bytes = await readFile(tf_map);
    assert.equal(manifest.tf_map_sha256,digest(bytes));
    assert.deepEqual(JSON.parse(bytes),{schema_version:'1.0',capture_sha256:digest(f.raw),
      annotated_sha256:assigned ? digest(await readFile(annotated)) : null,entry_count:assigned ? 3 : 1,
      steps:[{...first,entries:assigned ? [2] : []},{...second,entries:[]},{...third,entries:assigned ? [0] : []}]});
    assert.deepEqual(await f.cmd(3,'finish'),manifest);
    const altered = Buffer.concat([bytes,Buffer.from('\n')]);
    await writeFile(tf_map,altered);
    await writeFile(join(f.dir,'manifest.json'),`${JSON.stringify({...manifest,tf_map_sha256:digest(altered)})}\n`);
    assert.ok((await f.cmd(2,'finish')).error);
    assert.deepEqual(await readFile(tf_map),altered);
  });
}

test('concurrent all-unassigned finishes keep the single winning TF-only stage', async t => {
  const f = await closedFixture(t,false);
  const results = await Promise.all([f.cmd(3,'finish'),f.cmd(3,'finish')]);
  assert.deepEqual(results[0],results[1]);
  const stage = dirname(results[0].paths.tf_map);
  assert.deepEqual((await readdir(f.dir)).filter(n=>n.startsWith('.finish-')),[basename(stage)]);
  assert.deepEqual(await readdir(stage),['tf-map.json']);
  if (process.platform !== 'win32') {
    // POSIX publication may be interrupted between linking and unlinking the staged manifest.
    await link(join(f.dir,'manifest.json'),join(stage,'manifest.json'));
    assert.equal((await f.cmd(0,'status')).status,'review_required');
    assert.deepEqual(await f.cmd(3,'finish'),results[0]);
  }
});
