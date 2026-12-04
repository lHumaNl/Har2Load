// Opt-in transport/core/annotation contract, NOT native browser evidence.
// HAR2LOAD_INTERACTIVE_CONTRACT=1 plus absolute HAR2LOAD_{SDK_ROOT,MCP_MODULE,CLI}.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { appendFile, lstat, mkdtemp, mkdir, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { CaptureAdapter } from './legacy_adapter/mcp-server.mjs';
import { discover, frontServer } from './legacy_adapter/mcp-protocol.mjs';
import { loadRuntime, loadSdk } from './legacy_adapter/mcp-runtime.mjs';

assert.equal(process.platform, 'darwin');
assert.equal(process.env.HAR2LOAD_INTERACTIVE_CONTRACT,'1','explicit contract opt-in required');
process.umask(0o077);
const self = fileURLToPath(import.meta.url), repo = path.resolve(path.dirname(self),'../..');
const space = path.join(repo,'workspaces');
const labels = ['Open fixture','Submit fixture','Observe fixture'];
const url = 'http://fixture.invalid'; // Identifier only: no HTTP client, listener, or browser.
const image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=';
const digest = data => createHash('sha256').update(data).digest('hex');
const put = (p,v) => writeFile(p,JSON.stringify(v,null,2)+'\n',{mode:0o600,flag:'wx'});
const doc = async p => JSON.parse(await readFile(p,'utf8'));

// Only the two browser-facing interfaces are injected; the real session creates the
// context, subscribes to it, closes it, matches requests, and publishes artifacts.
class FixtureContext extends EventEmitter {
  constructor(options) {
    super();
    assert.equal(options.recordHar.mode,'full'); assert.equal(options.recordHar.content,'embed');
    this.raw = options.recordHar.path; this.rows = []; this.events = [];
  }
  start(method, route, time=Date.now()) {
    const request = {method:()=>method,url:()=>url+route,timing:()=>({startTime:time})};
    this.emit('request', request);
    this.events.push({kind:'request',method,route,time});
    return body => {
      const end = Date.now();
      this.events.push({kind:'response',method,route,time:end});
      this.rows.push({startedDateTime:new Date(time).toISOString(),time:end-time,
        request:{method,url:url+route,headers:[],queryString:[],cookies:[]},
        response:{status:200,content:{mimeType:'text/plain',text:body},headers:[],cookies:[]},
        cache:{},timings:{send:0,wait:end-time,receive:0}});
    };
  }
  async close() {
    assert(!this.closed); this.closed = true;
    await put(this.raw,{log:{version:'1.2',creator:{name:'contract-fixture',version:'1'},entries:this.rows}});
    this.emit('close');
  }
  ui(name,args) {
    assert(!this.closed); this.events.push({kind:'ui',name});
    // The session token belongs to the adapter; it must not be forwarded to the backend.
    assert(!('session' in args));
    if (name==='browser_navigate') {
      assert.deepEqual(args,{url:url+'/baseline'});
      this.start('GET','/baseline')('baseline body');
      this.start('GET','/poll')('autonomous early');
    } else if (name==='browser_take_screenshot') {
      assert.deepEqual(args,{type:'png'});
      return {content:[{type:'image',mimeType:'image/png',data:image}]};
    } else if (name==='browser_mouse_click_xy') {
      assert.deepEqual(args,{x:10,y:15});
      this.delayed=this.start('POST','/submit');
      const time=Date.now(), a=this.start('GET','/poll',time), b=this.start('GET','/poll',time);
      b('indistinguishable B'); a('indistinguishable A'); // deliberately reversed completion
    } else if (name==='browser_snapshot') {
      assert.deepEqual(args,{});
      this.start('GET','/poll')('autonomous late');
      this.delayed('delayed response body');
    } else assert.fail('unexpected mock UI operation');
    return {content:[{type:'text',text:'synthetic UI reply'}]};
  }
}

async function serve() {
  const parent = path.dirname(process.env.HAR2LOAD_CAPTURE_ROOT);
  assert.equal(path.dirname(parent),space); assert(path.basename(parent).startsWith('interactive-pilot-'));
  assert.equal(await realpath(parent),parent);
  const sdk=await loadSdk(), production=await loadRuntime();
  const tools=await discover(sdk,production); // Genuine upstream catalog; no context acquisition.
  let context, binds, browserCalls = 0;
  const runtime={...production, startBrowser:async()=>{
    assert(!context); binds=0; browserCalls++;
    return {
      newContext:async options=>{ assert(!context); return context=new FixtureContext(options); },
      isConnected:()=>true,
      close:async()=>{
        assert(context.closed);
        await appendFile(path.join(parent,'diagnostic.ndjson'),
          JSON.stringify({browserCalls,binds,events:context.events})+'\n',{mode:0o600});
        context=undefined;
      },
    };
  }};
  const connect=async getter=>{
    const bound=await getter(); assert.strictEqual(bound,context); binds++;
    return {callTool:async ({name,arguments:args})=>{
      assert.strictEqual(await getter(),bound);
      return bound.ui(name,args);
    },close:async()=>{}};
  };
  // Discrete clock in this diagnostic child only; no sleeps or wall-clock ties.
  let clock=Date.UTC(2030,0,1);
  Date.now=()=>++clock;
  const adapter=new CaptureAdapter({tools,runtime,connect});
  const server=frontServer(sdk,adapter);
  await server.connect(new sdk.StdioServerTransport());
}

async function attest(dir,finish) {
  assert.equal((await lstat(dir)).mode & 0o777,0o700);
  const hashes={};
  for (const [file,key] of Object.entries({'raw.har':'capture_sha256','annotated.har':'annotated_sha256',
    'steps.json':'steps_sha256','journal.json':'journal_sha256','manifest.json':'manifest_sha256'})) {
    const p=path.join(dir,file), st=await lstat(p); assert(st.isFile()); assert.equal(st.mode & 0o777,0o600);
    hashes[key]=digest(await readFile(p));
  }
  const load=f=>doc(path.join(dir,f)), manifest=await load('manifest.json');
  assert.deepEqual(finish,{status:'review_required',directory:dir,summary:manifest});
  for (const [key,value] of Object.entries(hashes)) if(key!=='manifest_sha256') assert.equal(manifest[key],value);
  assert.equal(manifest.assignment_policy,'request_start_display_v1');
  assert.equal(manifest.entry_count,6); assert.equal(manifest.assigned_count,4);
  assert.equal(manifest.ambiguous_count,2); assert.equal(manifest.unassigned_count,2);
  const sidecar=await load('steps.json'),journal=await load('journal.json');
  assert.equal(sidecar.capture_sha256,hashes.capture_sha256);
  const expectedMap=[[0,1],[5],[4]];
  assert.deepEqual(sidecar.steps,labels.map((label,i)=>({label,entries:expectedMap[i]})));
  assert.equal(journal.assignment_policy,manifest.assignment_policy);
  assert.deepEqual(journal.unassigned_entries.ambiguous,[2,3]);
  const raw=await load('raw.har'),ann=await load('annotated.har');
  const rows=raw.log.entries;
  assert.deepEqual(rows.map(e=>e.response.content.text),['baseline body','autonomous early',
    'indistinguishable B','indistinguishable A','autonomous late','delayed response body']);
  const lag=rows[5],start=Date.parse(lag.startedDateTime);
  assert.equal(lag.request.url,url+'/submit'); assert.equal(lag.request.method,'POST');
  assert(start>Date.parse(journal.steps[1].started_at) && start<Date.parse(journal.steps[1].ended_at));
  assert(start+lag.time>Date.parse(journal.steps[2].started_at));
  for (const row of rows) assert(!Object.hasOwn(row,'comment'));
  for (const [step,indices] of expectedMap.entries()) for(const i of indices) rows[i].comment=labels[step];
  assert.deepEqual(ann,raw);
  return hashes;
}

async function run() {
  assert.equal(await realpath(space),space);
  for(const name of ['HAR2LOAD_SDK_ROOT','HAR2LOAD_MCP_MODULE','HAR2LOAD_CLI']) assert(path.isAbsolute(process.env[name]));
  const dir=await mkdtemp(path.join(space,'interactive-pilot-contract-')),captures=path.join(dir,'captures');
  await mkdir(captures,{mode:0o700});
  const {Client}=await loadSdk();
  const {StdioClientTransport}=await import(pathToFileURL(path.join(process.env.HAR2LOAD_SDK_ROOT,'dist/esm/client/stdio.js')));
  const profile=`(version 1)(allow default)(deny network*)(deny file-write*)
    (allow file-write* (subpath ${JSON.stringify(dir)}) (literal "/dev/null"))`;
  const transport=new StdioClientTransport({command:'/usr/bin/sandbox-exec',args:['-p',profile,process.execPath,self,'--fixture-child'],
    cwd:dir,env:{HAR2LOAD_INTERACTIVE_CONTRACT:'1',HAR2LOAD_CLI:process.env.HAR2LOAD_CLI,
      HAR2LOAD_MCP_MODULE:process.env.HAR2LOAD_MCP_MODULE,HAR2LOAD_SDK_ROOT:process.env.HAR2LOAD_SDK_ROOT,
      HAR2LOAD_CAPTURE_ROOT:captures,HOME:dir,TMPDIR:dir},stderr:'pipe'});
  const stderr=[];transport.stderr.on('data',c=>stderr.push(c));
  const client=new Client({name:'synthetic-transport-contract',version:'1'});
  const tool=(name,args)=>client.callTool({name,arguments:args});
  const ok=async(name,args)=>{const r=await tool(name,args);assert(!r.isError,`${name}: ${JSON.stringify(r.content)}`);return r;};
  const reject=async(name,args,code)=>{const r=await tool(name,args);assert.equal(r.isError,true);assert.equal(r.structuredContent.code,code);};
  try{
    await client.connect(transport);
    const {tools}=await client.listTools(); await put(path.join(dir,'tools.json'),tools);
    assert.equal(tools.length,21);
    for (const name of ['capture_start','capture_step','capture_abort','capture_finish','browser_take_screenshot',
      'browser_mouse_click_xy','browser_navigate','browser_snapshot']) assert(tools.some(t=>t.name===name));
    const start=(await ok('capture_start',{})).structuredContent;
    const {session}=start; assert.equal(path.dirname(start.directory),captures);
    const nav={session,url:url+'/baseline'};
    await reject('browser_navigate',nav,'STEP_REQUIRED');
    const step=label=>ok('capture_step',{session,label});
    await step(labels[0]); await ok('browser_navigate',nav);
    await step(labels[1]);
    assert.deepEqual((await ok('browser_take_screenshot',{session,type:'png'})).content,
      [{type:'image',data:image,mimeType:'image/png'}]);
    await ok('browser_mouse_click_xy',{session,x:10,y:15});
    await step(labels[2]); await ok('browser_snapshot',{session});
    const finish=(await ok('capture_finish',{session})).structuredContent;
    const hashes=await attest(start.directory,finish);
    const second=(await ok('capture_start',{})).structuredContent;
    assert.notEqual(second.session,session); assert.notEqual(second.directory,start.directory);
    assert.equal(path.dirname(second.directory),captures);
    await reject('capture_abort',{session},'INVALID_SESSION'); // cannot abort the newer session
    const abort=(await ok('capture_abort',{session:second.session})).structuredContent;
    assert.deepEqual(abort,{status:'aborted',directory:second.directory});
    await reject('capture_finish',{session:second.session},'INVALID_SESSION');
    assert.deepEqual(await readdir(second.directory),['raw.har']);
    const sessions=(await readFile(path.join(dir,'diagnostic.ndjson'),'utf8')).trim().split('\n').map(s=>JSON.parse(s));
    assert.deepEqual(sessions.map(s=>[s.browserCalls,s.binds]),[[1,1],[2,0]]);
    assert.deepEqual(sessions[0].events.filter(e=>e.kind==='ui').map(e=>e.name),
      ['browser_navigate','browser_take_screenshot','browser_mouse_click_xy','browser_snapshot']);
    assert.deepEqual(sessions[1].events,[]);
    await put(path.join(dir,'proof.json'),{status:'passed',level:'stdio/core/CLI contract; synthetic browser/backend',
      native_browser:false,network:'sandbox-exec deny network*',tools:tools.length,finish,abort,hashes,
      cli:process.env.HAR2LOAD_CLI,sdk:'1.26.0',mcp:'0.0.86',same_context:true,stale_rejected:true});
    console.log(`PASS ${dir}/proof.json`);
  }catch(e){await put(path.join(dir,'failure.json'),{message:e.message,stack:e.stack});console.error(`FAIL ${dir}`);throw e;}
  finally{await client.close();await writeFile(path.join(dir,'stderr.txt'),Buffer.concat(stderr),{flag:'wx',mode:0o600});}
}

if (process.argv.length===3 && process.argv[2]==='--fixture-child') await serve();
else {assert.equal(process.argv.length,2,'no external targets or inputs');await run();}
