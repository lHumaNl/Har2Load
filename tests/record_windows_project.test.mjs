import assert from 'node:assert/strict';
import fs, { linkSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync }
  from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { windowsPathStat } from '../skills/har2load-record/scripts/windows-path.mjs';
import { readChecked, writeNew } from '../skills/har2load-record/scripts/mcp-store.mjs';

const REJECT = { code:'UNSAFE_WINDOWS_PATH' };
const workspace = fileURLToPath(new URL('../workspaces',import.meta.url));

function fixture(t) {
  mkdirSync(workspace,{recursive:true});
  const dir = mkdtempSync(join(workspace,'project-check-'));
  t.after(() => rmSync(dir,{recursive:true,force:true}));
  return dir;
}

test('Windows syntax rejects relative, network, device and alternate-stream paths before I/O', t => {
  const probe = t.mock.method(fs,'lstatSync',()=>assert.fail('unexpected filesystem access'));
  for (const name of ['', 'leaf', '\\rooted', 'Z:relative', 'C:\\', '\\\\server\\share', '\\\\?\\C:\\x',
    '\\\\.\\pipe\\name', 'C:/$bad', 'C:\\bad.\\x', 'C:\\bad \\x', 'C:\\..\\x', 'C:\\f:s',
    'C:\\prn.txt', 'C:\\LPT¹.txt', 'C:\\CON .txt', 'C:\\CONOUT$', 'C:\\a\0b', 'C:\\a\\\\b']) {
    assert.throws(() => windowsPathStat(name,'directory'),REJECT);
  }
  assert.throws(() => windowsPathStat('C:\\valid','unknown'),REJECT);
  assert.equal(probe.mock.callCount(),0);
});

test('Windows walk checks parents first, rejects redirects and compares canonical names', t => {
  const dir = "C:\\quota '$(&) [01] é", file = `${dir}\\mixedCase`, visited = [];
  let redirect, canonical = file;
  t.mock.method(fs,'lstatSync',name => {
    visited.push(name);
    return {isSymbolicLink:()=>name===redirect,isDirectory:()=>name!==file,isFile:()=>name===file};
  });
  const real = t.mock.method(fs.realpathSync,'native',()=>canonical);
  redirect = dir;
  assert.throws(()=>windowsPathStat(file,'file'),REJECT);
  assert.deepEqual(visited,['C:\\',dir]);
  assert.equal(real.mock.callCount(),0);
  redirect = file;
  assert.throws(()=>windowsPathStat(file,'file'),REJECT);
  redirect = null;
  assert.throws(()=>windowsPathStat(file,'directory'),REJECT);
  assert.throws(()=>windowsPathStat(dir,'file'),REJECT);
  for (canonical of [`D:${file.slice(2)}`,file.toLowerCase(),`\\\\server\\share\\mixedCase`])
    assert.throws(()=>windowsPathStat(file,'file'),REJECT);
  canonical = `c:${file.slice(2)}`;
  assert.ok(windowsPathStat(file,'file').isFile());
});

test('native Windows paths must have the declared kind and canonical spelling', {
  skip:process.platform !== 'win32',
}, t => {
  const dir = join(fixture(t),"quota '$(&) [01] é");
  mkdirSync(dir);
  const file = join(dir,'mixedCase');
  writeFileSync(file,'',{flag:'wx'});
  assert.ok(windowsPathStat(dir,'directory').isDirectory());
  assert.ok(windowsPathStat(file,'file').isFile());
  assert.throws(()=>windowsPathStat(file,'directory'),REJECT);
  assert.throws(()=>windowsPathStat(dir,'file'),REJECT);
  assert.throws(()=>windowsPathStat(join(dir,'missing'),'file'),REJECT);
  assert.throws(()=>windowsPathStat(join(dir,'mixedcase'),'file'),REJECT);
});

test('a directory junction or symlink cannot be traversed for project I/O', t => {
  const root = fixture(t), dir = join(root,'real'), alias = join(root,'alias');
  mkdirSync(dir);
  writeNew(dir,'child','contents');
  symlinkSync(dir,alias,process.platform==='win32'?'junction':'dir');
  assert.throws(()=>readChecked(alias,'child',16));
  assert.throws(()=>writeNew(alias,'new',''));
  assert.throws(()=>lstatSync(join(dir,'new')),{code:'ENOENT'});
});

test('exclusive creation writes exact bytes and never truncates an existing name', t => {
  const dir = fixture(t), bytes = Buffer.from([0,0x80,0xff,42]);
  writeNew(dir,'record',bytes);
  assert.throws(()=>writeNew(dir,'record','different'),{code:'EEXIST'});
  assert.deepEqual(readFileSync(join(dir,'record')),bytes);
  writeNew(dir,'text','café');
  assert.deepEqual(readChecked(dir,'text',16),Buffer.from('café','utf8'));
});

test('newly created leaf is refused before writing if it acquires a second link', t => {
  const dir = fixture(t), name = join(dir,'new'), alias = join(dir,'alias');
  const open = fs.openSync;
  t.mock.method(fs,'openSync',(...args)=>{
    const fd = open(...args);
    if (args[0]===name && args[1]==='wx') linkSync(name,alias);
    return fd;
  });
  assert.throws(()=>writeNew(dir,'new','must not be written'));
  assert.equal(lstatSync(name).nlink,2);
  assert.equal(lstatSync(alias).size,0);
});

test('a different empty inode cannot receive the write', t => {
  const dir = fixture(t), name = join(dir,'new'), other = join(dir,'other');
  const open = fs.openSync;
  t.mock.method(fs,'openSync',(...args)=>{
    const fd = open(...args);
    if (args[0]!==name || args[1]!=='wx') return fd;
    fs.closeSync(fd);
    return open(other,'wx');
  });
  assert.throws(()=>writeNew(dir,'new','must not be written'));
  for (const p of [name,other]) assert.equal(lstatSync(p).size,0);
});
