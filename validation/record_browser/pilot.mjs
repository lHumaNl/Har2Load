// Opt-in, synthetic browser acceptance only. Never read a site URL from arguments.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFile, stat, writeFile } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { recordUC } from '../../skills/har2load-record/scripts/record.mjs';

if (process.env.HAR2LOAD_BROWSER_PILOT !== '1') throw new Error('synthetic pilot opt-in required');
const [pwModule, cli, directory] = process.argv.slice(2);
assert([pwModule, cli, directory].every(s => typeof s === 'string' && path.isAbsolute(s)));
const { chromium } = await import(pathToFileURL(pwModule));
const pageHTML = `<!doctype html><meta charset=utf-8><title>Private pilot</title>
<link rel=stylesheet href=/ui.css><h1>Catalog</h1>
<label>Test password<input type=password></label><button id=login>Sign in</button>
<section hidden><label>Item<select><option value="">Choose</option>
<option value="beta">Beta</option></select></label><button id=create disabled>Create</button></section>
<output></output>
<script>
document.querySelector('#login').onclick = async () => {
 const r = await fetch('/login', {method:'POST',body:document.querySelector('input').value});
 if (r.ok) document.querySelector('section').hidden = false;
};
document.querySelector('select').onchange = async e => {
 const r = await fetch('/available?item='+encodeURIComponent(e.target.value));
 if ((await r.json()).available) document.querySelector('#create').disabled = false;
};
document.querySelector('#create').onclick = async () => {
 const accepted = await fetch('/upload/photo.png?item='+document.querySelector('select').value,
   {method:'POST', body:'synthetic input'});
 if (!accepted.ok) return;
 const pending = await (await fetch('/poll?attempt=1')).json();
 if (pending.result !== 'pending') return;
 const final = await (await fetch('/poll?attempt=2')).json();
 document.querySelector('output').textContent = final.result;
};
</script>`;
const server = http.createServer(async (req, res) => {
  if (req.url === '/') {
    res.writeHead(200, { 'content-type':'text/html;charset=utf-8' }); res.end(pageHTML);
  } else if (req.url === '/ui.css') {
    res.writeHead(200, { 'content-type':'text/css' }); res.end('button { color: navy }');
  } else if (req.url === '/login' && req.method === 'POST') {
    let body = ''; for await (const chunk of req) body += chunk;
    if (body !== 'dummy-fixture') { res.writeHead(401); res.end(); return; }
    res.writeHead(200, { 'set-cookie':'pilot-session=dummy-only; Path=/; HttpOnly' });
    res.end('signed in');
  } else if (req.headers.cookie !== 'pilot-session=dummy-only') {
    res.writeHead(401); res.end();
  } else if (req.url === '/available?item=beta') {
    res.writeHead(200, { 'content-type':'application/json' }); res.end('{"available":true}');
  } else if (req.url === '/upload/photo.png?item=beta' && req.method === 'POST') {
    res.writeHead(202, { 'content-type':'application/json' }); res.end('{"task":"demo"}');
  } else if (/^\/poll\?attempt=[12]$/.test(req.url)) {
    res.writeHead(200, { 'content-type':'application/json' });
    res.end(JSON.stringify({ result:req.url.endsWith('1') ? 'pending' : 'created' }));
  } else { res.writeHead(404); res.end(); }
});
await new Promise((ok, fail) => { server.once('error', fail); server.listen(0, '127.0.0.1', ok); });
let browser;
try {
  const origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch({ executablePath: process.env.HAR2LOAD_PILOT_CHROMIUM,
    args: ['--disable-background-networking',
    '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
  const old = await browser.newContext();
  await old.addCookies([{ name:'from-discovery', value:'old', url:origin }]);
  await old.close();
  const ledger = [];
  const result = await recordUC({ browser, directory, run: async ({ page, context, step }) => {
    assert.equal((await context.cookies()).length, 0);
    await step('01 · Sign in', async mark => {
      const [css, navigation] = await Promise.all([
        page.waitForResponse(r => r.url() === `${origin}/ui.css`), page.goto(origin),
      ]);
      assert(css.ok() && navigation.ok());
      mark(navigation.request());   // CSS deliberately left unassigned, not filtered.
      await page.getByRole('heading', {name:'Catalog'}).waitFor();
      await page.getByLabel('Test password').fill('dummy-fixture');
      const [login] = await Promise.all([page.waitForResponse(origin+'/login'),
        page.getByRole('button', {name:'Sign in'}).click()]);
      assert(login.ok()); mark(login.request());
      await page.getByLabel('Item').waitFor();
      ledger.push('01: Signed in through the UI. Observed: item selector became visible.');
    });
    await step('02 · Select item', async mark => {
      const [available] = await Promise.all([page.waitForResponse(origin+'/available?item=beta'),
        page.getByLabel('Item').selectOption('beta')]);
      assert(available.ok()); mark(available.request());
      await page.locator('#create:enabled').waitFor();
      ledger.push('02: Selected Beta. Observed: Create became enabled.');
    });
    await step('03 · Create item', async mark => {
      const [post, pending, terminal] = await Promise.all([
        ...['/upload/photo.png?item=beta','/poll?attempt=1','/poll?attempt=2'].map(
          p => page.waitForResponse(r => r.url() === origin + p)),
        page.getByRole('button', {name:'Create'}).click(),
      ]);
      assert.equal(post.status(), 202);
      for (const response of [post,pending,terminal]) mark(response.request());
      await page.getByText('created', {exact:true}).waitFor();
      ledger.push('03: Submitted Beta. Observed: acknowledgement, pending poll, then UI displayed created.');
    });
  }});
  const file = name => path.join(directory,name);
  assert.equal(result.status,'recorded');
  await writeFile(file('route.txt'),ledger.join('\n')+'\n',{flag:'wx',mode:0o600});
  const read = async name => JSON.parse(await readFile(file(name),'utf8'));
  const capture = await read('raw.har'), map = await read('steps.json');
  const manifest = await read('manifest.json');
  assert.equal(manifest.status, 'recorded');
  assert.equal(manifest.unresolved_mark_count, 0);
  assert.equal(manifest.steps_sha256,
    createHash('sha256').update(await readFile(file('steps.json'))).digest('hex'));
  const entries = capture.log.entries;
  assert.equal(createHash('sha256').update(await readFile(file('raw.har'))).digest('hex'),
    map.capture_sha256);
  assert(entries.every(e => new URL(e.request.url).origin === origin));
  assert(entries.some(e => e.request.url.endsWith('/ui.css')));
  const post = entries.find(e => e.request.url.includes('/upload/'));
  assert.equal(post.request.postData.text,'synthetic input');
  assert(post.request.headers.some(h => h.name.toLowerCase()==='cookie' &&
    h.value.includes('pilot-session=dummy-only') && !h.value.includes('from-discovery')));
  assert(entries.some(e => (e.response.content.text || '').includes('"created"')));
  assert.deepEqual(map.steps.map(s => s.entries.length), [2,1,3]);
  assert.equal(entries[map.steps[0].entries[0]].request.url, origin+'/');
  assert.deepEqual(map.steps[2].entries.map(i => new URL(entries[i].request.url).pathname).sort(),
    ['/poll','/poll','/upload/photo.png']);
  const invoke = (...args) => JSON.parse(execFileSync(cli,args,{encoding:'utf8'}));
  const args = ['annotate', file('raw.har'),'--steps',file('steps.json')];
  const predicted = invoke(...args,'--check').data.output_sha256;
  const artifact = file('annotated.har');
  assert.equal(invoke(...args,'--output',artifact).data.output_sha256,predicted);
  invoke('import',artifact,'--workspace',file('pilot-ws'));
  const labeled = await read('annotated.har');
  assert.equal(labeled.log.entries.length,entries.length);
  assert.equal(labeled.log.entries.find(e=>e.request.url.includes('/upload/')).comment,'03 · Create item');
  assert.equal(labeled.log.entries.find(e=>e.request.url.endsWith('/ui.css')).comment,undefined);
  assert((await stat(artifact)).isFile());
  console.log(JSON.stringify({status:'passed', browser:browser.version(), entries:entries.length,
    assigned:6, singleton_fallback_count:manifest.singleton_fallback_count,
    raw_sha256:map.capture_sha256, annotated_sha256:predicted}));
} finally {
  try { if (browser) await browser.close(); }
  finally { await new Promise(ok => server.close(ok)); }
}
