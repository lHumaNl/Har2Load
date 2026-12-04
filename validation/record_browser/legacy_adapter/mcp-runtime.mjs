// Historical validation adapter; not part of the recorder CLI.
// Trusted operator configuration only. No package resolution relative to the agent's workspace.
import { execFile } from 'node:child_process';
import { constants } from 'node:fs';
import { access, lstat, readFile, realpath } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, isAbsolute, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { promisify } from 'node:util';

const exec = promisify(execFile);
const local = createRequire(import.meta.url);
const demand = (ok, message) => { if (!ok) throw new Error(message); };
// Neither the browser nor the offline CLI needs model-provider credentials, SDK paths,
// shell initialization hooks or the environment of unrelated OpenCode integrations.
const CHILD_KEYS = new Set(('PATH HOME USER LOGNAME LANG LANGUAGE LC_ALL LC_CTYPE TMP TMPDIR TEMP ' +
  'SYSTEMROOT WINDIR USERPROFILE LOCALAPPDATA APPDATA PROGRAMFILES PROGRAMFILES(X86) ' +
  'DISPLAY WAYLAND_DISPLAY XAUTHORITY XDG_RUNTIME_DIR XDG_CACHE_HOME DBUS_SESSION_BUS_ADDRESS ' +
  'HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY SSL_CERT_FILE SSL_CERT_DIR').split(' '));
function childEnv() {
  return Object.fromEntries(Object.entries(process.env).filter(([k]) => CHILD_KEYS.has(k.toUpperCase())));
}

async function executable(path) {
  demand(typeof path === 'string' && isAbsolute(path), 'Expected an absolute executable path.');
  const resolved = await realpath(path);
  demand((await lstat(resolved)).isFile(), 'Expected a local executable.');
  await access(resolved, constants.X_OK);
  return resolved;
}

export async function capturePaths(env) {
  const root = env.HAR2LOAD_CAPTURE_ROOT;
  demand(typeof root === 'string' && isAbsolute(root), 'Configure a private capture root.');
  const stat = await lstat(root);
  demand(stat.isDirectory() && (process.platform === 'win32' ||
    (stat.uid === process.getuid() && !(stat.mode & 0o077))), 'Capture root must be private.');
  demand([undefined, '0', '1'].includes(env.HAR2LOAD_HEADLESS), 'Invalid headless option.');
  return { privateRoot: await realpath(root), cli: await executable(env.HAR2LOAD_CLI),
    browserPath: env.HAR2LOAD_CHROMIUM === undefined ? undefined : await executable(env.HAR2LOAD_CHROMIUM),
    headless: env.HAR2LOAD_HEADLESS === '1' };
}

async function checkPackage(root, name, version) {
  const info = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'));
  demand(info.name === name && info.version === version, `Expected ${name} ${version}.`);
}

export async function loadSdk() {
  const root = process.env.HAR2LOAD_SDK_ROOT ??
    dirname(dirname(dirname(dirname(local.resolve('@modelcontextprotocol/sdk/server')))));
  demand(isAbsolute(root), 'Expected an absolute SDK package directory.');
  await checkPackage(root, '@modelcontextprotocol/sdk', '1.26.0');
  const modules = await Promise.all(['server/index', 'server/stdio', 'client/index', 'inMemory', 'types']
    .map(name => import(pathToFileURL(join(root, 'dist', 'esm', `${name}.js`)).href)));
  const [{ Server }, { StdioServerTransport }, { Client }, { InMemoryTransport },
    { ListToolsRequestSchema, CallToolRequestSchema }] = modules;
  return { Server, StdioServerTransport, Client, InMemoryTransport, ListToolsRequestSchema, CallToolRequestSchema };
}

export async function loadRuntime() {
  const { privateRoot, cli, browserPath, headless } = await capturePaths(process.env);
  const entry = process.env.HAR2LOAD_MCP_MODULE ?? local.resolve('@playwright/mcp');
  demand(isAbsolute(entry), 'Expected an absolute Playwright MCP module.');
  const root = dirname(await realpath(entry));
  await checkPackage(root, '@playwright/mcp', '0.0.86');
  demand(await realpath(entry) === join(root, 'index.js'), 'Use the official MCP entrypoint.');
  const require = createRequire(join(root, 'index.js'));
  const { createConnection } = require(entry);
  // Resolve the browser library from MCP's own package tree, not an independent installation.
  const { chromium } = require('playwright');
  async function annotate(directory) {
    demand(dirname(directory) === privateRoot, 'Unexpected capture directory.');
    try {
      const { stdout } = await exec(cli, ['annotate', join(directory, 'raw.har'),
        '--steps', join(directory, 'steps.json'), '--output', join(directory, 'annotated.har')],
      { cwd: directory, timeout: 120000, killSignal: 'SIGKILL', maxBuffer: 65536,
        windowsHide: true, env: { ...childEnv(), PYTHONSAFEPATH: '1', PYTHONNOUSERSITE: '1',
          PYTHONDONTWRITEBYTECODE: '1' } });
      const reply = JSON.parse(stdout);
      demand(reply.operation === 'annotate' && reply.status === 'ok' && reply.data.write_performed,
        'Annotation failed.');
      return reply.data;
    } catch { throw new Error('Offline annotation failed. Preserve the private attempt.'); }
  }
  return { privateRoot, createConnection, annotate, startBrowser: () => chromium.launch({
    headless, env: childEnv(), ...(browserPath ? { executablePath: browserPath } : { channel: 'chrome' }),
    // Keep Chromium's native sandbox enabled; network scope is an operator boundary.
    chromiumSandbox: true, handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false,
  }) };
}
