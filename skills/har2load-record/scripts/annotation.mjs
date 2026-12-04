// Offline byte-splicing counterpart to har2load.annotation for recorder-produced maps.
import { isUtf8 } from 'node:buffer';
import { createHash, randomUUID } from 'node:crypto';
import { link, open, unlink } from 'node:fs/promises';
import { format, parse } from 'node:path';

const MiB = 1024 * 1024;
const MAX_CAPTURE = 64 * MiB;
const MAX_STEPS = 4096;
const MAX_ENTRIES = 65536;
const MAX_LABEL = 256;
const MAX_DEPTH = 512; // Fail closed before reaching the JS recursion limit.
const MAP_INVALID = 'ANNOTATION_MAP_INVALID';
const messages = {
  ANNOTATION_MAP_INVALID: 'Invalid step map; check its schema and limits.',
  ANNOTATION_STALE: 'Map does not match the source HAR bytes.',
  ANNOTATION_INDEX_INVALID: 'Entry index outside source HAR.',
  ANNOTATION_ENTRY_INVALID: 'Assigned entry is not an object.',
  ANNOTATION_COMMENT_CONFLICT: 'Assigned entry has a different comment; original preserved.',
  ANNOTATION_LIMIT: 'Annotated HAR exceeds the import limit.',
  HAR_ENTRY_LIMIT: 'HAR exceeds the recording entry limit.',
  HAR_INVALID_STRUCTURE: 'Input must contain a log.entries array.',
  HAR_DUPLICATE_KEY: 'Duplicate JSON object keys are unsupported.',
  HAR_NONFINITE_NUMBER: 'Nonfinite JSON numbers are unsupported.',
  HAR_INVALID_UTF8: 'Input must be UTF-8 JSON.',
  HAR_INVALID_JSON: 'Input is not supported JSON.',
  INPUT_TOO_LARGE: 'Input exceeds the configured size limit.',
  ANNOTATION_DESTINATION_EXISTS: 'Output must be a new file.',
  ANNOTATION_WRITE_FAILED: 'Could not publish the output file.',
  ANNOTATION_CLEANUP_INCOMPLETE: 'Output published; private staging cleanup incomplete.',
  ANNOTATION_STAGING_CLEANUP_INCOMPLETE: 'Output not published; private staging cleanup incomplete.',
};

function fail(code) {
  throw Object.assign(new Error(messages[code]), { code });
}

const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const SPACE = /[ \t\r\n]*/y;
const STRING_SPECIAL = /["\\\x00-\x1f]/g;
const ESCAPE = /\\(?:["\\/bfnrt]|u[\da-fA-F]{4})/y;
const NUMBER = /(-?)(0|[1-9]\d*)(?:\.(\d+))?(?:[eE]([+-]?)0*(\d+))?/y;
const LITERAL = /true|false|null/y;
const NONFINITE = /-?Infinity|NaN/y;
const INTEGER_DIGITS = 4300; // Default Python 3.12 decimal integer conversion ceiling.
const DECIMAL_MAX = 999999999999999999n;
const DECIMAL_MIN = -1999999999999999997n;

function supportedNumber([, , whole, fraction, sign, power]) {
  if (fraction === undefined && power === undefined) return whole.length <= INTEGER_DIGITS;
  if (!power || power.length < 18) return true;
  if (power.length > 19) return false;
  // Python's 64-bit Decimal checks the coefficient exponent AND the adjusted exponent.
  const frac = fraction ?? '';
  const exponent = BigInt((sign || '+') + power) - BigInt(frac.length);
  const digits = whole + frac;
  const first = digits.search(/[1-9]/);
  const adjustment = first < 0 ? 0 : digits.length - first - 1;
  return exponent >= DECIMAL_MIN && exponent + BigInt(adjustment) <= DECIMAL_MAX;
}

// Each character of the Latin-1 syntax view corresponds to exactly one original
// byte. UTF-8 is validated separately and only selected strings/keys are decoded.
// Thus body data is never parsed as a second document or reserialized.
class JsonCursor {
  depth = 0;
  constructor(bytes, isMap) {
    this.bytes = bytes;
    this.isMap = isMap;
    if (!isUtf8(bytes)) this.reject('HAR_INVALID_UTF8');
    this.text = bytes.toString('latin1');
    this.pos = !isMap && this.text.startsWith('\xef\xbb\xbf') ? 3 : 0;
    this.space();
  }

  reject(code = 'HAR_INVALID_JSON') { fail(this.isMap ? MAP_INVALID : code); }
  get next() { return this.text[this.pos]; }
  match(regex) {
    regex.lastIndex = this.pos;
    const match = regex.exec(this.text);
    if (match) this.pos = regex.lastIndex;
    return match;
  }
  space() { this.match(SPACE); }
  take(symbol) {
    if (this.next !== symbol) this.reject();
    this.pos++;
    this.space();
  }
  end() {
    this.space();
    if (this.pos !== this.text.length) this.reject();
  }

  string(retain) {
    const start = this.pos++;
    if (this.text[start] !== '"') this.reject();
    while (true) {
      STRING_SPECIAL.lastIndex = this.pos;
      const special = STRING_SPECIAL.exec(this.text);
      if (!special) this.reject();
      this.pos = special.index;
      if (special[0] === '"') break;
      if (!this.match(ESCAPE)) this.reject();
    }
    this.pos++;
    if (retain) return JSON.parse(this.bytes.toString('utf8', start, this.pos));
  }

  *slots(opening, closing) {
    if (++this.depth > MAX_DEPTH) this.reject();
    this.take(opening);
    if (this.next !== closing) {
      for (let index = 0; ; index++) {
        yield index;
        this.space();
        if (this.next === closing) break;
        this.take(',');
      }
    }
    this.pos++; // Leave position immediately beyond the value, before whitespace.
    this.depth--;
  }

  *members() {
    const keys = new Set();
    for (const _ of this.slots('{', '}')) {
      const key = this.string(true);
      if (keys.has(key)) this.reject('HAR_DUPLICATE_KEY');
      keys.add(key);
      this.space();
      this.take(':');
      yield key;
    }
  }

  object(retain) {
    const result = retain ? Object.create(null) : undefined;
    for (const key of this.members()) {
      const value = this.value(retain);
      if (retain) result[key] = value;
    }
    return result;
  }

  array(retain) {
    const result = retain ? [] : undefined;
    for (const _ of this.slots('[', ']')) {
      const value = this.value(retain);
      if (retain) result.push(value);
    }
    return result;
  }

  value(retain = false) {
    switch (this.next) {
      case '{': return this.object(retain);
      case '[': return this.array(retain);
      case '"': return this.string(retain);
      default: return this.atom(retain);
    }
  }

  atom(retain) {
    const literal = this.match(LITERAL);
    if (literal) return retain ? JSON.parse(literal[0]) : undefined;
    if (this.match(NONFINITE)) this.reject('HAR_NONFINITE_NUMBER');
    const number = this.match(NUMBER);
    if (!number || !supportedNumber(number)) this.reject();
    return retain ? new NumericToken(number[0]) : undefined;
  }
}

class NumericToken {
  constructor(text) { this.text = text; }
}

function exactKeys(value, keys) {
  return value !== null && typeof value === 'object' && Object.getPrototypeOf(value) === null &&
    Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}

function validLabel(label) {
  // Unlike JS trim(), Python strip() does NOT strip FEFF. Its additional
  // whitespace characters U+001C..001F are already disallowed control codes.
  return typeof label === 'string' && label.length <= 2 * MAX_LABEL && [...label].length <= MAX_LABEL &&
    /[^\p{White_Space}]/u.test(label) && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(label);
}

function assignRow(assignments, labels, row) {
  if (!exactKeys(row, ['label', 'entries']) || !validLabel(row.label) || labels.has(row.label) ||
      !Array.isArray(row.entries) || !row.entries.length) fail(MAP_INVALID);
  labels.add(row.label);
  for (const index of row.entries) {
    if (!(index instanceof NumericToken) || !/^(?:\d+|-0)$/.test(index.text)) fail(MAP_INVALID);
    const key = index.text === '-0' ? '0' : index.text;
    if (assignments.has(key)) fail(MAP_INVALID);
    assignments.set(key, row.label);
  }
}

function readMap(bytes, hash) {
  const cursor = new JsonCursor(bytes, true);
  const doc = cursor.value(true);
  cursor.end();
  if (!exactKeys(doc, ['schema_version', 'capture_sha256', 'steps']) || doc.schema_version !== '1.0') fail(MAP_INVALID);
  if (doc.capture_sha256 !== hash) fail('ANNOTATION_STALE');
  if (!Array.isArray(doc.steps) || !doc.steps.length || doc.steps.length > MAX_STEPS) fail(MAP_INVALID);
  const assignments = new Map(), labels = new Set();
  for (const row of doc.steps) assignRow(assignments, labels, row);
  return { assignments, step_count: labels.size };
}

// All offsets refer to original bytes. Defer assignment errors until the entire
// HAR (including all unassigned entries and trailing extensions) is validated.
class Edits {
  total = 0;
  seen = 0;
  ranges = [];
  problems = new Map();
  constructor(raw, assignments) {
    this.raw = raw;
    this.size = raw.length;
    this.assignments = assignments;
  }

  entry(cursor, i) {
    if (++this.total > MAX_ENTRIES) fail('HAR_ENTRY_LIMIT');
    const index = String(i);
    if (!this.assignments.has(index)) return cursor.value();
    this.seen++;
    if (cursor.next !== '{') {
      this.problems.set(index, 'ANNOTATION_ENTRY_INVALID');
      return cursor.value();
    }
    this.object(cursor, index, this.assignments.get(index));
  }

  object(cursor, index, label) {
    const insertion = cursor.pos + 1;
    let hasKeys = false, hasComment = false;
    for (const key of cursor.members()) {
      hasKeys = true;
      if (key !== 'comment') cursor.value();
      else {
        hasComment = true;
        this.comment(cursor, index, label);
      }
    }
    if (!hasComment) this.add(insertion, insertion, `"comment":${JSON.stringify(label)}${hasKeys ? ',' : ''}`);
  }

  comment(cursor, index, label) {
    const left = cursor.pos;
    const value = cursor.next === '"' ? cursor.string(true) : cursor.value();
    if (value === label) return;
    if (value !== '') this.problems.set(index, 'ANNOTATION_COMMENT_CONFLICT');
    else this.add(left, cursor.pos, JSON.stringify(label));
  }

  add(left, right, value) {
    this.size += Buffer.byteLength(value) - (right - left);
    if (this.size <= MAX_CAPTURE) this.ranges.push({ left, right, value });
  }

  render() {
    if (this.assignments.size !== this.seen) fail('ANNOTATION_INDEX_INVALID');
    if (this.problems.size) {
      for (const key of this.assignments.keys()) if (this.problems.has(key)) fail(this.problems.get(key));
    }
    if (this.size > MAX_CAPTURE) fail('ANNOTATION_LIMIT');
    if (!this.ranges.length) return this.raw;
    const bytes = Buffer.allocUnsafe(this.size);
    let offset = 0, last = 0;
    for (const { left, right, value } of this.ranges) {
      offset += this.raw.copy(bytes, offset, last, left);
      offset += bytes.write(value, offset);
      last = right;
    }
    this.raw.copy(bytes, offset, last);
    return bytes;
  }
}

function entries(cursor, edits) {
  for (const i of cursor.slots('[', ']')) edits.entry(cursor, i);
  return true;
}

function member(cursor, wanted, type, visit) {
  if (cursor.next !== '{') { cursor.value(); return false; }
  let found = false;
  for (const key of cursor.members()) {
    if (key === wanted && cursor.next === type) found = visit();
    else cursor.value();
  }
  return found;
}

function inspectHar(raw, assignments) {
  const cursor = new JsonCursor(raw, false);
  const edits = new Edits(raw, assignments);
  const found = member(cursor, 'log', '{', () => member(cursor, 'entries', '[', () => entries(cursor, edits)));
  cursor.end();
  if (!found) fail('HAR_INVALID_STRUCTURE');
  return edits;
}

function checkRawBuffer(rawBytes) {
  if (!Buffer.isBuffer(rawBytes)) fail('HAR_INVALID_JSON');
  if (rawBytes.length > MAX_CAPTURE) fail('INPUT_TOO_LARGE');
}

/** Validate a whole private capture without assigning comments; return its original entry count. */
export function validateHarBytes(rawBytes) {
  checkRawBuffer(rawBytes);
  return inspectHar(rawBytes, new Map()).total;
}

/** Render from private Buffers without I/O. Only assigned comment bytes can change. */
export function renderAnnotation(rawBytes, mapBytes) {
  checkRawBuffer(rawBytes);
  if (!Buffer.isBuffer(mapBytes)) fail(MAP_INVALID);
  if (mapBytes.length > MiB) fail('INPUT_TOO_LARGE');
  const capture_sha256 = digest(rawBytes);
  const { assignments, step_count } = readMap(mapBytes, capture_sha256);
  const edits = inspectHar(rawBytes, assignments);
  const bytes = edits.render();
  return { bytes, capture_sha256, steps_sha256: digest(mapBytes), output_sha256: digest(bytes),
    entry_count: edits.total, step_count, assigned_count: assignments.size, changed_count: edits.ranges.length };
}

async function writeStage(file, bytes) {
  try {
    await file.writeFile(bytes);
    await file.sync();
  } finally { await file.close(); }
}

/** Publish in a trusted local directory. link(), not an existence check, claims the destination. */
export async function publishAnnotation(outputPath, bytes) {
  if (typeof outputPath !== 'string' || !Buffer.isBuffer(bytes)) fail('ANNOTATION_WRITE_FAILED');
  if (bytes.length > MAX_CAPTURE) fail('ANNOTATION_LIMIT');
  let stage, owned = false, published = false;
  try {
    // Replace only the basename: normalizing a symlink ancestor followed by ".."
    // could put staging data in an unrelated directory or on another filesystem.
    stage = format({ ...parse(outputPath), base: `.annotation-${randomUUID()}` });
    const file = await open(stage, 'wx', 0o600);
    owned = true;
    await writeStage(file, bytes);
    await link(stage, outputPath);
    published = true;
  } catch (error) {
    fail(owned && error.code === 'EEXIST' ? 'ANNOTATION_DESTINATION_EXISTS' : 'ANNOTATION_WRITE_FAILED');
  } finally {
    if (owned) await unlink(stage).catch(() =>
      fail(published ? 'ANNOTATION_CLEANUP_INCOMPLETE' : 'ANNOTATION_STAGING_CLEANUP_INCOMPLETE'));
  }
}
