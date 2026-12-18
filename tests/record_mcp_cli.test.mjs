import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import test from 'node:test';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
test('POSIX launcher runs bootstrap-path directly', {skip:process.platform === 'win32'}, async () => {
  const {stdout} = await promisify(execFile)(bin,['bootstrap-path']);
  assert.equal(stdout.trimEnd(),fileURLToPath(new URL('../skills/har2load-record/scripts/mcp-bootstrap.js',import.meta.url)));
});
test('step runs in Node with child processes forbidden', {
  skip: !process.allowedNodeEnvironmentFlags.has('--permission'),
}, async t => {
  const cwd = await mkdtemp(join(tmpdir(),'h2l-node-only-'));
  t.after(() => rm(cwd,{recursive:true,force:true}));
  const run = (...args) => promisify(execFile)(process.execPath,
    ['--permission','--allow-fs-read=*','--allow-fs-write=*',...args],{cwd});
  await assert.rejects(run('-e',`require('node:child_process').spawnSync(process.execPath,['-v'])`),
    e => e.stderr.includes('ERR_ACCESS_DENIED'));
  const cli = async (...args) => JSON.parse((await run(bin,...args)).stdout);
  const first = await cli('start','--context',`ctx_${'c'.repeat(32)}`,'--output-dir','session',
    'Node only','--step','First','--tf','TF_Test');
  const {ticket} = JSON.parse(await readFile(join(cwd,'session','state.json')));
  const second = await cli('step','Second','--receipt',`h2l1:${ticket.nonce}:start:${ticket.at}`);
  assert.equal(second.step_tf,'TF_Test');
  assert.equal((await cli('step','Third','--id',first.id.slice(4,10))).step_number,3);
  assert.equal((await cli('step','Fourth','--id',first.id)).step_number,4);
  assert.equal((await cli('prepare-close')).status,'awaiting_stop');
});
test('no-config CLI refuses unconfirmed starts, wrong receipts and missing flushes', async t => {
  const cwd = await mkdtemp(join(tmpdir(), 'h2l-mcp-cli-'));
  t.after(() => rm(cwd,{recursive:true,force:true}));
  const env = {...process.env};
  const cli = async (...argv) => {
    try { return JSON.parse((await promisify(execFile)(process.execPath,[bin,...argv],{cwd,env})).stdout); }
    catch(e) { if(e.code !== 2) throw e; return JSON.parse(e.stdout); }
  };
  const ctx = 'ctx_'+'a'.repeat(32), dir = join(cwd,'new recording');
  for (const op of ['hook-path','contexts','ack']) assert.equal((await cli(op)).error,'UNKNOWN_COMMAND');
  assert.doesNotMatch((await promisify(execFile)(process.execPath,[bin,'--help'])).stdout,/\back\b/i);
  assert.equal((await cli('start','--context',ctx,'Scenario','--step','One')).error,'INVALID_ARGUMENTS');
  assert.deepEqual(await readdir(cwd),[]);
  const first = await cli('start','--context',ctx,'--output-dir',dir,'Scenario','--step','One');
  assert.equal(first.status,'awaiting_start');
  const id = first.id, args = ['--id',id];
  assert.ok((await cli('step',...args,'Two')).error);
  assert.ok((await cli('finish',...args)).error);
  assert.ok((await cli('step',...args,'Two','--receipt','arbitrary')).error);
  assert.ok((await cli('start','--context',ctx,'--output-dir',join(cwd,'other'),'S','--step','One')).error);
  assert.deepEqual((await cli('status',...args)).mcp_action,first.mcp_action);
  const ticket = async () => JSON.parse(await readFile(join(dir,'state.json'),'utf8')).ticket.nonce;
  const start = `h2l1:${await ticket()}:start:${Date.now()}`;
  const step = await cli('step',...args,'Two','--receipt',start);
  assert.equal(step.status,'recording');
  assert.equal(step.step_number,2);
  assert.equal(step.mcp_action,undefined);
  assert.ok((await cli('step',...args,'Three','--receipt',start)).error);
  const second = `h2l1:${'0'.repeat(32)}:step:${Date.now()}`;
  assert.ok((await cli('prepare-close',...args,'--receipt',second)).error);
  const stop = await cli('prepare-close',...args);
  assert.equal(stop.status,'awaiting_stop');
  assert.ok((await cli('finish',...args,'--receipt',second)).error);
  assert.ok((await cli('finish',...args,'--receipt',start)).error);
  assert.deepEqual((await cli('prepare-close',...args)).mcp_action,stop.mcp_action);
  assert.ok((await cli('step',...args,'Three')).error);
  assert.ok((await cli('finish',...args)).error);
  const receipt = `h2l1:${await ticket()}:stop:${Date.now()}:0:0:0`;
  assert.ok((await cli('finish',...args,'--receipt',receipt)).error); // No native export was written.
  assert.ok(!(await readdir(dir)).some(name=>name.endsWith('.mcp.js')));
  assert.equal(stop.mcp_action.filename,undefined);
  assert.equal(typeof stop.mcp_action.code,'string');
  // An old or unrelated file in the project is not a source of MCP code.
  await writeFile(join(dir,'stop.mcp.js'),'not recorder code');
  assert.deepEqual((await cli('status',...args)).mcp_action,stop.mcp_action);

  const otherDir = join(cwd,'abort test');
  const other = await cli('start','--context','ctx_'+'b'.repeat(32),'--output-dir',otherDir,'Other','--step','One');
  const otherArgs = ['--id',other.id];
  const otherTicket = async () => JSON.parse(await readFile(join(otherDir,'state.json'),'utf8')).ticket.nonce;
  const accepted = `h2l1:${await otherTicket()}:start:${Date.now()}`;
  assert.equal((await cli('abort',...otherArgs,'--receipt',accepted)).status,'awaiting_abort');
  assert.ok((await cli('abort',...otherArgs,'--receipt',accepted)).error);
  assert.equal((await cli('abort',...otherArgs,'--receipt',`h2l1:${await otherTicket()}:abort`)).status,'aborted');
  // The retired registry location is never used, even if an old environment sets it.
  env.HAR2LOAD_RECORD_HOME = join(cwd,'not-a-directory');
  await writeFile(env.HAR2LOAD_RECORD_HOME,'');
  const listing = await cli('list');
  assert.ok(listing.recordings.some(row=>row.id === other.id));
  assert.equal(listing.partial,undefined);
});
