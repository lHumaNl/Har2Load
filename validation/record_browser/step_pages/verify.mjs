// For this two-page synthetic fixture only; not a substitute for CLI finish.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync, statSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { assignStepIntervals } from '../../../skills/har2load-record/scripts/finish-recording.mjs';
import { renderAnnotation } from '../../../skills/har2load-record/scripts/annotation.mjs';
import { auditBodies } from '../../../skills/har2load-record/scripts/body-audit.mjs';
import windows from '../../../skills/har2load-record/scripts/windows-project.cjs';

const published = process.argv[2] === '--published';
const [directory, first, second, stop] = process.argv.slice(published ? 3 : 2);
const dir = resolve(directory), path = name => join(dir, name);
if (process.platform === 'win32') windows.assertPath(dir, 'directory');
else assert.ok(statSync(dir).isDirectory());
const put = (name, data) => process.platform === 'win32' ? windows.writeNewFile(path(name),data) :
  writeFileSync(path(name),data,{flag:'wx',mode:0o600});
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const state = published && JSON.parse(readFileSync(path('state.json')));
const times = published ? [...state.steps.map(s=>s.at), state.closed_at] : [first,second,stop].map(Number);
assert.ok(times.length === 3 && times.every(Number.isSafeInteger) && times[0] > 0 && times[0] < times[1] && times[1] < times[2]);
const src = readFileSync(path('raw.har')), raw = JSON.parse(src), rows = raw.log.entries;
const base = new URL('.', readFileSync(published ? first : path('url.txt'),'utf8'));
const steps = [{label:'Open catalog',at:times[0]},{label:'Open details',at:times[1]}];
const expected = [['catalog','items','availability'], ['select','price','details','summary','permissions']];
const bodies = { items:'item 1', availability:'in stock', select:'selected', price:'10',
  summary:'Item 1 ready', permissions:'Can view' };
for (const name of ['catalog','details']) bodies[name] = readFileSync(new URL(`${name}.html`,import.meta.url),'utf8');
const mapping = assignStepIntervals(rows,{steps,closed_at:times[2]});
assert.equal(mapping.clock_conflict,false);
assert.equal(mapping.assigned_count,rows.length);
assert.equal(mapping.groups.length,2);
const bodyAudit = auditBodies(rows);
assert.equal(bodyAudit.status,'ok');
assert.equal(bodyAudit.gap_count,0);
const map = Buffer.from(JSON.stringify({schema_version:'1.0',capture_sha256:sha(src),steps:mapping.groups})+'\n');
const rendered = renderAnnotation(src,map);
const annotated = JSON.parse(rendered.bytes);
let lateEnd;
for (const [i,group] of mapping.groups.entries()) {
  const names = [];
  for (const index of group.entries) {
    const r = rows[index], name = r.request.url.slice(base.href.length);
    assert.equal(r.request.url,new URL(name,base).href);
    assert.equal(r.request.method,name==='select'?'POST':'GET');
    assert.equal(r.response.status,200);
    const c = r.response.content;
    assert.equal(Buffer.from(c.text,c.encoding==='base64'?'base64':'utf8').toString('utf8'),bodies[name]);
    if(name==='availability') lateEnd = Date.parse(r.startedDateTime)+r.time;
    assert.equal(r.comment,undefined);
    assert.equal(annotated.log.entries[index].comment,steps[i].label);
    delete annotated.log.entries[index].comment;
    names.push(name);
  }
  assert.deepEqual(names.sort(),[...expected[i]].sort());
}
assert.ok(lateEnd>times[1] && lateEnd<times[2]);
assert.deepEqual(annotated,raw);
if (published) {
  const m = JSON.parse(readFileSync(path('manifest.json')));
  const stage = dirname(m.paths.annotated);
  assert.equal(dirname(stage),dir);
  assert.match(basename(stage),/^\.finish-[a-zA-Z0-9]{6}$/);
  assert.deepEqual(m.paths,{raw:path('raw.har'),steps:join(stage,'steps.json'),annotated:join(stage,'annotated.har')});
  assert.deepEqual(state.steps,steps);
  assert.equal(state.mode,'mcp_native_v2');
  assert.equal(m.clock_policy,'mcp_start_stop_cli_steps_v1');
  assert.equal(m.capture_identity_policy,'project_export_at_stop_ack_v1');
  assert.equal(m.status,'recorded');
  assert.equal(m.capture_sha256,sha(src));
  assert.equal(m.request_count,8);
  assert.equal(m.assigned_count,8);
  assert.deepEqual(readFileSync(m.paths.steps),map);
  assert.deepEqual(readFileSync(m.paths.annotated),rendered.bytes);
} else {
  put('steps.json',map);
  put('annotated.har',rendered.bytes);
  assert.equal(sha(readFileSync(path('annotated.har'))),rendered.output_sha256);
}
assert.deepEqual(readFileSync(path('raw.har')),src);
const proof = {type:published ? 'live_mcp_cli_finish_verified' : 'live_mcp_step_interval_fixture',steps,stop:times[2],groups:mapping.groups,
  late_end_ms_after_second_step:Math.round(lateEnd-times[1]),body_audit:bodyAudit,
  raw_sha256:sha(src),annotated_sha256:rendered.output_sha256};
if (!published) put('proof.json',JSON.stringify(proof,null,2));
console.log(JSON.stringify(proof));
