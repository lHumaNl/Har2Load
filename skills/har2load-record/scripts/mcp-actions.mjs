// Only this generator runs on the CLI side. The caller establishes ownership,
// privacy and nonexistence of the export path; the VM never inspects the filesystem.
const contextId = /^ctx_[0-9a-f]{32}$/;
const recordingId = /^rec_[0-9a-f]{32}$/;
const operationNonce = /^[0-9a-f]{32}$/;
const nativeFilename = /^(?:raw|native-[0-9a-f]{32})\.har$/;
const maxPathLength = 4096;
const device = /^(?:con|prn|aux|nul|conin\$|conout\$|clock\$|(?:com|lpt)[0-9¹²³]) *(?:\.|$)/i;
const check = ok => { if (!ok) throw new Error('INVALID_MCP_ACTION'); };
const matches = (value, pattern, size) =>
  typeof value === 'string' && value.length === size && pattern.test(value);

function localRawFile(raw) {
  if (typeof raw !== 'string' || raw.length > maxPathLength || /[\p{Cc}\p{Cs}]/u.test(raw)) return false;
  const drive = /^[a-z]:[\\/]/i.test(raw);
  if (!drive && (!raw.startsWith('/') || raw.includes('\\'))) return false;
  const parts = raw.slice(drive ? 3 : 1).split(drive ? /[\\/]/ : '/');
  if (parts.length < 2 || !nativeFilename.test(parts.at(-1))) return false;
  return parts.every(part => part && part !== '.' && part !== '..' &&
    (!drive || (!/[<>:"|?*]|[. ]$/.test(part) && !device.test(part))));
}

export function renderMcpAction({ op, context, id, raw, nonce }) {
  check(['start', 'step', 'stop', 'abort'].includes(op));
  check(matches(context, contextId, 36) && matches(id, recordingId, 36) && matches(nonce, operationNonce, 32));
  check(op === 'start' ? localRawFile(raw) : raw === undefined);
  const data = JSON.stringify({ op, context, id, nonce, raw });
  return `async page => {
    try {
      const ctx = page.context(), key = Symbol.for('har2load.record.mcp.v1');
      if (!Object.hasOwn(ctx, key)) throw new Error();
      return await ctx[key].action(page, ${data});
    } catch { throw new Error('CAPTURE_UNAVAILABLE'); }
  }`;
}
