// Opt-in native regression for the already installed macOS pilot tools. Synthetic loopback only.
// HAR payloads stay in the fresh private workspace; the ledger contains counts and digests.
// Optional: append --control PATH to check the pinned historical negative-control HAR.
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { lstat, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';

function check(condition, message) { if (!condition) throw Error(message); }
check(process.platform === 'darwin' && process.env.HAR2LOAD_FINISH_PROBE === '1', 'explicit macOS pilot opt-in required');
const [mcp, sdk, chromium, ...options] = process.argv.slice(2);
check([mcp, sdk, chromium].every(p => p && path.isAbsolute(p)), 'supply local MCP cli.js, SDK package directory, Chromium executable');
check(!options.length || (options.length === 2 && options[0] === '--control' && options[1]),
  'expected optional --control PATH');
const controlPath = options.length ? path.resolve(options[1]) : null;
const pkg = JSON.parse(await readFile(path.join(path.dirname(mcp), 'package.json')));
check(pkg.name === '@playwright/mcp' && pkg.version === '0.0.86' && path.basename(mcp) === 'cli.js', 'unexpected MCP');
const { Client } = await import(pathToFileURL(path.join(sdk, 'dist/esm/client/index.js')));
const { StdioClientTransport } = await import(pathToFileURL(path.join(sdk, 'dist/esm/client/stdio.js')));
process.umask(0o077);
const workspaces = fileURLToPath(new URL('../../workspaces/', import.meta.url));
await mkdir(workspaces, { recursive: true, mode: 0o700 });
const dir = await mkdtemp(path.join(workspaces, 'finish-proof-'));
const temp = path.join(dir, 'tmp');
await mkdir(temp);
const sockets = await realpath(await mkdtemp('/tmp/pwf-')); // Darwin Unix socket path limit
const rawPath = path.join(dir, 'raw.har');
const save = (name, value) => writeFile(path.join(dir, name), JSON.stringify(value, null, 2), { flag: 'wx' });
const sha = data => createHash('sha256').update(data).digest('hex');
const start = performance.now(), now = () => Math.round(performance.now() - start);
const events = [], mark = name => events.push({ name, ms: now() });
const signature = randomUUID(), suffix = randomUUID(), pollPath = `/poll?sig=${signature}`;
const html = `<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,"><title>Finish probe</title>
<p id="state">Pending</p><script>(async () => {
  await (await fetch('${pollPath}')).text();
  const ack = await (await fetch('/reserve', {method:'POST', body:'207'})).text();
  if (ack !== 'accepted 207') return;
  document.querySelector('#state').textContent = 'Reservation confirmed';
  await (await fetch('${pollPath}')).text();
})();</script>`;
const expected = [
  ['GET', '/', html], ['GET', pollPath, 'initial-poll'], ['POST', '/reserve', 'accepted 207'],
  ['GET', pollPath, `final-poll:${suffix}`],
];
let hitCount = 0, release, fault, timer;
const site = http.createServer(async (req, res) => {
  try {
    const index = hitCount++, row = expected[index];
    check(row && req.method === row[0] && req.url === row[1], 'unexpected fixture request');
    let requestBody = '';
    for await (const chunk of req) requestBody += chunk;
    check(requestBody === (index === 2 ? '207' : ''), 'unexpected fixture request body');
    res.writeHead(200, {
      'Content-Type': index ? 'text/plain; charset=utf-8' : 'text/html; charset=utf-8',
      'Content-Length': Buffer.byteLength(row[2]), 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
    });
    if (index !== 3) { res.end(row[2]); return; }
    // Send enough for the native response event, but withhold the unique suffix until the MCP body call.
    res.write('final-poll:'); mark('terminal-headers-and-prefix-written');
    release = () => { mark('terminal-suffix-released'); res.end(row[2].slice('final-poll:'.length)); };
  } catch (e) { fault = e; res.destroy(); }
});
const limited = (p, ms, message) => Promise.race([p, delay(ms, null, { ref: false }).then(() => { throw Error(message); })]);
const c = new Client({ name: 'plain-finish-probe', version: '1' });
let stage = 'initialization', transport;
try {
  const cli = path.resolve(workspaces, '../.venv/bin/har2load');
  const sazCheck = file => JSON.parse(execFileSync(cli, ['export', 'saz', file, '--check'], {
    timeout: 5000, encoding: 'utf8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
  })).data;
  let control = { status: 'not_requested' };
  if (controlPath) {
    stage = 'historical control';
    const digest = sha(await readFile(controlPath));
    check(digest === '83d653b457651522c0988af3f196dc3b622dec286e14c2bc018ed370da340ca6', 'unexpected historical control bytes');
    const result = sazCheck(controlPath);
    check(result.capture_sha256 === digest && result.entry_count === 4 && result.missing_response_body_count === 1 &&
      JSON.stringify(result.first_missing_response_body_indices) === '[3]', 'prior negative control mismatch');
    control = { ...result, status: 'verified' };
  }
  stage = 'loopback setup';
  await new Promise((ok, fail) => site.once('error', fail).listen(0, '127.0.0.1', ok));
  const origin = `http://127.0.0.1:${site.address().port}`;
  const cfg = path.join(dir, 'config.json');
  await save('config.json', { browser: { isolated: true,
    launchOptions: { executablePath: chromium, chromiumSandbox: true, headless: true },
    contextOptions: { recordHar: { path: rawPath, mode: 'full', content: 'embed' } } },
    network: { allowedOrigins: [origin] }, outputDir: dir });
  transport = new StdioClientTransport({ command: process.execPath, args: [mcp, '--config', cfg, '--caps=vision'],
    cwd: dir, env: { HOME: dir, TMPDIR: temp, XDG_CACHE_HOME: temp, PWTEST_SOCKETS_DIR: sockets, PATH: process.env.PATH },
    stderr: 'pipe' });
  transport.stderr.resume();
  const rawCall = async (name, args) => {
    const r = await c.callTool({ name, arguments: args }, undefined, { timeout: 8000 });
    check(!r.isError, `${name} returned error`);
    return r;
  };
  const call = async (name, args) => (await rawCall(name, args)).content.filter(p => p.type === 'text').map(p => p.text).join('\n');
  // Only these three network calls are under the transcript privacy assertion.
  const transcripts = [], fileEvidence = [];
  const privateFile = async (name, args) => {
    const result = await rawCall(name, args), { filename } = args;
    const record = { name, arguments: args, result };
    const serialized = JSON.stringify(record);
    check([origin, signature, suffix].every(s => !serialized.includes(s)), 'network tool transcript exposed a fixture marker');
    check(result.content.length === 1 && result.content[0].type === 'text' &&
      result.content[0].text.includes(`(./${filename})`), 'expected a local file reference');
    const file = path.join(dir, filename), stat = await lstat(file);
    check(stat.isFile() && !(stat.mode & 0o077) && stat.size > 0 && stat.size <= 8192, 'missing, public, empty, or oversized result file');
    const bytes = await readFile(file);
    check(bytes.length === stat.size, 'unexpected result file size');
    transcripts.push(record);
    fileEvidence.push({ filename, bytes: bytes.length, sha256: sha(bytes) });
    return bytes;
  };
  stage = 'connect/navigate';
  await limited(c.connect(transport), 8000, 'connection deadline');
  await call('browser_navigate', { url: origin + '/' });
  stage = 'visible UI';
  await call('browser_wait_for', { text: 'Reservation confirmed' });
  const snapshot = await call('browser_snapshot', {});
  check(/paragraph [^\n]*: Reservation confirmed(?:\n|$)/.test(snapshot), 'visible confirmation missing');
  mark('visible-confirmation-snapshot');
  stage = 'first inventory';
  const inventory = async filename => {
    const bytes = await privateFile('browser_network_requests', { all: true, static: true, filename });
    return bytes.toString('utf8').trimEnd().split('\n').map(line => {
      const m = /^(\d+)\. \[(\w+)\] (\S+) => \[(\d+)\] .+$/.exec(line);
      check(m && new URL(m[3]).origin === origin, 'unexpected network row or missing response status');
      return { index: Number(m[1]), method: m[2], url: m[3], status: Number(m[4]) };
    });
  };
  const first = await inventory('inventory-before.txt');
  check(!fault && release && first.length === expected.length && first.every((v, i) =>
    v.index === i + 1 && v.method === expected[i][0] && v.url === origin + expected[i][1] && v.status === 200),
  'expected four numbered 200 responses with terminal body still withheld');
  mark('four-numbered-200s-with-terminal-body-incomplete');
  const polls = first.filter(r => r.method === 'GET' && r.url === origin + pollPath);
  check(polls.length === 2, 'expected two GET /poll occurrences');
  stage = 'stock response-body';
  mark('terminal-response-body-requested');
  const reply = privateFile('browser_network_request', { index: polls[1].index, part: 'response-body', filename: 'terminal-body.txt' });
  timer = setTimeout(release, 300); // fixture delay only, never a success criterion
  const toolBody = await reply;
  check(toolBody.equals(Buffer.from(expected[3][2])), 'complete unique terminal body absent in saved response');
  mark('exact-terminal-body-observed');
  stage = 'final inventory';
  const final = await inventory('inventory-after.txt');
  check(JSON.stringify(first) === JSON.stringify(final) && hitCount === 4 && !fault, 'additional or changed finite work');
  mark('finite-inventory-rechecked');
  stage = 'explicit close';
  await call('browser_close', {}); mark('browser-close-returned');
  stage = 'offline verification';
  const raw = await readFile(rawPath), log = JSON.parse(raw).log;
  check(log.version === '1.2' && log.entries.length === expected.length, 'unexpected raw HAR inventory');
  const rows = log.entries.map(({ request, response }, i) => {
    const [method, target, body] = expected[i], { text, encoding, size } = response.content;
    check(request.method === method && request.url === origin + target && response.status === 200 &&
      (i === 2 ? request.postData?.text === '207' : !request.postData), `row ${i}: request/status differs`);
    check(typeof text === 'string' && (!encoding || encoding === 'base64'), `row ${i}: missing body or unsupported encoding`);
    const bytes = Buffer.from(text, encoding || 'utf8');
    check(size === bytes.length && bytes.equals(Buffer.from(body)), `row ${i}: response body bytes differ`);
    return { harIndex: i, method, pathname: new URL(request.url).pathname, status: response.status, size, response_sha256: sha(bytes) };
  });
  const checkResult = sazCheck(rawPath);
  check(checkResult.capture_sha256 === sha(raw) && checkResult.entry_count === rows.length &&
    checkResult.missing_response_body_count === 0 && !checkResult.write_performed &&
    sha(await readFile(rawPath)) === sha(raw), 'raw integrity or offline gap check failed');
  await save('network-transcript.json', transcripts);
  await save('proof.json', { result: 'PASS', events, fileEvidence, networkTranscriptsChecked: transcripts.length,
    selectedIndex: polls[1].index, pollOccurrence: 2,
    toolBody_sha256: sha(toolBody), hitCount, rows, rawBytes: raw.length, checkResult, control,
    browser: log.browser, inputs: { mcp, version: pkg.version, sdk, chromium }, probe_sha256: sha(await readFile(fileURLToPath(import.meta.url))) });
  console.log('PASS', dir, sha(raw), '4/4 exact bodies; zero gaps');
} catch (e) {
  // Do not dump tool responses, snapshots, request headers, or bodies, even on failure.
  await save('failure.json', { stage, hitCount, events, reason: String(e.message).split('\n')[0].slice(0, 120) });
  console.error('NOT VERIFIED', dir, stage); process.exitCode = 1;
} finally {
  clearTimeout(timer);
  site.closeAllConnections(); site.close();
  try { await limited(c.close(), 5000, 'shutdown deadline'); }
  finally { await rm(sockets, { recursive: true, force: true }); }
}
