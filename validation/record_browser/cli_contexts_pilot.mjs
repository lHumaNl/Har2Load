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
const recorder = join(root, 'skills/har2load-record/bin/har2load-record');
await access(recorder, constants.X_OK);
const pkg = JSON.parse(await readFile(join(path.dirname(mcp), 'package.json')));
assert(pkg.name === '@playwright/mcp' && pkg.version === '0.0.86' && path.basename(mcp) === 'cli.js');
const { Client } = await import(pathToFileURL(join(sdk, 'dist/esm/client/index.js')));
const { StdioClientTransport } = await import(pathToFileURL(join(sdk, 'dist/esm/client/stdio.js')));
process.umask(0o077);
await mkdir(join(root, 'workspaces'), { recursive: true, mode: 0o700 });
const dir = await mkdtemp(join(root, 'workspaces/cli-contexts-'));
const tmp = await realpath(await mkdtemp('/tmp/h2lp-')); // short Unix socket and Chromium temp paths on Darwin
const env = { PATH: process.env.PATH, HOME: dir, TMPDIR: tmp, XDG_CACHE_HOME: tmp,
  PWTEST_SOCKETS_DIR: tmp };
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
const unsafeTool = 'browser_run_code_unsafe';
const receipts = {
  start: /^h2l1:[a-f0-9]{32}:start:[1-9]\d*$/,
  stop: /^h2l1:[a-f0-9]{32}:stop:[1-9]\d*:2:0:0$/, // Two completed requests per clean fixture.
  abort: /^h2l1:[a-f0-9]{32}:abort$/,
};
function cli(args, denial = null) {
  const began = performance.now();
  return new Promise((resolve, reject) => {
    execFile(recorder, args, { env: cliEnv, cwd: dir, encoding: 'utf8', timeout: 8000, killSignal: 'SIGKILL', maxBuffer: 128 * 1024 },
      (error, stdout, stderr) => {
        try {
          const exit = error ? error.code : 0;
          check(Number.isInteger(exit) && !error?.signal, 'CLI did not exit normally');
          const reply = args[0] === 'bootstrap-path' && !exit ? stdout.replace(/\n$/, '') : JSON.parse(stdout);
          evidence.cmds.push({ args, began, ended: performance.now(), exit, reply });
          check(!stderr && exit === (denial ? 2 : 0), 'unexpected CLI exit/stderr');
          if (denial) assert.equal(reply.error, denial);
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
  f.output = join(f.dir, 'recording');
  // Both the installed bootstrap and the private output are inside this workspace root.
  f.transport = new StdioClientTransport({ command: process.execPath, args: [mcp, '--isolated', '--headless',
    '--executable-path', chromium, '--allowed-origins', f.origin, '--output-dir', f.dir, '--caps=vision',
    '--codegen', 'none'], cwd: root, env, stderr: 'pipe' });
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
async function hostResult(f, args) {
  const text = await tool(f, unsafeTool, args);
  // Only the leading host Result is authoritative; never mine page text or echoed source.
  const match = /^### Result\n([^\r\n]+)(?=\n### |$)/.exec(text);
  check(match, 'missing host result');
  return JSON.parse(match[1]);
}
async function blank(f, filename) {
  const context = await hostResult(f, { filename });
  assert.match(context, /^ctx_[a-f0-9]{32}$/);
  return context;
}
async function perform(f, pending, op) {
  assert.deepEqual([pending.context, pending.id, pending.scenario, pending.status],
    [f.context, f.id, scenario, `awaiting_${op}`]);
  const action = pending.mcp_action;
  assert.deepEqual(Object.keys(action).sort(), ['code', 'sha256', 'tool']);
  assert.equal(action.tool, unsafeTool);
  assert.equal(sha(action.code), action.sha256);
  const result = await hostResult(f, { code: action.code });
  if (op !== 'stop') assert.deepEqual([result.id, result.status, result.local_receipt],
    [f.id, op === 'start' ? 'recording' : 'aborted', true]);
  const receipt = op === 'stop' ? result : result.receipt;
  assert.match(receipt, receipts[op]);
  return receipt;
}
async function start(f) {
  const pending = await cli(['start', '--context', f.context, '--output-dir', f.output, scenario, '--step', f.labels[0]]);
  assert.match(pending.id, /^rec_[a-f0-9]{32}$/);
  f.id = pending.id;
  await perform(f, pending, 'start');
}
async function mark(f) {
  const marked = await cli(['step', '--id', f.id, f.labels[1]]);
  assert.deepEqual([marked.context, marked.id, marked.scenario, marked.status, marked.step_number, marked.step_label],
    [f.context, f.id, scenario, 'recording', 2, f.labels[1]]);
  assert.equal(marked.mcp_action, undefined);
}
async function navigate(f) {
  await tool(f, 'browser_navigate', { url: `${f.origin}/` });
  const snapshot = await tool(f, 'browser_snapshot', {});
  f.ref = /button "Submit" \[ref=(\w+)\]/.exec(snapshot)?.[1];
  check(f.ref, 'missing Submit ref');
}
async function privateTool(f, name, args) {
  const file = join(f.dir, args.filename), filename = path.relative(root, file);
  const result = await tool(f, name, { ...args, filename });
  check(result.includes(`(${filename})`) && !result.includes(f.origin) && !result.includes(f.body), 'expected private file reference');
  return privateBytes(file, f.dir);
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
  const parent = f.output;
  const sealed = JSON.parse(await privateBytes(join(parent, 'state.json'), parent));
  const raw = await privateBytes(join(parent, 'raw.har'), parent);
  assert.deepEqual([sealed.id, sealed.context, sealed.status, sealed.close_prepared, sealed.capture_sha256, sealed.capture_bytes],
    [f.id, f.context, 'closed', true, sha(raw), raw.length]);
  assert.deepEqual([sealed.capture_identity_policy, sealed.last_receipt, sealed.request_count, sealed.pending_count, sealed.failed_count],
    ['project_export_at_stop_ack_v1', f.stopReceipt, 2, 0, 0]);
  return { sha256: sealed.capture_sha256, bytes: sealed.capture_bytes };
}
async function verify(f, finish) {
  const { paths, status } = finish;
  check(status === 'recorded', `clean fixture did not record: ${status}`);
  assert.equal(finish.directory, f.output);
  assert.deepEqual(JSON.parse(await privateBytes(join(f.output, 'manifest.json'), f.output)), finish);
  const readArtifact = key => privateBytes(paths[key], f.output);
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
async function abortControl(f, bootstrap) {
  const control = { ...f, context: await blank(f, bootstrap), output: join(f.dir, 'abandoned'), labels: ['Abort control'] };
  check(pair.every(other => other.context !== control.context), 'expected fresh abort context');
  await start(control);
  const pending = await cli(['abort', '--id', control.id]);
  const receipt = await perform(control, pending, 'abort');
  await tool(control, 'browser_close', {});
  assert.equal((await cli(['status', '--id', control.id])).status,'aborted');
  const refusal = await cli(['finish', '--id', control.id], 'MCP_STOP_REQUIRED');
  await assert.rejects(lstat(join(control.output, 'manifest.json')), { code: 'ENOENT' });
  return { id: control.id, context: control.context, receipt, finish_error: refusal.error };
}
async function finalize(f) {
  await gate(f);
  const pending = await cli(['prepare-close', '--id', f.id]);
  await cli(['finish', '--id', f.id], 'RECEIPT_REQUIRED');
  f.stopReceipt = await perform(f, pending, 'stop');
  const finish = await cli(['finish', '--id', f.id]);
  const seal = await closeSeal(f);
  await tool(f, 'browser_close', {});
  const checked = await verify(f, finish);
  assert.deepEqual(await cli(['finish', '--id', f.id]), finish);
  assert.deepEqual(await closeSeal(f), seal);
  return { ...checked, seal };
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
  const bootstrap = await cli(['bootstrap-path']);
  assert.equal(bootstrap, join(path.dirname(recorder), '../scripts/mcp-bootstrap.js'));
  evidence.inputs.bootstrap_sha256 = sha(await readFile(bootstrap));
  evidence.inputs.recorder_sha256 = sha(await readFile(recorder));
  for (const f of pair) { await setup(f); f.context = await blank(f, bootstrap); }
  assert.notEqual(a.context, b.context);
  assert.deepEqual((await cli(['list'])).recordings, []);
  const started = await Promise.allSettled(pair.map(start));
  for (const result of started) if (result.status === 'rejected') throw result.reason;
  const starts = evidence.cmds.filter(c => c.args[0] === 'start' && c.exit === 0);
  check(starts.length === 2 && Math.max(...starts.map(c => c.began)) < Math.min(...starts.map(c => c.ended)),
    'distinct-context CLI processes must overlap');
  assert.notEqual(a.id, b.id);
  await cli(['finish', '--id', b.id], 'MCP_STOP_REQUIRED');
  await listing([[a, 1, 'recording'], [b, 1, 'recording']]);
  await navigate(a);
  await mark(a);
  await navigate(b);
  await listing([[a, 2, 'recording'], [b, 1, 'recording']]);
  await tool(a, 'browser_click', { element: 'Submit', target: a.ref });
  await mark(b);
  await tool(b, 'browser_click', { element: 'Submit', target: b.ref });
  for (const f of pair) {
    evidence.results[f.name] = await finalize(f);
    if (f === a) await listing([[a, 2, 'recorded'], [b, 2, 'recording']]);
  }
  const proofs = Object.values(evidence.results);
  for (const key of ['raw_sha256', 'annotated_sha256', 'steps_sha256', 'terminal_sha256'])
    assert.notEqual(proofs[0][key], proofs[1][key]);
  for (const k of ['raw','annotated','steps']) assert.notEqual(proofs[0].paths[k], proofs[1].paths[k]);
  await listing([[a, 2, 'recorded'], [b, 2, 'recorded']]);
  evidence.abort_control = await abortControl(a, bootstrap);
  for (const f of pair) assert.deepEqual(f.hits, [['GET', '/', ''], ['POST', '/submit', f.name]]);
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
