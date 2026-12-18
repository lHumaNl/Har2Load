import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash, webcrypto } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { link, mkdir, mkdtemp, opendir, readFile, readdir, realpath, rename, rm, stat, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { runInNewContext } from 'node:vm';
import { mcpCommand } from '../skills/har2load-record/scripts/mcp-recording.mjs';

const bin = fileURLToPath(new URL('../skills/har2load-record/bin/har2load-record', import.meta.url));
const run = promisify(execFile);
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const json = async path => JSON.parse(await readFile(path));

async function recoveryCli(t) {
  const cwd = await realpath(await mkdtemp(join(tmpdir(), 'record-discovery-')));
  t.after(() => rm(cwd, { force: true, recursive: true }));
  async function cli(expectedExit, ...args) {
    let response;
    try { response = await run(process.execPath, [bin, ...args], { cwd }); }
    catch (error) { response = error; }
    assert.equal(response.code ?? 0, expectedExit, response.stdout);
    return JSON.parse(response.stdout);
  }
  return { dir: join(cwd, 'capture'), cli };
}

async function sealedFixture(t, mapped) {
  const { dir, cli } = await recoveryCli(t);
  const { id } = await cli(0, 'start', '--context', `ctx_${'a'.repeat(32)}`, '--output-dir', dir, 'empty', '--step', 'open');
  // Only the post-stop disk state is under test; the ordinary roundtrip below
  // exercises the receipt protocol with a synthetic browser.
  const journal = join(dir, 'state.json'), s = await json(journal);
  const entries = mapped ? [{ startedDateTime: new Date(s.ticket.at + 1).toISOString(),
    request: { method: 'GET', url: 'https://fixture.invalid/' }, response: { status: 200, content: { size: 2, text: 'ok' } } }] : [];
  const raw = Buffer.from(JSON.stringify({ log: { version: '1.2', entries } }));
  await writeFile(join(dir, 'raw.har'), raw);
  await writeFile(journal, JSON.stringify({ ...s, steps: [{ label: 'open', at: s.ticket.at }],
    status: 'closed', close_prepared: true, closed_at: s.ticket.at + 2, ticket: null,
    capture_bytes: raw.length, capture_sha256: digest(raw), request_count: entries.length, pending_count: 0, failed_count: 0 }));
  return { dir, cli, args: ['--id', id] };
}

test('one project session needs no id, including stop, combined finish and verified retry', async t => {
  const {dir,cli} = await recoveryCli(t);
  assert.deepEqual(await cli(2,'status'),{error:'NO_ACTIVE_RECORDING'});
  assert.deepEqual(await readdir(dirname(dir)),[]);
  const journal = join(dir,'state.json');
  const ctx = `ctx_${'c'.repeat(32)}`;
  const {id} = await cli(0,'start','--context',ctx,'--output-dir',dir,'Rooms','--step','Login','--tf','TF_Auth');
  assert.equal((await cli(0,'status')).id,id);
  const {ticket} = await json(journal);
  const start = `h2l1:${ticket.nonce}:start:${ticket.at}`;
  assert.equal((await cli(2,'ack')).error,'UNKNOWN_COMMAND');
  const missingStart = await cli(2,'step','Confirm');
  assert.equal(missingStart.error,'RECEIPT_REQUIRED');
  assert.match(missingStart.hint,/step.*--receipt/);
  assert.deepEqual((await json(journal)).ticket,ticket);
  assert.equal((await cli(2,'finish','--receipt',start)).error,'MCP_STOP_REQUIRED');
  assert.equal((await cli(0,'step','Confirm','--receipt',start)).step_tf,'TF_Auth');
  assert.equal((await cli(0,'steps')).current.label,'Confirm');
  assert.equal((await cli(0,'prepare-close')).status,'awaiting_stop');
  const s = await json(journal);
  const entries = s.steps.map(({at})=>({startedDateTime:new Date(at+1).toISOString(),
    request:{method:'GET',url:'https://synthetic.invalid/'},response:{status:200,content:{size:2,text:'ok'}}}));
  await writeFile(join(dir,s.native_name),JSON.stringify({log:{version:'1.2',entries}}));
  const receipt = `h2l1:${s.ticket.nonce}:stop:${s.ticket.at}:2:0:0`;
  const missing = await cli(2,'finish');
  assert.equal(missing.error,'RECEIPT_REQUIRED');
  assert.match(missing.hint,/finish --receipt/);
  const impossible = receipt.replace(/:2:0:0$/,':2:2:1');
  assert.equal((await cli(2,'finish','--receipt',impossible)).error,'INVALID_MCP_RECEIPT');
  assert.deepEqual(await json(journal),s);
  assert.deepEqual((await readdir(dir)).sort(),[s.native_name,'state.json']);
  for (const args of [[],['--receipt',start],['--receipt',receipt.replace(':stop:',':abort:')]]) {
    await cli(2,'finish',...args);
    assert.deepEqual(await json(journal),s);
    assert.deepEqual((await readdir(dir)).sort(),[s.native_name,'state.json']);
  }
  const m = await cli(0,'finish','--receipt',receipt);
  assert.equal(m.status,'recorded');
  assert.equal(m.id,id);
  assert.deepEqual((await json(m.paths.tf_map)).steps.map(x=>x.tf),['TF_Auth','TF_Auth']);
  assert.deepEqual(await cli(0,'finish'),m);
  assert.deepEqual(await cli(0,'finish','--receipt',receipt),m);
  assert.deepEqual(await cli(0,'finish','--id',id.slice(4,10)),m);
  await cli(2,'finish','--receipt',start);
  assert.deepEqual(await cli(2,'step','Again'),{error:'NO_ACTIVE_RECORDING'});
  const next = await cli(0,'start','--context',`ctx_${'d'.repeat(32)}`,'--output-dir','next','New','--step','Open');
  assert.equal((await cli(0,'status')).id,next.id);
  assert.equal((await cli(0,'status','--id',id.slice(0,12))).id,id);
});

test('ambiguous selection never guesses, and short ids work for all live operations', async t => {
  const {cli,dir} = await recoveryCli(t);
  const start = async c => {
    const {id} = await cli(0,'start','--context',`ctx_${c.repeat(32)}`,'--output-dir',c,'Same','--step','Open');
    const state = () => json(join(dirname(dir),c,'state.json'));
    const {ticket} = await state();
    return {id,state,receipt:`h2l1:${ticket.nonce}:start:${ticket.at}`};
  };
  const a = await start('a'), b = await start('b');
  const short = a.id.slice(4,16);
  const before = [await a.state(),await b.state()];
  for (const args of [['status'],['steps'],['step','Next'],['step','Next','--receipt',a.receipt],
    ['prepare-close'],['abort'],['finish']]) {
    const result = await cli(2,...args);
    assert.equal(result.error,'AMBIGUOUS_RECORDING');
    assert.deepEqual(result.candidates,[a.id,b.id].sort());
    assert.match(result.hint,/--id/);
  }
  for (const id of ['','ab12f','rec_12345','ctx_012345','../bad','a'.repeat(33),'abcdef\n'])
    assert.equal((await cli(2,'status','--id',id)).error,'INVALID_RECORDING_ID');
  assert.deepEqual([await a.state(),await b.state()],before);
  const cmd = (op,...args) => cli(0,op,'--id',short,...args);
  assert.equal((await cmd('step','Second','--receipt',a.receipt)).id,a.id);
  assert.equal((await cli(2,'abort')).error,'AMBIGUOUS_RECORDING');
  assert.equal((await cmd('step','Second')).id,a.id);
  assert.equal((await cmd('steps')).current.number,2);
  assert.equal((await cmd('abort')).status,'awaiting_abort');
  await cmd('abort','--receipt',`h2l1:${(await a.state()).ticket.nonce}:abort`);
  assert.equal((await cli(0,'prepare-close','--receipt',b.receipt)).id,b.id);
  assert.equal((await cli(0,'prepare-close','--id',b.id.slice(0,16))).id,b.id);
  assert.equal((await cli(0,'prepare-close')).id,b.id);
});

test('abandon one session without id and refuse automatic selection on a partial index', async t => {
  const {cli,dir} = await recoveryCli(t);
  const {id} = await cli(0,'start','--context',`ctx_${'a'.repeat(32)}`,'--output-dir',dir,'Test','--step','Open');
  const journal = join(dir,'state.json'), {ticket} = await json(journal);
  assert.equal((await cli(0,'abort','--receipt',`h2l1:${ticket.nonce}:start:${ticket.at}`)).id,id);
  const receipt = `h2l1:${(await json(journal)).ticket.nonce}:abort`;
  assert.equal((await cli(0,'abort')).status,'awaiting_abort');
  assert.equal((await json(journal)).status,'awaiting_abort');
  assert.equal((await cli(0,'abort','--receipt',receipt)).status,'aborted');
  assert.equal((await cli(0,'abort','--id',id,'--receipt',receipt)).status,'aborted');
  const other = await cli(0,'start','--context',`ctx_${'b'.repeat(32)}`,'--output-dir','other','New','--step','One');
  const second = await json(join(dirname(dir),'other','state.json'));
  await writeFile(journal,'{}');
  assert.equal((await cli(2,'status')).error,'INCOMPLETE_RECORDING_INDEX');
  assert.equal((await cli(0,'status','--id',other.id)).id,other.id);
  // An explicit prefix checks index names but need not open old journals.
  assert.equal((await cli(0,'step','Two','--id',other.id.slice(4,16),
    '--receipt',`h2l1:${second.ticket.nonce}:start:${second.ticket.at}`)).id,other.id);
  const root = join(dirname(dir),'.har2load-record-index');
  const collision = other.id.slice(0,-1)+(other.id.endsWith('f')?'0':'f');
  await writeFile(join(root,collision),'{}',{flag:'wx'});
  assert.equal((await cli(2,'status','--id',other.id.slice(4,10))).error,'INCOMPLETE_RECORDING_INDEX');
  await writeFile(join(root,`ctx_${'e'.repeat(32)}`),'invalid');
  assert.equal((await cli(2,'status','--id',other.id.slice(4,10))).error,'AMBIGUOUS_RECORDING');
  assert.equal((await cli(0,'status','--id',other.id.slice(4))).id,other.id);
});

async function lastStage(dir) {
  // Select *after* enumeration, not by the order we created the names. The
  // legitimate name must lie beyond the former cutoff on any filesystem.
  const count = 300;
  for (let i = 0; i < count; i++) await mkdir(join(dir, `.finish-${String(i).padStart(6, '0')}`));
  let last;
  for await (const item of await opendir(dir)) if (item.name.startsWith('.finish-')) last = item.name;
  return join(dir, last, 'manifest.json');
}

async function assertVisible({ cli, args }, expected) {
  assert.equal((await cli(0, 'status', ...args)).status, expected);
  const listed = await cli(0, 'list');
  assert.deepEqual(listed.recordings.map(r => [r.id, r.status]), [[args[1], expected]]);
  assert.equal(listed.partial, undefined);
}

async function assertRefused({ cli, args }) {
  await cli(2, 'status', ...args);
  assert.deepEqual(await cli(0, 'list'), { recordings: [], partial: true, skipped_count: 1 });
  await cli(2, 'finish', ...args);
}

test('discovery tolerates an exclusive writer still filling its manifest', async t => {
  const f = await sealedFixture(t, true);
  const { id, context } = await f.cli(0, 'finish');
  const manifest = join(f.dir, 'manifest.json'), complete = await readFile(manifest);
  await writeFile(manifest, '');
  const status = mcpCommand({ id, context, dir: f.dir }, 'status', {});
  const fill = new Promise(resolve => setImmediate(resolve))
    .then(() => writeFile(manifest, complete, { flag: 'a' }));
  const [result] = await Promise.all([status, fill]);
  assert.equal(result.status, 'recorded');
  assert.deepEqual(await readFile(manifest), complete);
});

test('a truncated manifest is not a completed recording, even if it parses as JSON', async t => {
  const f = await sealedFixture(t, true);
  const manifest = join(f.dir, 'manifest.json');
  await f.cli(0, 'finish');
  const partial = (await readFile(manifest)).subarray(0, -1);
  assert.equal(JSON.parse(partial).status, 'recorded');
  await writeFile(manifest, partial);
  await assertRefused(f);
  assert.deepEqual(await readFile(manifest), partial);
});

test('discovery verifies an interrupted mapless legacy commit beyond unrelated entries without writing', async t => {
  const f = await sealedFixture(t, false), manifest = join(f.dir, 'manifest.json');
  const before = await readdir(f.dir);
  await assertVisible(f, 'closed');
  assert.deepEqual(await readdir(f.dir), before);
  const m = await f.cli(3, 'finish'), pending = await lastStage(f.dir);
  await link(manifest, pending);
  await assertVisible(f, 'review_required');
  assert.deepEqual(await f.cli(3, 'finish', ...f.args), m);
  assert.equal((await stat(pending)).nlink, 2, 'discovery and retry must not clean up evidence');
  await rename(pending, join(f.dir, 'unrelated'));
  await assertRefused(f);
  assert.deepEqual(await json(manifest), m);
});

test('discovery verifies an interrupted mapped commit but refuses a redirected stage', async t => {
  const f = await sealedFixture(t, true);
  const m = await f.cli(0, 'finish', ...f.args), manifest = join(f.dir, 'manifest.json');
  const stage = dirname(m.paths.steps), moved = join(dirname(f.dir), 'moved-stage');
  await link(manifest, join(stage, 'manifest.json'));
  await assertVisible(f, 'recorded');
  assert.deepEqual(await f.cli(0, 'finish', ...f.args), m);
  await rename(stage, moved);
  await symlink(moved, stage, 'junction');
  await assertRefused(f);
  assert.deepEqual(await json(manifest), m);
});

// Model only the browser boundary: native HAR rows open on request, acquire
// their body on completion, and reach disk only when the native exporter stops.
function browser(dir, name, clock) {
  const entries = [];
  let destination, exported;
  const context = new EventEmitter();
  const browser = Object.assign(new EventEmitter(), { isConnected: () => true });
  browser.contexts = () => [context];
  let writers = 0, closed = 0;
  browser.newContext = async ({offline,storageState}) => {
    writers++;
    assert.ok(destination && offline && writers <= 2);
    assert.equal(Boolean(exported),writers===2);
    assert.equal(storageState.cookies.length,1);
    assert.equal(storageState.cookies[0].domain,'receipt.invalid');
    assert.equal(storageState.origins.length,0);
    return {
      pages: () => [],
      async storageState({path}={}) {
        if (path) {
          assert.equal(dirname(path),dir);
          await writeFile(path,JSON.stringify(storageState,null,2),{flag:'wx'});
        }
        return storageState;
      },
      async close() { closed++; },
    };
  };
  const page = Object.assign(new EventEmitter(), {
    context: () => context, url: () => 'about:blank', isClosed: () => false,
    frames: () => [{}], requests: async () => [], workers: () => [], evaluate: async () => true,
  });
  Object.assign(context, { pages: () => [page], browser: () => browser, serviceWorkers: () => [],
    tracing: {
      async startHar(path, options) {
        assert.equal(destination, undefined, 'retry started a second exporter');
        assert.equal(dirname(path), dir);
        assert.deepEqual({ ...options }, { mode: 'full', content: 'embed' });
        destination = path;
      },
      async stopHar() {
        exported = Buffer.from(JSON.stringify({ log: { version: '1.2', entries } }));
        await writeFile(destination, exported, { flag: 'wx', mode: 0o600 });
      },
    } });
  return {
    async invoke(source, sha256) {
      if (sha256 !== undefined) assert.equal(digest(source), sha256);
      const fn = runInNewContext(`(${source})`, { crypto: webcrypto, TextEncoder, Date: { now: clock },
        setTimeout, clearTimeout });
      return fn(page);
    },
    request(key) {
      assert.ok(destination && !exported);
      const entry = { startedDateTime: new Date(clock()).toISOString(),
        request: { method: 'GET', url: `https://${name}.invalid/${key}` }, response: { status: 200 } };
      entries.push(entry);
      context.emit('request', entry);
      return () => {
        const text = `${name}-${key}`;
        entry.response.content = { size: Buffer.byteLength(text), text };
        context.emit('requestfinished', entry);
      };
    },
    bytes: () => exported,
    writerCounts: () => [writers,closed],
  };
}

test('two native MCP sessions publish independently, recover retries and reject a swapped raw capture', async t => {
  const parent = resolve('workspaces');
  await mkdir(parent, { recursive: true, mode: 0o700 });
  const cwd = await realpath(await mkdtemp(join(parent, 'record-mcp-roundtrip-')));
  t.after(() => rm(cwd, { force: true, recursive: true }));
  const env = { ...process.env, TEMP: cwd, TMP: cwd, TMPDIR: cwd };
  let now = Date.UTC(2026, 0, 1);
  // Both CLI and action realms see the same scripted wall clock. No sleeps
  // or assumptions about how long it takes to spawn the next CLI process.
  const cli = (...args) => run(process.execPath, [
    '--import', `data:text/javascript,${encodeURIComponent(`Date.now = () => ${now}`)}`, bin, ...args,
  ], { cwd, env });
  const ok = async (...args) => JSON.parse((await cli(...args)).stdout);
  const refused = async (...args) => assert.rejects(cli(...args), error =>
    error.code === 2 && typeof JSON.parse(error.stdout).error === 'string');
  const bootstrap = (await cli('bootstrap-path')).stdout.trimEnd();
  assert.ok(isAbsolute(bootstrap));

  const sessions = [];
  for (const name of ['east', 'west']) {
    const dir = join(cwd, `${name} recording`);
    const mock = browser(dir, name, () => now);
    const context = await mock.invoke(await readFile(bootstrap));
    const first = await ok('start', '--context', context, '--output-dir', dir, name, '--step', `${name} open`);
    assert.equal(first.mode, 'mcp_native_v2');
    assert.equal(first.status, 'awaiting_start');
    assert.equal(first.context, context);
    const action = ({ mcp_action: a }) => {
      assert.equal(a.tool, 'browser_run_code_unsafe');
      assert.equal(a.filename, undefined);
      assert.equal(typeof a.code,'string');
      return mock.invoke(a.code, a.sha256);
    };
    sessions.push({ name, dir, mock, context, first, action, id: first.id, args: ['--id', first.id] });
  }
  const [a, b] = sessions;
  assert.notEqual(a.id, b.id);
  assert.notEqual(a.context, b.context);
  await assert.rejects(b.mock.invoke(a.first.mcp_action.code), /CAPTURE_UNAVAILABLE/);
  now++;
  const startA = await a.action(a.first);
  await refused('step', ...b.args, 'Wrong', '--receipt', startA.receipt);
  for (const s of sessions) {
    const result = await s.action(s.first);
    if (s === a) assert.deepEqual(result, startA);
    assert.equal(result.status,'recording');
    assert.equal(result.id,s.id);
    assert.equal(result.local_receipt,true);
    s.startReceipt = result.receipt;
    assert.deepEqual(s.mock.writerCounts(),[1,1]);
    const journal = join(s.dir,'state.json'), before = await readFile(journal);
    const status = await ok('status', ...s.args);
    assert.equal(status.status,'recording');
    assert.equal(status.mcp_action,undefined);
    assert.equal((await ok('steps', ...s.args)).current.number,1);
    assert.equal((await ok('list')).recordings.find(r=>r.id===s.id).status,'recording');
    assert.deepEqual(await readFile(journal),before);
    now++;
    s.mock.request('document')();
  }

  for (const s of sessions) {
    now++;
    const completeLate = s.mock.request('late-body');
    now++;
    const step = await ok('step', ...s.args, `${s.name} submit`);
    assert.equal(step.status, 'recording');
    assert.equal(step.step_number, 2);
    assert.equal(step.mcp_action, undefined);
    assert.equal((await json(join(s.dir,'state.json'))).steps[1].at, now);
    assert.equal((await json(join(s.dir,'state.json'))).steps[0].at,Number(s.startReceipt.split(':')[3]));
    await refused('step', ...s.args, 'Wrong', '--receipt', s.startReceipt);
    now++;
    s.mock.request('background')();
    assert.deepEqual(await ok('step', ...s.args, `${s.name} submit`), step);
    now++;
    s.mock.request('result')();
    completeLate(); // Step 1 body delivered after the step 2 UI action.
    s.mock.request('summary')();
  }
  for (const s of [b, a]) {
    now++;
    const stop = await ok('prepare-close', ...s.args);
    assert.equal(stop.status, 'awaiting_stop');
    await refused('finish', ...s.args, '--receipt', s.startReceipt);
    const receipt = await s.action(stop);
    if (s === a) assert.equal(await s.action(stop), receipt);
    assert.deepEqual(s.mock.writerCounts(),[2,2]);
    const files = (await readdir(s.dir)).filter(n=>n.startsWith('.h2l-stop-'));
    assert.equal(files.length,1);
    const path = join(s.dir,files[0]), bytes = s.proof = await readFile(path);
    assert.equal(JSON.parse(bytes).cookies[0].value,receipt);
    if (s === b) {
      // The first stop publishes from its local file with no receipt argument.
      await refused('finish', ...s.args, '--receipt', s.startReceipt);
    } else {
      const journal = await readFile(join(s.dir,'state.json'));
      for (const broken of [b.proof, bytes.subarray(0,40), Buffer.alloc(4097),
        bytes.toString().replace(':5:0:0',':4:0:0')]) {
        await writeFile(path,broken);
        await refused('finish', ...s.args);
        assert.deepEqual(await readFile(join(s.dir,'state.json')),journal);
        assert.ok(!(await readdir(s.dir)).includes('raw.har'));
      }
      await writeFile(path,bytes);
      const extra = join(s.dir,'.h2l-stop-duplicate.json');
      await writeFile(extra,bytes);
      await refused('finish', ...s.args);
      await rm(extra);
      await link(path,join(cwd,'alias'));
      await refused('finish', ...s.args);
    }
    const m = s.manifest = await ok('finish', ...s.args, ...(s===a ? ['--receipt',receipt] : []));
    assert.equal((await ok('status',...s.args)).status,'recorded');
    assert.equal(m.status, 'recorded');
    assert.equal(m.capture_identity_policy, 'project_export_at_stop_ack_v1');
    assert.equal(m.clock_policy, 'mcp_start_stop_cli_steps_v1');
    assert.equal(m.id, s.id);
    assert.equal(m.context, s.context);
    assert.deepEqual([m.request_count, m.assigned_count, m.pending_count, m.body_gap_count], [5, 5, 0, 0]);
    assert.deepEqual(await json(join(s.dir, 'manifest.json')), m);
    assert.equal(m.capture_sha256, digest(s.mock.bytes()));
    assert.deepEqual(await readFile(m.paths.raw), s.mock.bytes());
    const labels = [`${s.name} open`, `${s.name} submit`];
    assert.deepEqual((await json(m.paths.steps)).steps,
      [{ label: labels[0], entries: [0, 1] }, { label: labels[1], entries: [2, 3, 4] }]);
    const expected = JSON.parse(s.mock.bytes());
    expected.log.entries.forEach((entry, i) => { entry.comment = labels[i < 2 ? 0 : 1]; });
    assert.deepEqual(await json(m.paths.annotated), expected);
  }

  assert.deepEqual(await ok('finish', ...a.args), a.manifest);
  assert.equal(a.mock.bytes().length, b.mock.bytes().length);
  assert.notEqual(a.manifest.capture_sha256, b.manifest.capture_sha256);
  await writeFile(a.manifest.paths.raw, b.mock.bytes());
  await refused('finish', ...a.args);
  assert.deepEqual(await readFile(a.manifest.paths.raw), b.mock.bytes(), 'do not repair altered evidence');
  assert.deepEqual(await json(join(a.dir, 'manifest.json')), a.manifest);
  assert.deepEqual(await ok('finish', ...b.args), b.manifest);
});

test('abort needs no follow-up: reads and auto-selection see the durable marker without journal edits', async t => {
  const {dir,cli} = await recoveryCli(t);
  const mock = browser(dir,'abort',Date.now);
  const bootstrap = (await run(process.execPath,[bin,'bootstrap-path'])).stdout.trimEnd();
  const context = await mock.invoke(await readFile(bootstrap));
  const action = ({mcp_action})=>mock.invoke(mcp_action.code,mcp_action.sha256);
  const start = await cli(0,'start','--context',context,'--output-dir',dir,'Cancel','--step','Open');
  const {receipt:startReceipt} = await action(start);
  const startPath = join(dir,(await readdir(dir)).find(n=>n.startsWith('.h2l-start-')));
  const bytes = await readFile(startPath);
  await writeFile(startPath,'{}');
  assert.equal((await cli(2,'abort')).error,'RECEIPT_REQUIRED');
  assert.equal((await cli(0,'status')).status,'awaiting_start');
  await cli(2,'abort','--receipt',startReceipt.replace(':start:',':abort:'));
  await writeFile(startPath,bytes);
  const abort = await cli(0,'abort');
  assert.equal(abort.step_number,1);
  assert.equal((await cli(0,'status')).status,'awaiting_abort');
  const result = await action(abort);
  assert.equal(result.status,'aborted');
  assert.equal(result.local_receipt,true);
  assert.deepEqual(await action(abort),result);
  const abortPath = join(dir,(await readdir(dir)).find(n=>n.startsWith('.h2l-abort-')));
  const genuine = await readFile(abortPath);
  await writeFile(abortPath,bytes);
  assert.equal((await cli(0,'status')).status,'awaiting_abort');
  await cli(2,'abort','--receipt',startReceipt);
  await writeFile(abortPath,genuine);
  const journal = join(dir,'state.json'), prior = await readFile(journal);
  assert.equal((await cli(0,'status')).status,'aborted');
  assert.equal((await cli(0,'steps')).status,'aborted');
  assert.equal((await cli(0,'list')).recordings[0].status,'aborted');
  assert.deepEqual(await readFile(journal),prior);
  assert.deepEqual(mock.writerCounts(),[2,2]);
  assert.equal((await cli(2,'finish')).error,'MCP_STOP_REQUIRED');
  assert.ok(!(await readdir(dir)).some(n=>['raw.har','manifest.json'].includes(n)));
  const next = await cli(0,'start','--context',`ctx_${'c'.repeat(32)}`,'--output-dir','other','New','--step','One');
  assert.equal((await cli(0,'status')).id,next.id);
  assert.equal((await cli(0,'status','--id',start.id)).status,'aborted');
});

test('a single-step recording can go straight from MCP start to prepare-close', async t => {
  const {dir,cli} = await recoveryCli(t);
  const mock = browser(dir,'single',Date.now);
  const bootstrap = (await run(process.execPath,[bin,'bootstrap-path'])).stdout.trimEnd();
  const context = await mock.invoke(await readFile(bootstrap));
  const start = await cli(0,'start','--context',context,'--output-dir',dir,'Single','--step','Login','--tf','TF_Auth');
  await mock.invoke(start.mcp_action.code);
  const stop = await cli(0,'prepare-close');
  assert.equal(stop.step_tf,'TF_Auth');
  assert.equal(stop.step_label,'Login');
  assert.equal(stop.status,'awaiting_stop');
  await mock.invoke(stop.mcp_action.code);
  const manifest = await cli(3,'finish');
  assert.equal(manifest.step_count,1);
  assert.equal(manifest.request_count,0);
});
