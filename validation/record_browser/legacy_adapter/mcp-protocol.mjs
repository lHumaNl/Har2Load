// Historical validation adapter; not part of the recorder CLI.
// Only an explicitly reviewed subset of the pinned upstream schemas crosses stdio.
const FIELDS = new Map(Object.entries({
  browser_navigate: ['url'],
  browser_navigate_back: [],
  browser_snapshot: ['target', 'depth', 'boxes'],
  browser_click: ['element', 'target', 'doubleClick', 'button', 'modifiers'],
  browser_hover: ['element', 'target'],
  browser_type: ['element', 'target', 'text', 'submit', 'slowly'],
  browser_select_option: ['element', 'target', 'values'],
  browser_handle_dialog: ['accept', 'promptText'],
  browser_press_key: ['key'],
  browser_tabs: ['action', 'index'],
  browser_take_screenshot: ['type', 'fullPage', 'scale'],
  browser_mouse_click_xy: ['x', 'y', 'button', 'clickCount', 'delay'],
  browser_mouse_move_xy: ['x', 'y'],
  browser_mouse_drag_xy: ['startX', 'startY', 'endX', 'endY'],
  browser_mouse_down: ['button'],
  browser_mouse_up: ['button'],
  browser_mouse_wheel: ['deltaX', 'deltaY'],
}));

const SESSION = { type: 'string', description: 'Private token returned by this capture_start.' };
const SAFE_KEYS = ['Enter', 'Tab', 'Escape', 'Backspace', 'Delete', 'Space', 'Home', 'End',
  'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'PageUp', 'PageDown'];
const TARGET = '^(f[0-9]+)?e[0-9]+$';
const LABEL_LENGTH = 256;
const MAX_ARGUMENT_BYTES = 64 * 1024;
const MAX_ARRAY_ITEMS = 256;
const MAX_RESULT_BYTES = 8 * 1024 * 1024;
const MAX_RESULT_PARTS = 16;
const SERVER_INFO = { name: 'har2load-record', version: '1.0.0' };

function schema(properties, required = Object.keys(properties)) {
  return { type: 'object', properties, required, additionalProperties: false };
}

function capture(name, description, properties) {
  return { name, description, inputSchema: schema(properties) };
}

const CAPTURE_TOOLS = [
  capture('capture_start', 'Start one private capture without navigating. Keep the token private.', {}),
  capture('capture_step', 'Open the next non-sensitive named step before its UI actions.',
    { session: SESSION, label: { type: 'string', minLength: 1, maxLength: LABEL_LENGTH } }),
  capture('capture_finish', 'Finish recording and return the private directory and summary.', { session: SESSION }),
  capture('capture_abort', 'Abort recording and preserve incomplete evidence.', { session: SESSION }),
];

export class CaptureError extends Error {
  constructor(code, directory) {
    super(code);
    this.directory = directory;
  }
}

function requireArgument(condition) {
  if (!condition) throw new CaptureError('INVALID_ARGUMENTS');
}

function boundedProperty(key, original) {
  if (key === 'target') return { ...original, description: 'Exact reference from this page snapshot.', pattern: TARGET };
  if (key === 'key') return { ...original, enum: SAFE_KEYS };
  if (key === 'action') return { ...original, enum: ['list', 'select'] };
  if (key === 'index') return { type: 'integer', minimum: 0 };
  if (key === 'depth') return { ...original, type: 'integer', minimum: 1, maximum: 100 };
  if (key === 'clickCount') return { ...original, type: 'integer', minimum: 1, maximum: 3 };
  if (key === 'delay') return { ...original, type: 'integer', minimum: 0, maximum: 1000 };
  if (key === 'fullPage') return { ...original, enum: [false], description: 'Viewport screenshots only.' };
  if (key === 'scale') return { ...original, enum: ['css'] };
  return original;
}

function uiTool({ name, description, inputSchema }) {
  const properties = { session: SESSION };
  for (const key of FIELDS.get(name)) {
    if (!Object.hasOwn(inputSchema.properties, key)) throw new Error('Unsupported Playwright MCP schema.');
    properties[key] = boundedProperty(key, inputSchema.properties[key]);
  }
  const required = (inputSchema.required ?? []).filter(key => !Object.hasOwn(properties[key] ?? {}, 'default'));
  if (required.some(key => !Object.hasOwn(properties, key))) throw new Error('Unsupported Playwright MCP schema.');
  if (name === 'browser_tabs') description = 'List existing tabs, or select an existing tab by index.';
  return { name, description, inputSchema: schema(properties, ['session', ...required]) };
}

export function catalog(upstream) {
  const tools = upstream.filter(({ name }) => FIELDS.has(name)).map(uiTool);
  if (new Set(tools.map(t => t.name)).size !== FIELDS.size) throw new Error('Incomplete Playwright MCP catalog.');
  return new Map([...CAPTURE_TOOLS, ...tools].map(tool => [tool.name, tool]));
}

function validValue(spec, value) {
  if (spec.enum && !spec.enum.includes(value)) return false;
  if (spec.type === 'array') return Array.isArray(value) && value.every(item => validValue(spec.items, item));
  if (spec.type === 'boolean') return typeof value === 'boolean';
  if (spec.type === 'number' || spec.type === 'integer') {
    return Number.isFinite(value) && (spec.type !== 'integer' || Number.isInteger(value))
      && value >= (spec.minimum ?? -Infinity) && value <= (spec.maximum ?? Infinity);
  }
  return spec.type === 'string' && typeof value === 'string' && (!spec.pattern || new RegExp(spec.pattern).test(value));
}

function validUrl(text) {
  if (!/^https?:\/\//i.test(text) || /[\s\\\p{Cc}]/u.test(text) || !URL.canParse(text)) return false;
  const url = new URL(text);
  return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password;
}

function scalarBytes(value) {
  requireArgument(['string', 'number', 'boolean'].includes(typeof value));
  if (typeof value === 'string') requireArgument(value.length <= MAX_ARGUMENT_BYTES);
  return Buffer.byteLength(JSON.stringify(value));
}

function argumentBytes(value) {
  if (!Array.isArray(value)) return scalarBytes(value);
  requireArgument(value.length <= MAX_ARRAY_ITEMS);
  let bytes = 2;
  for (const item of value) {
    bytes += scalarBytes(item) + 1;
    requireArgument(bytes <= MAX_ARGUMENT_BYTES);
  }
  return bytes;
}

export function validateArgs(tool, args) {
  requireArgument(args && typeof args === 'object' && !Array.isArray(args));
  const { properties, required } = tool.inputSchema;
  requireArgument(required.every(key => Object.hasOwn(args, key)));
  let bytes = 2;
  for (const key in args) {
    requireArgument(Object.hasOwn(args, key) && Object.hasOwn(properties, key));
    bytes += key.length + 4 + argumentBytes(args[key]);
    requireArgument(bytes <= MAX_ARGUMENT_BYTES && validValue(properties[key], args[key]));
  }
  if ('url' in args) requireArgument(validUrl(args.url));
  if ('label' in args) requireArgument(args.label.trim() && [...args.label].length <= LABEL_LENGTH
    && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(args.label));
  if (tool.name === 'browser_tabs') requireArgument((args.action === 'select') === ('index' in args));
}

function resultPart(part) {
  if (part?.type === 'text' && typeof part.text === 'string') return { type: 'text', text: part.text };
  if (part?.type === 'image' && typeof part.data === 'string' &&
      ['image/png', 'image/jpeg', 'image/webp'].includes(part.mimeType)) {
    return { type: 'image', data: part.data, mimeType: part.mimeType };
  }
  throw new CaptureError('UI_INVALID_RESULT');
}

export function boundedResult(response) {
  if (response?.isError) throw new CaptureError('UI_ACTION_FAILED');
  if (!Array.isArray(response?.content) || !response.content.length) throw new CaptureError('UI_INVALID_RESULT');
  if (response.content.length > MAX_RESULT_PARTS) throw new CaptureError('UI_RESULT_TOO_LARGE');
  const content = [];
  let bytes = 0;
  for (const raw of response.content) {
    const part = resultPart(raw);
    const value = part.text ?? part.data;
    if (value.length > MAX_RESULT_BYTES || (bytes += Buffer.byteLength(value)) > MAX_RESULT_BYTES)
      throw new CaptureError('UI_RESULT_TOO_LARGE');
    content.push(part);
  }
  return { content };
}

export function result(data, error = false) {
  return { content: [{ type: 'text', text: JSON.stringify(data) }], structuredContent: data, isError: error };
}

function upstreamConfig(outputDir) {
  // 0.0.86's console filter compares level indexes: an unlisted level suppresses ALL file log entries.
  return { browser: { isolated: false }, capabilities: ['core', 'vision'], webmcp: false,
    saveSession: false, codegen: 'none', console: { level: 'off' }, timeouts: { idle: 0 },
    ignoreRoots: true, allowUnrestrictedFileAccess: false, imageResponses: 'only', outputDir };
}

export async function connectUpstream(sdk, runtime, getter, outputDir) {
  const pair = sdk.InMemoryTransport.createLinkedPair();
  const server = await runtime.createConnection(upstreamConfig(outputDir), getter);
  const client = new sdk.Client(SERVER_INFO);
  try {
    await server.connect(pair[0]);
    await client.connect(pair[1]);
    return client;
  } catch (error) {
    await Promise.allSettled([server.close(), client.close()]);
    throw error;
  }
}

export async function discover(sdk, runtime) {
  const neverBind = async () => { throw new CaptureError('NO_ACTIVE_SESSION'); };
  const client = await connectUpstream(sdk, runtime, neverBind);
  try {
    return catalog((await client.listTools()).tools);
  } finally {
    await client.close();
  }
}

export function frontServer(sdk, adapter) {
  const server = new sdk.Server(SERVER_INFO, { capabilities: { tools: {} } });
  server.setRequestHandler(sdk.ListToolsRequestSchema, () => ({ tools: adapter.list() }));
  server.setRequestHandler(sdk.CallToolRequestSchema, ({ params }, extra) =>
    adapter.call(params.name, params.arguments ?? {}, extra.signal));
  server.onclose = () => { void adapter.close().catch(() => { process.exitCode = 1; }); };
  return server;
}
