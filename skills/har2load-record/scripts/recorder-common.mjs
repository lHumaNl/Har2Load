import { createHash } from 'node:crypto';

export const MiB = 1024 * 1024;
export const MAX_STEPS = 4096;
export const MAX_REQUESTS = 65536;
export const RECORDING_PROFILE = Object.freeze({
  mode:'mcp_native_v2',
  clock_policy:'mcp_start_stop_cli_steps_v1',
  capture_identity_policy:'project_export_at_stop_ack_v1',
});

export function validRecorderMode(state) {
  return Object.entries(RECORDING_PROFILE).every(([key,value]) => state?.[key] === value);
}
export const digest = bytes => createHash('sha256').update(bytes).digest('hex');
export const json = value => Buffer.from(`${JSON.stringify(value)}\n`);

const MAX_LABEL = 256;
export function validLabel(label) {
  return typeof label === 'string' && label.trim().length > 0 && label.length <= 2 * MAX_LABEL &&
    [...label].length <= MAX_LABEL && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(label);
}

export const validTf = tf => typeof tf === 'string' && /^TF_[A-Za-z][A-Za-z0-9_.-]{0,59}$/.test(tf);
export const MAX_TFS = 64;

function tfSequenceError(steps) {
  const names = new Map();
  let previous;
  for (const { tf } of steps) {
    if (!validTf(tf)) return 'INVALID_TF';
    if (tf === previous) continue;
    const key = tf.toLowerCase();
    if (names.has(key)) return names.get(key) === tf ? 'TF_NOT_CONTIGUOUS' : 'TF_CASE_CONFLICT';
    if (names.size >= MAX_TFS) return 'TF_LIMIT';
    names.set(key, tf);
    previous = tf;
  }
  return null;
}

// first_tf pins opt-in before the first receipt.
export function validTfSequence({ first_tf, steps }) {
  if (first_tf === undefined) return steps.every(step => step.tf === undefined);
  if (!validTf(first_tf) || (steps.length && steps[0].tf !== first_tf)) return false;
  return tfSequenceError(steps) === null;
}

export function checkNextTf(state, tf) {
  if (state.first_tf === undefined && tf === undefined) return;
  if (state.first_tf === undefined) throw new Error('UNTAGGED_RECORDING');
  const error = tfSequenceError([...state.steps, { tf }]);
  if (error) throw new Error(error);
}
