// Opt-in macOS acceptance pilot. No target, capture path, or browser script from the caller.
// Set HAR2LOAD_INTERACTIVE_PILOT=1 and absolute HAR2LOAD_{SDK_ROOT,MCP_MODULE,CLI,CHROMIUM}.
import assert from 'node:assert/strict';
import { createHash, randomInt } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { EventEmitter, once } from 'node:events';
import { access, lstat, mkdir, mkdtemp, readdir, readFile, realpath, writeFile } from 'node:fs/promises';
import http from 'node:http';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

assert.equal(process.platform, 'darwin', 'requires macOS sandbox-exec');
assert.equal(process.env.HAR2LOAD_INTERACTIVE_PILOT, '1', 'explicit isolated-fixture opt-in required');
assert.equal(process.argv.length, 2, 'no target or arguments accepted');
process.umask(0o077);
const repo = fileURLToPath(new URL('../../', import.meta.url));
const mcpServer = path.join(repo, 'validation/record_browser/legacy_adapter/mcp-server.mjs');
const env = Object.fromEntries(['SDK_ROOT', 'MCP_MODULE', 'CLI', 'CHROMIUM'].map(key => {
  const name = `HAR2LOAD_${key}`, value = process.env[name];
  assert(value && path.isAbsolute(value), `${name} must be an absolute local path`);
  return [name, value];
}));
await Promise.all([mcpServer, ...Object.values(env), '/usr/bin/sandbox-exec'].map(p => access(p)));
const sdkClient = name => import(pathToFileURL(path.join(env.HAR2LOAD_SDK_ROOT, 'dist/esm/client', name)));
const { Client } = await sdkClient('index.js');
const { StdioClientTransport } = await sdkClient('stdio.js');
// Read the pixels delivered over stdio, not the DOM or the fixture's target coordinates.
const requirePW = createRequire(env.HAR2LOAD_MCP_MODULE);
const core = path.dirname(requirePW.resolve('playwright-core/package.json'));
const { PNG } = requirePW(path.join(core, 'lib/utilsBundle.js'));
const digest = data => createHash('sha256').update(data).digest('hex');
const space = path.join(repo, 'workspaces');
assert.equal(await realpath(space), path.resolve(space));
const run = await mkdtemp(path.join(space, 'interactive-pilot-'));
const captures = path.join(run, 'captures');
const temp = path.join(run, 'tmp');
await Promise.all([captures, temp].map(p => mkdir(p, { mode: 0o700 })));
const save = (name, data) => writeFile(path.join(run, name), data, { mode: 0o600, flag: 'wx' });
const labels = ['Open canvas', 'Submit through canvas', 'Observe completion'];
const baseline = 'baseline ready', delayed = 'accepted after transition';
const x = randomInt(18, 210), y = randomInt(15, 85);
const page = `<!doctype html><meta charset=utf-8><title>Canvas fixture</title><link rel=icon href="data:,">
<style>*{margin:0;padding:0}</style><canvas width=300 height=160></canvas><script>
const canvas=document.querySelector('canvas'), ctx=canvas.getContext('2d');
const paint=color=>{ctx.fillStyle=color;ctx.fillRect(${x},${y},44,30)};
const get=async p=>(await fetch(p,{cache:'no-store'})).text();
const poll=()=>Promise.all([get('/poll'),get('/poll')]);
const background=(async()=>{await poll();await get('/clock');await poll()})();
(async()=>{if(await get('/baseline')===${JSON.stringify(baseline)})paint('#d32a9a')})();
canvas.onclick=async e=>{
 if(!e.isTrusted||e.offsetX<${x}||e.offsetX>=${x+44}||e.offsetY<${y}||e.offsetY>=${y+30})return;
 const body=await(await fetch('/submit',{method:'POST',body:'canvas submission'})).text();
 if(body!==${JSON.stringify(delayed)})return;
 await background;paint('#1cb273');await get('/done');
};
</script>`;

let phase = 0, clock, submit;
const trace = [], received = new EventEmitter();
function record(event) { trace.push(event); received.emit('change'); }
async function until(event) {
  const signal = AbortSignal.timeout(12_000);
  while (!trace.includes(event)) await once(received, 'change', { signal });
}
const site = http.createServer(async (req, res) => {
  const url = req.url;
  const respond = (body, type = 'text/plain') => {
    res.writeHead(200, { 'content-type': type, 'cache-control': 'no-store' }); res.end(body);
  };
  record(`${req.method} ${url} @${phase}`);
  if (url === '/') respond(page, 'text/html;charset=utf-8');
  else if (url === '/baseline') respond(baseline);
  else if (url === '/poll') respond(`background @${phase}`);
  else if (url === '/clock') clock = () => respond('tick');
  else if (url === '/submit' && req.method === 'POST') {
    let body = ''; for await (const chunk of req) body += chunk;
    if (body === 'canvas submission') { submit = () => respond(delayed); record('submit held'); }
    else { res.writeHead(400); res.end(); }
  } else if (url === '/done') respond('done');
  else { res.writeHead(404); res.end(); }
});

function image(result, rgb) {
  const images = result.content.filter(c => c.type === 'image');
  assert.equal(images.length, 1, 'one genuine screenshot expected');
  assert.equal(images[0].mimeType, 'image/png');
  const bytes = Buffer.from(images[0].data, 'base64');
  const { width, data } = PNG.sync.read(bytes);
  let n = 0, sx = 0, sy = 0;
  for (let i = 0; i < data.length; i += 4) {
    if (data[i] !== rgb[0] || data[i+1] !== rgb[1] || data[i+2] !== rgb[2]) continue;
    n++; sx += (i/4) % width; sy += Math.floor(i/4/width);
  }
  assert(n > 300, 'missing painted canvas control in screenshot');
  return { bytes, point: { x: Math.round(sx/n), y: Math.round(sy/n) } };
}
function payload(reply) {
  if (reply.structuredContent) return reply.structuredContent;
  return JSON.parse(reply.content.find(c => c.type === 'text').text);
}
async function captureFiles() {
  const children = await readdir(captures, { withFileTypes: true });
  assert.equal(children.length, 1, 'one new capture only');
  assert(children[0].isDirectory());
  const dir = path.join(captures, children[0].name);
  assert.equal((await lstat(dir)).mode & 0o777, 0o700);
  const read = async name => {
    const p = path.join(dir,name), st = await lstat(p);
    assert(st.isFile()); assert.equal(st.mode & 0o077, 0, `${name}: non-private mode`);
    const bytes = await readFile(p);
    return { data: JSON.parse(bytes), sha256: digest(bytes) };
  };
  const [raw, ann, map, manifest, journal] = await Promise.all(
    ['raw.har','annotated.har','steps.json','manifest.json','journal.json'].map(read));
  return { dir, raw, ann, map, manifest, journal };
}
async function verify(origin, finish) {
  const { dir, raw, ann, map, manifest, journal } = await captureFiles();
  assert.equal(finish.directory,dir);
  assert.equal(finish.status,manifest.data.status);
  assert.deepEqual(finish.summary,manifest.data);
  assert.equal(map.data.capture_sha256, raw.sha256);
  assert.equal(manifest.data.capture_sha256, raw.sha256);
  assert.equal(manifest.data.steps_sha256, map.sha256);
  assert.equal(manifest.data.annotated_sha256, ann.sha256);
  assert.equal(manifest.data.journal_sha256, journal.sha256);
  assert.equal(manifest.data.assignment_policy,'request_start_display_v1');
  assert.equal(journal.data.assignment_policy,manifest.data.assignment_policy);
  assert.deepEqual(journal.data.steps.map(s=>s.label),labels);
  const rows = raw.data.log.entries;
  const indexes = new Map();
  for (const step of map.data.steps) {
    assert(labels.includes(step.label));
    for (const i of step.entries) {
      assert(Number.isInteger(i) && i >= 0 && i < rows.length && !indexes.has(i));
      indexes.set(i, step.label);
    }
  }
  // Compare every field, including unassigned rows and bodies, with the original capture.
  const predicted = structuredClone(raw.data);
  for (const [i, label] of indexes) predicted.log.entries[i].comment = label;
  assert.deepEqual(ann.data, predicted);
  const decoded = row => row.response.content.encoding === 'base64'
    ? Buffer.from(row.response.content.text,'base64').toString() : row.response.content.text;
  const expected = new Map([['/', labels[0]], ['/baseline', labels[0]], ['/clock',labels[0]],
    ['/submit',labels[1]], ['/done',labels[2]]]);
  const found = [], polls = [], ambiguous = [];
  rows.forEach((row,i) => {
    const u = new URL(row.request.url);
    assert.equal(u.origin, origin); assert.equal(row.response.status, 200);
    if (u.pathname === '/poll') {
      const body = decoded(row);
      assert(['background @1','background @3'].includes(body));
      if (indexes.has(i)) assert.equal(indexes.get(i), labels[Number(body.at(-1))-1]);
      else ambiguous.push(i);
      polls.push(body);
    } else {
      assert(expected.has(u.pathname)); found.push(u.pathname);
      assert.equal(indexes.get(i), expected.get(u.pathname), u.pathname);
      if (u.pathname === '/baseline') assert.equal(decoded(row), baseline);
      if (u.pathname === '/submit') {
        assert.equal(decoded(row), delayed);
        assert.equal(row.request.method,'POST');
        assert.equal(row.request.postData.text,'canvas submission');
      }
    }
  });
  assert.deepEqual(found.sort(), [...expected.keys()].sort());
  assert.deepEqual(polls.sort(), ['background @1','background @1','background @3','background @3']);
  const unassigned = journal.data.unassigned_entries;
  assert.deepEqual(unassigned.ambiguous.toSorted((a,b)=>a-b), ambiguous);
  for (const reason of ['no_step','comment_conflict','unobserved']) assert.deepEqual(unassigned[reason],[]);
  assert.equal(manifest.data.entry_count,rows.length);
  assert.equal(manifest.data.assigned_count,indexes.size);
  assert.equal(manifest.data.unassigned_count,ambiguous.length);
  assert.equal(manifest.data.ambiguous_count,ambiguous.length);
  assert.equal(manifest.data.status, ambiguous.length ? 'review_required' : 'recorded');
  // Independent installed CLI check, read-only on the exact bytes that were published.
  const checked = JSON.parse(execFileSync(env.HAR2LOAD_CLI, ['annotate',path.join(dir,'raw.har'),
    '--steps',path.join(dir,'steps.json'),'--check'], {encoding:'utf8',
    env:{ ...process.env, PYTHONDONTWRITEBYTECODE:'1' }}));
  assert.equal(checked.data.output_sha256, ann.sha256);
  return { status:'passed', entries:rows.length, assigned:indexes.size, assigned_polls:indexes.size-found.length,
    raw_sha256:raw.sha256, annotated_sha256:ann.sha256, steps_sha256:map.sha256,
    manifest_sha256:manifest.sha256, finish, trace };
}

await new Promise((ok,fail) => {site.once('error',fail);site.listen(0,'127.0.0.1',ok)});
const port = site.address().port, origin = `http://127.0.0.1:${port}`;
const profile = `(version 1)(allow default)(deny network*)
 (allow network-outbound (remote ip "localhost:${port}"))
 (allow network* (local unix-socket) (remote unix-socket))
 (deny file-write*)(allow file-write* (subpath ${JSON.stringify(run)}) (literal "/dev/null"))`;
const transport = new StdioClientTransport({command:'/usr/bin/sandbox-exec',args:['-p',profile,process.execPath,mcpServer],
  cwd:run, stderr:'pipe', env:{...env, HAR2LOAD_CAPTURE_ROOT:captures, HAR2LOAD_HEADLESS:'1',
    HOME:run, TMPDIR:temp, XDG_CACHE_HOME:temp, PYTHONDONTWRITEBYTECODE:'1'}});
const stderr = [];
transport.stderr.on('data', chunk => stderr.push(chunk));
const client = new Client({name:'isolated-canvas-pilot',version:'1'});
const tool = (name,args) => client.callTool({name,arguments:args});
async function ok(name,args) {
  const reply = await tool(name,args);
  assert(!reply.isError, `${name} returned tool error: ${JSON.stringify(reply.content).slice(0,400)}`);
  return reply;
}
let session;
try {
  await client.connect(transport);
  const list = (await client.listTools()).tools;
  await save('tools.json', JSON.stringify(list));
  for (const [name, fields] of Object.entries({
    capture_start:[], capture_step:['session','label'], capture_finish:['session'], capture_abort:['session'],
    browser_navigate:['session','url'], browser_mouse_click_xy:['session','x','y'], browser_take_screenshot:['session'],
  })) {
    const spec = list.find(t=>t.name===name);
    assert(spec, `missing ${name}`);
    for (const field of fields) assert(spec.inputSchema.required.includes(field), `${name}.${field}`);
  }
  const started = payload(await ok('capture_start',{}));
  assert.equal(started.status,'started'); assert.equal(path.dirname(started.directory),captures);
  session = started.session;
  assert.equal(typeof session,'string'); assert(session.length);
  const rejected = await tool('browser_navigate',{session,url:origin});
  assert.equal(rejected.isError,true,'pre-step navigation must be rejected');
  assert.equal(payload(rejected).code,'STEP_REQUIRED');
  assert.deepEqual(trace, [], 'no pre-step HTTP traffic');
  const step = async n => { await ok('capture_step',{session,label:labels[n-1]}); phase = n; };
  const screenshot = () => ok('browser_take_screenshot',{session,type:'png'});
  await step(1);
  await ok('browser_navigate',{session,url:origin});
  await until('GET /clock @1'); await until('GET /baseline @1');
  const before = image(await screenshot(),[0xd3,0x2a,0x9a]);
  await save('before.png',before.bytes);
  await step(2);
  await ok('browser_mouse_click_xy',{session,...before.point});
  await until('submit held');
  await step(3);
  record('release after step 3'); submit(); clock();
  await until('GET /done @3');
  const after = image(await screenshot(),[0x1c,0xb2,0x73]);
  await save('after.png',after.bytes); assert.deepEqual(after.point,before.point);
  const finish = payload(await ok('capture_finish',{session})); session = undefined;
  await save('finish.json', JSON.stringify(finish));
  const proof = await verify(origin,finish);
  await save('proof.json',JSON.stringify({...proof,point:before.point,tools:list.map(t=>t.name),
    image_sha256:[before,after].map(s=>digest(s.bytes))},null,2));
  console.log(`PASS ${run}/proof.json`);
} catch (e) {
  await save('failure.txt', `${e.stack}\n${JSON.stringify(trace)}\n`);
  console.error(`FAIL ${run}/failure.txt`); throw e;
} finally {
  try { if (session) await tool('capture_abort',{session}).catch(()=>{}); }
  finally {
    try { await client.close(); }
    finally {
      site.closeAllConnections(); await new Promise(resolve=>site.close(resolve));
      await save('server-stderr.txt',Buffer.concat(stderr));
    }
  }
}
