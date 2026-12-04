// One synthetic run. Supply a new file for the URL; navigate only to that URL.
import { randomUUID } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';

if (process.argv.length !== 3) throw Error('Usage: node server.mjs NEW_URL_FILE');
const prefix = `/${randomUUID()}/`;
const pages = Object.fromEntries(['catalog', 'details'].map(name =>
  [name, readFileSync(new URL(`${name}.html`, import.meta.url), 'utf8')]));
const data = { items: 'item 1', price: '10', summary: 'Item 1 ready', permissions: 'Can view' };
const done = new Set();
let pending;
const server = createServer((req, res) => {
  const name = req.url?.startsWith(prefix) ? req.url.slice(prefix.length) : '';
  res.setHeader('Connection', 'close');
  res.setHeader('Cache-Control', 'no-store');
  res.setHeader('Content-Security-Policy',
    "default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'; img-src data:");
  let text;
  if (req.method === 'POST' && name === 'select' && pending) {
    pending.end('stock'); pending = undefined; text = 'selected';
  } else if (req.method === 'GET' && name === 'availability' && !pending) {
    res.setHeader('Content-Type', 'text/plain; charset=utf-8');
    res.setHeader('Content-Length', 8);
    pending = res;
    res.write('in ');
    return;
  } else if (req.method === 'GET' && Object.hasOwn(pages, name)) text = pages[name];
  else if (req.method === 'GET' && Object.hasOwn(data, name)) text = data[name];
  else { res.writeHead(404); res.end(); return; }
  res.setHeader('Content-Type', `${Object.hasOwn(pages, name) ? 'text/html' : 'text/plain'}; charset=utf-8`);
  res.setHeader('Content-Length', Buffer.byteLength(text));
  res.end(text);
  done.add(name);
  if (done.has('summary') && done.has('permissions')) server.close();
});
server.listen(0, '127.0.0.1', () => {
  writeFileSync(process.argv[2], `http://127.0.0.1:${server.address().port}${prefix}catalog`, {flag:'wx'});
});
setTimeout(() => { server.close(); server.closeAllConnections(); }, 300_000).unref();
