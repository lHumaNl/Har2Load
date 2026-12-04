import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import test from 'node:test';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
test('no-config CLI refuses unacknowledged starts, wrong receipts and missing flushes', async t => {
  const cwd = await mkdtemp(join(tmpdir(), 'h2l-mcp-cli-'));
  t.after(() => rm(cwd,{recursive:true,force:true}));
  const env = {...process.env}; delete env.HAR2LOAD_RECORD_HOME;
  const cli = async (...argv) => {
    try { return JSON.parse((await promisify(execFile)(process.execPath,[bin,...argv],{cwd,env})).stdout); }
    catch(e) { if(e.code !== 2) throw e; return JSON.parse(e.stdout); }
  };
  const ctx = 'ctx_'+'a'.repeat(32), dir = join(cwd,'new recording');
  const first = await cli('start','--context',ctx,'--output-dir',dir,'Scenario','--step','One');
  assert.equal(first.status,'awaiting_start');
  const id = first.id, args = ['--id',id];
  assert.ok((await cli('step',...args,'Two')).error);
  assert.ok((await cli('finish',...args)).error);
  assert.ok((await cli('ack',...args,'--receipt','arbitrary')).error);
  assert.ok((await cli('start','--context',ctx,'--output-dir',join(cwd,'other'),'S','--step','One')).error);
  assert.deepEqual((await cli('status',...args)).mcp_action,first.mcp_action);
  const ticket = async () => JSON.parse(await readFile(join(dir,'state.json'),'utf8')).ticket.nonce;
  const start = `h2l1:${await ticket()}:start:${Date.now()}`;
  assert.equal((await cli('ack',...args,'--receipt',start)).status,'recording');
  assert.equal((await cli('ack',...args,'--receipt',start)).step_number,1);
  assert.equal((await cli('step',...args,'Two')).status,'awaiting_step');
  assert.ok((await cli('ack',...args,'--receipt',start)).error);
  const second = `h2l1:${await ticket()}:step:${Date.now()}`;
  assert.equal((await cli('ack',...args,'--receipt',second)).step_number,2);
  const stop = await cli('prepare-close',...args);
  assert.equal(stop.status,'awaiting_stop');
  assert.ok((await cli('ack',...args,'--receipt',second)).error);
  assert.ok((await cli('ack',...args,'--receipt',start)).error);
  assert.deepEqual((await cli('prepare-close',...args)).mcp_action,stop.mcp_action);
  assert.ok((await cli('step',...args,'Three')).error);
  assert.ok((await cli('finish',...args)).error);
  const receipt = `h2l1:${await ticket()}:stop:${Date.now()}:0:0:0`;
  assert.ok((await cli('ack',...args,'--receipt',receipt)).error); // No native export was written.
  await writeFile(first.mcp_action.filename,'not recorder code');
  await writeFile(stop.mcp_action.filename,'not recorder code');
  assert.ok((await cli('status',...args)).error); // never recommend an altered runnable file

  const otherDir = join(cwd,'abort test');
  const other = await cli('start','--context','ctx_'+'b'.repeat(32),'--output-dir',otherDir,'Other','--step','One');
  const otherArgs = ['--id',other.id];
  const otherTicket = async () => JSON.parse(await readFile(join(otherDir,'state.json'),'utf8')).ticket.nonce;
  const accepted = `h2l1:${await otherTicket()}:start:${Date.now()}`;
  assert.equal((await cli('ack',...otherArgs,'--receipt',accepted)).status,'recording');
  assert.equal((await cli('abort',...otherArgs)).status,'awaiting_abort');
  assert.ok((await cli('ack',...otherArgs,'--receipt',accepted)).error);
  assert.equal((await cli('ack',...otherArgs,'--receipt',`h2l1:${await otherTicket()}:abort`)).status,'aborted');
  // An inaccessible compatibility store does not hide native recordings.
  env.HAR2LOAD_RECORD_HOME = join(cwd,'not-a-directory');
  await writeFile(env.HAR2LOAD_RECORD_HOME,'');
  const listing = await cli('list');
  assert.ok(listing.recordings.some(row=>row.id === other.id));
  assert.equal(listing.partial,true);
});
