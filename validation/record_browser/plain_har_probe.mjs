// One local document over stdio. Operator supplies trusted local package/browser files.
// PASS proves the document response in the HAR, not a package signature or network audit.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, writeFile } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

assert.equal(process.env.HAR2LOAD_PLAIN_PROBE, '1', 'explicit local pilot opt-in required');
const [mcp, sdk, chromium] = process.argv.slice(2);
assert([mcp, sdk, chromium].every(p => p && path.isAbsolute(p)), 'local MCP entry, SDK root, browser executable');
const pkg = JSON.parse(await readFile(path.join(path.dirname(mcp), 'package.json')));
assert.deepEqual([path.basename(mcp), pkg.name, pkg.version], ['cli.js', '@playwright/mcp', '0.0.86']);
process.umask(0o077);
if (process.platform === 'linux') {
  // Run inside an externally provisioned network namespace, not on the host network.
  const devices = (await readFile('/proc/self/net/dev', 'utf8')).split('\n').slice(2)
    .filter(line => line.includes(':')).map(line => line.split(':')[0].trim());
  assert.deepEqual(devices, ['lo'], 'expected loopback-only network namespace');
} else assert.equal(process.platform, 'darwin', 'requires macOS sandbox or Linux loopback-only namespace');
const { Client } = await import(pathToFileURL(path.join(sdk, 'dist/esm/client/index.js')));
const { StdioClientTransport } = await import(pathToFileURL(path.join(sdk, 'dist/esm/client/stdio.js')));
const workspace = fileURLToPath(new URL('../../workspaces/', import.meta.url));
await mkdir(workspace, { recursive: true, mode: 0o700 });
const dir = await mkdtemp(path.join(workspace, 'plain-har-proof-'));
// Short private path for Darwin's Unix socket names. The HAR stays in the attempt.
const tmp = await realpath(await mkdtemp('/tmp/pwh-'));
const raw = path.join(dir, 'raw.har'), cfg = path.join(dir, 'config.json');
const html = `<title>Local HAR proof</title><p>${randomUUID()}</p>`;
let hits = 0;
const site = http.createServer((req, res) => {
  if (req.url !== '/proof' || req.method !== 'GET') { res.writeHead(404).end(); return; }
  hits++;
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' }).end(html);
});
await writeFile(cfg, JSON.stringify({ browser: { isolated: true,
  launchOptions: { executablePath: chromium, chromiumSandbox: true, headless: true },
  contextOptions: { recordHar: { path: raw, mode: 'full', content: 'embed' } } }, outputDir: dir }));
await new Promise((ok, fail) => site.once('error', fail).listen(0, '127.0.0.1', ok));
const port = site.address().port, url = `http://127.0.0.1:${port}/proof`;
const profile = `(version 1)(allow default)(deny network*)
 (allow network-outbound (remote ip "localhost:${port}"))
 (allow network* (local unix-socket) (remote unix-socket))
 (deny file-write*)(allow file-write* (subpath ${JSON.stringify(dir)}) (subpath ${JSON.stringify(tmp)}) (literal "/dev/null"))`;
const cli = [mcp, '--config', cfg, '--caps=vision'], darwin = process.platform === 'darwin';
const transport = new StdioClientTransport({ command: darwin ? '/usr/bin/sandbox-exec' : process.execPath,
  args: darwin ? ['-p', profile, process.execPath, ...cli] : cli, cwd: dir, stderr: 'pipe',
  env: { HOME: dir, TMPDIR: tmp, XDG_CACHE_HOME: tmp, PATH: process.env.PATH, PWTEST_SOCKETS_DIR: tmp } });
transport.stderr.resume();
const c = new Client({ name: 'plain-har-probe', version: '1' });
const call = (name, args) => c.callTool({ name, arguments: args }, undefined, { timeout: 30000 });
try {
  await c.connect(transport);
  assert((await c.listTools()).tools.some(t => t.name === 'browser_mouse_click_xy'));
  const nav = await call('browser_navigate', { url });
  const closed = await call('browser_close', {});
  assert(!nav.isError, nav.content[0]?.text);
  assert(!closed.isError, 'browser_close failed');
  assert.equal(hits, 1, 'fixture must receive exactly one document request');
  const b = await readFile(raw), log = JSON.parse(b).log;
  assert.equal(log.version, '1.2');
  const matches = log.entries.filter(e => e.request.method === 'GET' && e.request.url === url);
  assert.equal(matches.length, 1); const { response } = matches[0]; assert.equal(response.status, 200);
  const { text, encoding } = response.content;
  assert.equal(typeof text, 'string');
  assert(encoding === undefined || encoding === 'base64');
  assert(Buffer.from(text, encoding || 'utf8').equals(Buffer.from(html)), 'document body bytes differ');
  await writeFile(path.join(dir, 'proof.json'), JSON.stringify({ hits, exactBody: true, entries: log.entries.length,
    localInputs: { mcp: await realpath(mcp), packageVersion: pkg.version, chromium: await realpath(chromium) } }));
  console.log('PASS: fixture document body matches HAR', dir);
} catch (e) {
  await writeFile(path.join(dir, 'failure.txt'), `hits=${hits}\n${e.message}\n`);
  console.error('NOT VERIFIED', dir, `hits=${hits}`, e.message.slice(0, 250));
  process.exitCode = 1;
} finally {
  try { await c.close(); } finally { site.closeAllConnections(); await new Promise(ok => site.close(ok)); }
}
