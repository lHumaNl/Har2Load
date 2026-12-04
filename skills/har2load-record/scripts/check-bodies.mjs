// Offline, post-close inspection of embedded *response* bodies, not wire or replay validation.
// "ok" means no detected evidence gaps; a plausible but truncated text body can pass.
import { createHash } from 'node:crypto';
import { constants } from 'node:fs';
import { lstat, open } from 'node:fs/promises';
import { isAbsolute } from 'node:path';
import { auditBodies } from './body-audit.mjs';
import { validateHarBytes } from './annotation.mjs';

const BYTE_LIMIT = 64 * 1024 * 1024;
const EXIT = { ok: 0, invalid: 2, review_required: 3 };
const demand = condition => { if (!condition) throw new Error(); };

async function boundedBytes(file) {
  const before = await file.stat();
  demand(before.isFile() && before.size <= BYTE_LIMIT);
  const bytes = Buffer.alloc(before.size);
  let offset = 0;
  while (offset < bytes.length) {
    const { bytesRead } = await file.read(bytes, offset, bytes.length - offset, offset);
    demand(bytesRead > 0);
    offset += bytesRead;
  }
  const after = await file.stat();
  demand(after.size === before.size && after.mtimeMs === before.mtimeMs && after.ctimeMs === before.ctimeMs);
  return bytes;
}

async function readLocalFile(args) {
  const [path] = args;
  demand(args.length === 1 && isAbsolute(path) && !/^[/\\]{2}/.test(path));
  demand((await lstat(path)).isFile());
  const flags = constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW;
  const file = await open(path, flags);
  try { return await boundedBytes(file); } finally { await file.close(); }
}

async function main(args) {
  const report = { status: 'invalid', entry_count: null, gap_count: null, issues: [], capture_sha256: null };
  try {
    const bytes = await readLocalFile(args);
    report.capture_sha256 = createHash('sha256').update(bytes).digest('hex');
    report.entry_count = validateHarBytes(bytes);
    const har = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
    const entries = har?.log?.entries;
    const audit = auditBodies(entries);
    demand(report.entry_count === audit.entry_count);
    Object.assign(report, audit);
  } catch { /* Filesystem and parser errors can contain private paths or captured data. */ }
  process.stdout.write(`${JSON.stringify(report)}\n`);
  process.exitCode = EXIT[report.status];
}

await main(process.argv.slice(2));
