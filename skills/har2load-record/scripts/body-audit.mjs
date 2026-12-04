// Pure post-close response-body evidence audit shared by finish and the standalone checker.
const ENTRY_LIMIT = 65_536;
const PREVIEW_LIMIT = 32;
const NO_CONTENT = new Set([204, 205, 304]);
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const nonnegative = value => Number.isFinite(value) && value >= 0;
const demand = condition => { if (!condition) throw new Error(); };

function failed(part) {
  return object(part) && ('_failureText' in part || '_error' in part || part._wasAborted === true);
}

function metadataIssue(content, bodySize) {
  if ([content.size, bodySize].some(n => n !== undefined && !(Number.isSafeInteger(n) && n >= -1))) {
    return 'invalid_size';
  }
  if ('_file' in content || '_sha1' in content) return 'external_content';
  if ('encoding' in content && content.encoding !== 'base64') return 'unknown_encoding';
  if ('text' in content && typeof content.text !== 'string') return 'invalid_text';
  return null;
}

function finished(entry) {
  const timing = entry.timings;
  return [entry.time, timing?.send, timing?.wait, timing?.receive].every(nonnegative);
}

function confirmedEmpty(entry, content) {
  const { headers = [], bodySize } = entry.response;
  // An unfinished recorder row may also have size: 0. Require corroboration,
  // not a single default, and never consult a URL or external attachment.
  return content.size === 0 && bodySize === 0 && content.encoding === undefined &&
    finished(entry) &&
    Array.isArray(headers) && headers.every(h => typeof h?.name === 'string' &&
      (h.name.toLowerCase() !== 'content-length' || (typeof h.value === 'string' && /^0+$/.test(h.value))));
}

function cacheIndicated(entry) {
  if (object(entry.cache) && Object.keys(entry.cache).length) return true;
  return [entry, entry.response].some(part => part._fromCache || part._fromDiskCache ||
    part._fromMemoryCache || part._servedFromCache || part._fromServiceWorker) || entry.response._transferSize === 0;
}

function identitySizeIssue(entry, size) {
  const { bodySize, headers = [], content } = entry.response;
  if (cacheIndicated(entry) || content.compression) return null;
  if (!Array.isArray(headers) || !headers.every(h => typeof h?.name === 'string' && typeof h.value === 'string')) {
    return 'invalid_headers';
  }
  // Content-Length describes the encoded representation, not decoded bytes.
  if (headers.some(h => /^(?:content|transfer)-encoding$/i.test(h.name) && !/^identity$/i.test(h.value.trim()))) {
    return null;
  }
  if (size === 0 && bodySize > 0) return 'size_mismatch';
  for (const header of headers) {
    if (header.name.toLowerCase() !== 'content-length') continue;
    const value = header.value.trim();
    if (!/^[0-9]+$/.test(value) || Number(value) !== size) return 'size_mismatch';
  }
  return null;
}

function embeddedIssue({ encoding, text, size, mimeType }) {
  if (encoding === 'base64') {
    // Node's decoder accepts malformed input; round-tripping also checks padding bits.
    const decoded = Buffer.from(text, 'base64');
    if (decoded.toString('base64') !== text) return 'invalid_base64';
    if (size === undefined || size < 0) return 'unknown_size';
    return size === decoded.length ? null : 'size_mismatch';
  }
  if (size === undefined || size < 0) return 'unknown_size';
  if ((size === 0) !== (text === '')) return 'size_mismatch';
  // Only compare nonempty textual byte counts with an explicit UTF-8 declaration.
  const utf8 = typeof mimeType === 'string' && /;\s*charset\s*=\s*(?:"utf-8"|utf-8)\s*(?:;|$)/i.test(mimeType);
  return utf8 && size !== Buffer.byteLength(text) ? 'size_mismatch' : null;
}

function contentIssue(entry, bodyless) {
  const { content = {}, bodySize } = entry.response;
  if (!object(content)) return 'invalid_content';
  const invalid = metadataIssue(content, bodySize);
  if (invalid) return invalid;
  if (bodyless) return content.text || content.size > 0 || bodySize > 0 ? 'bodyless_conflict' : null;
  if (content.text !== undefined) {
    return embeddedIssue(content) || identitySizeIssue(entry, content.size) ||
      (content.text === '' && !finished(entry) ? 'unconfirmed_empty' : null);
  }
  if (content.size === 0) return confirmedEmpty(entry, content) ? null : 'unconfirmed_empty';
  return 'missing_text';
}

function issue(entry) {
  if ([entry, entry?.request, entry?.response].some(failed)) return 'failed_request';
  const status = entry?.response?.status;
  if (!Number.isInteger(status) || status < 100 || status > 599) return 'unknown_status';
  const method = entry.request?.method;
  if (typeof method !== 'string' || !/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(method)) return 'unknown_method';
  return contentIssue(entry, method === 'HEAD' || status < 200 || NO_CONTENT.has(status));
}

export function auditBodies(entries) {
  const report = { entry_count: null, gap_count: null, issues: [] };
  demand(Array.isArray(entries));
  report.entry_count = entries.length;
  demand(entries.length <= ENTRY_LIMIT);
  report.gap_count = 0;
  entries.forEach((entry, index) => {
    const reason = issue(entry);
    if (!reason) return;
    report.gap_count++;
    if (report.issues.length < PREVIEW_LIMIT) report.issues.push({ index, reason });
  });
  report.status = entries.length && !report.gap_count ? 'ok' : 'review_required';
  return report;
}
