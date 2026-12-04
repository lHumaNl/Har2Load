// Test adapter only: exercise the recorder's public API on the exact files the Python CLI read.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { renderAnnotation, publishAnnotation } from '../../skills/har2load-record/scripts/annotation.mjs';

const [rawPath, stepsPath, outputPath] = process.argv.slice(2);
const raw = await readFile(rawPath);
const steps = await readFile(stepsPath);
let phase = 'render';
let reply;
try {
  const { bytes, ...metadata } = renderAnnotation(raw, steps);
  phase = 'publish';
  await publishAnnotation(outputPath, bytes);
  reply = { metadata };
} catch (error) {
  // Keep the actual message observable to the privacy test. Do not equate runtime error codes.
  reply = { refused: phase, message: String(error) };
}
assert.deepEqual(raw, await readFile(rawPath), 'raw input buffer changed');
assert.deepEqual(steps, await readFile(stepsPath), 'map input buffer changed');
console.log(JSON.stringify(reply));
