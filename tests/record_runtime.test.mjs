import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import test from 'node:test';
import { capturePaths } from '../validation/record_browser/legacy_adapter/mcp-runtime.mjs';

async function paths(t) {
  const tmp = await mkdtemp(join(tmpdir(), 'h2l-runtime-'));
  t.after(() => rm(tmp, { recursive: true, force: true }));
  const root = join(tmp, 'private');
  await mkdir(root, { mode: 0o700 });
  const cli = join(tmp, 'har2load');
  await writeFile(cli, '', { mode: 0o700 });
  return { HAR2LOAD_CAPTURE_ROOT: root, HAR2LOAD_CLI: cli };
}

test('requires explicit absolute CLI and private existing capture root', async t => {
  const env = await paths(t);
  const p = await capturePaths(env);
  assert.equal(basename(p.cli), 'har2load');
  assert.equal(basename(p.privateRoot), 'private');
  for (const change of [{ HAR2LOAD_CLI: 'har2load' }, { HAR2LOAD_CAPTURE_ROOT: '.' },
    { HAR2LOAD_HEADLESS: 'maybe' }, { HAR2LOAD_CHROMIUM: 'chrome' }]) {
    await assert.rejects(() => capturePaths({ ...env, ...change }));
  }
});

test('refuses symlink output root and nonprivate POSIX directory', async t => {
  const env = await paths(t);
  const link = env.HAR2LOAD_CAPTURE_ROOT + '-link';
  await symlink(env.HAR2LOAD_CAPTURE_ROOT, link, process.platform === 'win32' ? 'junction' : 'dir');
  await assert.rejects(() => capturePaths({ ...env, HAR2LOAD_CAPTURE_ROOT: link }));
  if (process.platform !== 'win32') {
    await chmod(env.HAR2LOAD_CAPTURE_ROOT, 0o755);
    await assert.rejects(() => capturePaths(env));
  }
});
