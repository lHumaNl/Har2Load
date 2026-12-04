// Native opt-in: HAR2LOAD_CLI_CONTEXTS_PILOT=1 node validation/record_browser/cli_contexts_pilot.mjs \
//   /absolute/path/to/@playwright/mcp/cli.js /absolute/path/to/@modelcontextprotocol/sdk /absolute/path/to/chromium
// Two stock stdio clients; only ephemeral loopback origins, no installs or shared browser profiles.
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { access, lstat, mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';

assert(process.platform === 'darwin' && process.env.HAR2LOAD_CLI_CONTEXTS_PILOT === '1', 'explicit macOS pilot opt-in required');
const args = process.argv.slice(2);
assert(args.length === 3 && args.every(x => path.isAbsolute(x)), 'supply absolute MCP cli.js, SDK root, and Chromium executable');
const [mcp, sdk, chromium] = args;
const { join } = path;
const root = fileURLToPath(new URL('../../', import.meta.url));
const hook = join(root, 'skills/har2load-record/scripts/context-hook.cjs');
const recorder = join(root, 'skills/har2load-record/bin/har2load-record');
await access(hook, constants.R_OK);
await access(recorder, constants.X_OK);
const pkg = JSON.parse(await readFile(join(path.dirname(mcp), 'package.json')));
assert(pkg.name === '@playwright/mcp' && pkg.version === '0.0.86' && path.basename(mcp) === 'cli.js');
const { Client } = await import(pathToFileURL(join(sdk, 'dist/esm/client/index.js')));
const { StdioClientTransport } = await import(pathToFileURL(join(sdk, 'dist/esm/client/stdio.js')));
process.umask(0o077);
await mkdir(join(root, 'workspaces'), { recursive: true, mode: 0o700 });
const dir = await mkdtemp(join(root, 'workspaces/cli-contexts-'));
const home = join(dir, 'registry');
await mkdir(home);
const tmp = await realpath(await mkdtemp('/tmp/h2lp-')); // short Unix socket and Chromium temp paths on Darwin
const env = { PATH: process.env.PATH, HOME: dir, TMPDIR: tmp, XDG_CACHE_HOME: tmp,
  PWTEST_SOCKETS_DIR: tmp, HAR2LOAD_RECORD_HOME: home };
// Exercise the real shebang with only Node discoverable by the recorder.
const nodeOnly = join(dir, 'bin');
await mkdir(nodeOnly); await symlink(process.execPath, join(nodeOnly, 'node'));
const cliEnv = { ...env, PATH: nodeOnly };
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const save = (file, obj) => writeFile(file, JSON.stringify(obj, null, 2), { flag: 'wx' });
const evidence = { inputs: { mcp, version: pkg.version, sdk, chromium, node: process.version },
  cmds: [], events: [], results: {} };
let stage = 'initialization';
function event(s) { evidence.events.push(s); stage = s; }
const check = (v, msg) => { if (!v) throw Error(msg); };
const limited = (p, ms) => Promise.race([p, delay(ms, null, { ref: false }).then(() => { throw Error('deadline'); })]);
const scenario = 'Parallel checkout';
function cli(args, denial = null) {
  const began = performance.now();
  return new Promise((resolve, reject) => {
    execFile(recorder, args, { env: cliEnv, cwd: dir, encoding: 'utf8', timeout: 8000, killSignal: 'SIGKILL', maxBuffer: 128 * 1024 },
      (error, stdout, stderr) => {
        try {
          const exit = error ? error.code : 0;
          check(Number.isInteger(exit) && !error?.signal, 'CLI did not exit normally');
          const reply = JSON.parse(stdout);
          evidence.cmds.push({ args, began, ended: performance.now(), exit, reply });
          check(!stderr && exit === (denial ? 2 : 0), 'unexpected CLI exit/stderr');
          if (denial) check([denial].flat().includes(reply.error), 'unexpected refusal reason');
          resolve(reply);
        } catch (e) { reject(e); }
      });
  });
}

function fixture(name) {
  const prefix = 'result:', body = prefix + randomUUID();
  const html = `<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,"><title>Checkout ${name}</title>
<button id="submit">Submit</button><p id="state">Ready</p><script>
document.querySelector('#submit').onclick = async function () {
  this.disabled = true;
  const response = await fetch('/submit', { method:'POST', body:'${name}' });
  if (!response.ok) return;
  document.querySelector('#state').textContent = 'Confirmed';
  await response.text();
};</script>`;
  const f = { name, html, body, labels: [`Open ${name}`, `Confirm ${name}`], hits: [] };
  f.site = http.createServer(async (req, res) => {
    try {
      let payload = '';
      for await (const chunk of req) payload += chunk;
      f.hits.push([req.method, req.url, payload]);
      const initial = req.method === 'GET' && req.url === '/' && !payload;
      check(initial || (req.method === 'POST' && req.url === '/submit' && payload === name && !f.release), 'unexpected fixture request');
      res.writeHead(200, { 'Content-Type': initial ? 'text/html; charset=utf-8' : 'text/plain; charset=utf-8',
        'X-Content-Type-Options': 'nosniff', 'Content-Length': Buffer.byteLength(initial ? html : body), 'Cache-Control': 'no-store' });
      if (initial) return res.end(html);
      res.write(prefix);
      f.release = () => res.end(body.slice(prefix.length));
    } catch (e) { f.fault = e; res.destroy(); }
  });
  return f;
}
async function setup(f) {
  f.dir = join(dir, f.name); await mkdir(f.dir);
  await new Promise((ok, fail) => f.site.once('error', fail).listen(0, '127.0.0.1', ok));
  f.origin = `http://127.0.0.1:${f.site.address().port}`;
  const cfg = join(f.dir, 'config.json');
  await save(cfg, { browser: { browserName: 'chromium', isolated: true, initPage: [hook],
    launchOptions: { executablePath: chromium, chromiumSandbox: true, headless: true } },
    network: { allowedOrigins: [f.origin] }, outputDir: f.dir });
  f.transport = new StdioClientTransport({ command: process.execPath, args: [mcp, '--config', cfg, '--caps=vision'],
    cwd: f.dir, env, stderr: 'pipe' });
  f.transport.stderr.resume();
  f.client = new Client({ name: `context-pilot-${f.name}`, version: '1' });
  await limited(f.client.connect(f.transport), 10000);
}
async function tool(f, name, args) {
  event(`${f.name}:${name}`);
  const r = await f.client.callTool({ name, arguments: args }, undefined, { timeout: 10000 });
  if (r.isError) { await save(join(f.dir, 'tool-error.json'), r); throw Error(`${name} returned error`); }
  return r.content.filter(x => x.type === 'text').map(x => x.text).join('\n');
}
async function blank(f) {
  const snapshot = await tool(f, 'browser_snapshot', {});
  const contexts = [...new Set(snapshot.match(/\bctx_[a-f0-9]{32}\b/g) || [])];
  if (!snapshot.includes('about:blank') || contexts.length !== 1) {
    await save(join(f.dir, 'unexpected-blank.json'), { snapshot });
    throw Error('blank snapshot did not identify one context');
  }
  return contexts[0];
}
async function navigate(f) {
  await tool(f, 'browser_navigate', { url: `${f.origin}/` });
  const snapshot = await tool(f, 'browser_snapshot', {});
  f.ref = /button "Submit" \[ref=(\w+)\]/.exec(snapshot)?.[1];
  check(f.ref, 'missing Submit ref');
}
async function privateTool(f, name, args) {
  const result = await tool(f, name, args);
  check(result.includes(`(./${args.filename})`) && !result.includes(f.origin) && !result.includes(f.body), 'expected private file reference');
  return privateBytes(join(f.dir, args.filename), f.dir);
}
async function privateBytes(file, parent) {
  const st = await lstat(file);
  check((await realpath(file)).startsWith(parent + path.sep) && st.isFile() && st.uid === process.getuid() &&
    !(st.mode & 0o077) && st.size > 0 && st.size < 512 * 1024, 'expected bounded private regular file inside attempt');
  return readFile(file);
}
async function gate(f) {
  await tool(f, 'browser_wait_for', { text: 'Confirmed' });
  check((await tool(f, 'browser_snapshot', {})).includes(': Confirmed'), 'missing visible confirmation');
  const inventory = filename => privateTool(f, 'browser_network_requests', { all: true, static: true, filename });
  const first = await inventory(f.name + '-before.txt');
  const rows = first.toString().trimEnd().split('\n').map(line => /^(\d+)\. \[(\w+)\] (\S+) => \[(\d+)\]/.exec(line)?.slice(1));
  assert.deepEqual(rows, [['1', 'GET', `${f.origin}/`, '200'], ['2', 'POST', `${f.origin}/submit`, '200']]);
  check(!f.fault && f.release, 'terminal row missing');
  // The timer only releases fixture bytes. Success requires exact bytes from the stock response-body tool.
  const pending = privateTool(f, 'browser_network_request', { index: Number(rows[1][0]), part: 'response-body', filename: `${f.name}-body.txt` });
  const timer = setTimeout(f.release, 250);
  try { check((await pending).equals(Buffer.from(f.body)), 'terminal body differs'); }
  finally { clearTimeout(timer); }
  check(first.equals(await inventory(f.name + '-after.txt')), 'finite inventory changed');
  assert.deepEqual(f.hits, [['GET', '/', ''], ['POST', '/submit', f.name]]);
}
async function closeSeal(f) {
  const parent = join(home, f.context);
  const sealed = JSON.parse(await privateBytes(join(parent, 'state.json'), parent));
  const raw = await privateBytes(join(parent, 'raw.har'), parent);
  assert.deepEqual([sealed.id, sealed.context, sealed.status, sealed.close_prepared, sealed.capture_sha256, sealed.capture_bytes],
    [f.id, f.context, 'closed', true, sha(raw), raw.length]);
  return { sha256: sealed.capture_sha256, bytes: sealed.capture_bytes };
}
async function verify(f, finish) {
  const { paths, status } = finish;
  check(status === 'recorded', `clean fixture did not record: ${status}`);
  const readArtifact = key => privateBytes(paths[key], home);
  const [raw, ann, side] = await Promise.all(['raw', 'annotated', 'steps'].map(readArtifact));
  assert.deepEqual([finish.id, finish.context, finish.capture_sha256, finish.capture_bytes, finish.annotated_sha256, finish.steps_sha256],
    [f.id, f.context, sha(raw), raw.length, sha(ann), sha(side)]);
  const rawHar = JSON.parse(raw), annotated = JSON.parse(ann), sidecar = JSON.parse(side);
  assert.equal(sidecar.capture_sha256, sha(raw));
  assert.deepEqual(sidecar.steps, f.labels.map((label, i) => ({ label, entries: [i] })));
  const rows = rawHar.log.entries;
  assert.equal(rows.length, 2);
  for (const [i, row] of rows.entries()) {
    assert.equal(row.request.url, f.origin + (i ? '/submit' : '/'));
    assert.equal(row.request.method, i ? 'POST' : 'GET');
    assert.equal(row.request.postData?.text, i ? f.name : undefined);
    assert.equal(row.response.status, 200);
    const { text, size, encoding } = row.response.content;
    check(typeof text === 'string' && (!encoding || encoding === 'base64'), 'missing or unknown body encoding');
    const bytes = Buffer.from(text, encoding || 'utf8');
    check(bytes.length === size && bytes.equals(Buffer.from(i ? f.body : f.html)), 'HAR body bytes differ');
    check(!row.comment, 'raw unexpectedly annotated');
    row.comment = f.labels[i];
  }
  assert.deepEqual(rawHar, annotated);
  return { context: f.context, id: f.id, origin: f.origin, paths, status, labels: f.labels, hits: f.hits.length,
    browser: rawHar.log.browser, raw_sha256: sha(raw), annotated_sha256: sha(ann), steps_sha256: sha(side), terminal_sha256: sha(f.body) };
}
async function interrupt(f, withGet) {
  const context = await blank(f);
  check(pair.every(x => x.context !== context), 'unexpected reused context');
  const started = await cli(['start', '--context', context, 'Disconnect control', '--step', 'Open control']);
  const id = started.id;
  assert.equal(started.context, context);
  const priorHits = f.hits.length;
  if (withGet) {
    await navigate(f);
    const body = await privateTool(f, 'browser_network_request', { index: 1, part: 'response-body', filename: 'interrupted-get.html' });
    check(body.equals(Buffer.from(f.html)), 'incomplete interrupted fixture GET');
  }
  assert.deepEqual(f.hits.slice(priorHits), withGet ? [['GET', '/', '']] : []);
  event(`${f.name}:SDK close without prepare-close or browser_close`);
  await limited(f.client.close(), 10000);
  f.client = null;
  const reply = await cli(['finish', '--id', id], ['NOT_FINALIZABLE', 'CLOSE_REQUIRED']);
  const observed = await cli(['status', '--id', id]);
  check(observed.id === id && observed.context === context && ['unavailable', 'unreachable', 'aborted'].includes(observed.status),
    'interrupted context must not be finalizable');
  await assert.rejects(lstat(join(home, context, 'manifest.json')), { code: 'ENOENT' });
  return { context, id, finish_error: reply.error, status: observed.status, manifest_absent: true, requests: f.hits.length - priorHits,
    ...(withGet ? { complete_GET_sha256: sha(f.html) } : {}) };
}
const pair = [fixture('alpha'), fixture('bravo')], [a, b] = pair;
async function listing(expected) {
  const rows = (await cli(['list'])).recordings;
  assert.deepEqual(rows.map(x => x.id).sort(), pair.map(f => f.id).sort());
  for (const [f, n, status] of expected) {
    const r = rows.find(x => x.id === f.id);
    assert.deepEqual([r.context, r.scenario, r.step_number, r.step_label, r.status], [f.context, scenario, n, f.labels[n - 1], status]);
  }
}
try {
  evidence.inputs.harness_sha256 = sha(await readFile(fileURLToPath(import.meta.url)));
  evidence.inputs.hook_sha256 = sha(await readFile(hook));
  evidence.inputs.recorder_sha256 = sha(await readFile(recorder));
  for (const f of pair) { await setup(f); f.context = await blank(f); }
  assert.notEqual(a.context, b.context);
  const free = async () => (await cli(['contexts'])).contexts.map(row => row.context).sort();
  assert.deepEqual(await free(), pair.map(f => f.context).sort());
  assert.deepEqual((await cli(['list'])).recordings, []);
  await cli(['start', '--context', `ctx_${'0'.repeat(32)}`, scenario, '--step', a.labels[0]], 'UNKNOWN_CONTEXT');
  await Promise.all(pair.map(async f => {
    event(`${f.name}:start`);
    const result = await cli(['start', '--context', f.context, scenario, '--step', f.labels[0]]);
    check(result.id && result.context === f.context, 'start identity mismatch');
    f.id = result.id;
  }));
  const starts = evidence.cmds.filter(c => c.args[0] === 'start' && c.exit === 0);
  check(starts.length === 2 && Math.max(...starts.map(c => c.began)) < Math.min(...starts.map(c => c.ended)),
    'distinct-context CLI processes must overlap');
  assert.notEqual(a.id, b.id);
  assert.deepEqual(await free(), []);
  await cli(['start', '--context', a.context, scenario, '--step', 'Duplicate'], 'ALREADY_CLAIMED');
  await cli(['finish', '--id', b.id], 'CLOSE_REQUIRED');
  await listing([[a, 1, 'recording'], [b, 1, 'recording']]);
  await navigate(a);
  await cli(['step', '--id', a.id, a.labels[1]]);
  await navigate(b);
  await listing([[a, 2, 'recording'], [b, 1, 'recording']]);
  await tool(a, 'browser_click', { element: 'Submit', target: a.ref });
  await cli(['step', '--id', b.id, b.labels[1]]);
  await tool(b, 'browser_click', { element: 'Submit', target: b.ref });
  for (const f of pair) {
    await gate(f);
    event(`${f.name}:prepare-close`);
    const armed = await cli(['prepare-close', '--id', f.id]);
    assert.deepEqual([armed.id, armed.context, armed.close_prepared], [f.id, f.context, true]);
    await tool(f, 'browser_close', {});
    const seal = await closeSeal(f);
    event(`${f.name}:finish-and-verify`);
    const finish = await cli(['finish', '--id', f.id]);
    const checked = await verify(f, finish);
    const repeat = await cli(['finish', '--id', f.id]);
    assert.deepEqual(await verify(f, repeat), checked);
    assert.deepEqual(await closeSeal(f), seal);
    evidence.results[f.name] = { ...checked, seal };
    if (f === a) await listing([[a, 2, 'recorded'], [b, 2, 'recording']]);
  }
  const proofs = Object.values(evidence.results);
  for (const key of ['raw_sha256', 'annotated_sha256', 'steps_sha256', 'terminal_sha256'])
    assert.notEqual(proofs[0][key], proofs[1][key]);
  for (const k of ['raw','annotated','steps']) assert.notEqual(proofs[0].paths[k], proofs[1].paths[k]);
  event('late-start negative control');
  const late = await blank(a);
  check(pair.every(f => f.context !== late), 'expected fresh context after browser_close');
  assert.deepEqual(await free(), [late]);
  await navigate(a);
  assert.deepEqual(await free(), []);
  await cli(['start', '--context', late, scenario, '--step', 'Late'], 'CONTEXT_NOT_FRESH');
  await listing([[a, 2, 'recorded'], [b, 2, 'recorded']]);
  await tool(a, 'browser_close', {});
  evidence.interruptions = { after_GET: await interrupt(b, true), idle: await interrupt(a, false) };
  await save(join(dir, 'proof.json'), { result: 'PASS', ...evidence });
  console.log('PASS', dir);
} catch (e) {
  await save(join(dir, 'failure.json'), { result: 'NOT VERIFIED', stage, reason: String(e.message).slice(0, 2048), ...evidence });
  console.error('NOT VERIFIED', dir, stage); process.exitCode = 1;
} finally {
  for (const f of pair) { f.site.closeAllConnections(); f.site.close(); }
  await Promise.allSettled(pair.filter(f => f.client).map(f => limited(f.client.close(), 5000)));
  await rm(tmp, { recursive: true, force: true });
}
