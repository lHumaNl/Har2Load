import { createHash } from 'node:crypto';

export const MiB = 1024 * 1024;
export const MAX_STEPS = 4096;
export const MAX_REQUESTS = 65536;
export const PRIVATE_FILE = { flag: 'wx', mode: 0o600 };
export const digest = bytes => createHash('sha256').update(bytes).digest('hex');
export const json = value => Buffer.from(`${JSON.stringify(value)}\n`);

const MAX_LABEL = 256;
export function validLabel(label) {
  return typeof label === 'string' && label.trim().length > 0 && label.length <= 2 * MAX_LABEL &&
    [...label].length <= MAX_LABEL && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(label);
}
