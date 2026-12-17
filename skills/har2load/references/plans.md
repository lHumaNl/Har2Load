# Editable offline plans

Use the installed `har2load` path. These recipes are alternatives to ad hoc
scripts, not permission to change inputs or run a target. All new file and
directory paths below are relative to the **working directory**. Use a private
directory outside the workspace and bundle. Only your editable drafts may
be revised in place; CLI outputs must be new paths. Read-only review forbids
file exports. Commands below omit unrelated steps, not approval gates.

## Keep the transcript private

Tool stdout, stderr, retained output and command arguments are not private
artifact storage. Do not send full rows, headers, URLs, literal values,
credential-bearing plans or XML to these channels. Never use a line search
on generated JMX: even a search for the name of a controller may print the
entire document. Truncating a preview is not redaction.

Use field selectors that **only** return counts, known status codes or
booleans. For instance, read `xml_counts` and `audit.counts` from a private
`verify delivery --output` file. For defaults, compare the parsed values
against authorized inputs locally without displaying either side. Use
`copy_form` rather than putting credentials in a command. Keep diagnostics
and parser errors that might quote source bytes in private files too.
Do not treat populated test credentials as a release failure. Follow
the owner's local handling policy. Do not edit or delete logs implicitly.

## Inventory and explicit selection

```text
har2load inventory annotated.har --output inventory.json --draft choices.json
```

Read `categories`, `routes` and `entries` in the private inventory. Each
entry has an original zero-based index, step comment, origin/path without
query values, method, status, resource and body metadata, redirect/cookie
signals and repetition count. Route groups include ranges ready to review.
Keys, comments and paths may be sensitive. This is not an exclusion policy.
If selection is needed, edit `choices.json` keeping its pins. Replace the
unfinished rules; e.g. for a reviewed ten-entry source:

```json
{
  "schema_version":"1.0", "index_base":0, "source_sha256":"KEEP_GENERATED_PIN",
  "entry_count":10,
  "default":{"action":"exclude","reason":"reviewedAssets"},
  "rules":[{"action":"keep","reason":"scenario","indices":[0,1,[4,7],9]}]
}
```

Intervals are inclusive. No overlap, implicit default, inference from MIME,
or partial range coverage. Omit `default` to require explicit coverage.
Use identifiers for reasons. Check cookie and redirect leads, confirm decisions.

```text
har2load select plan annotated.har --plan choices.json --output selection-plan.json
har2load select har annotated.har --plan selection-plan.json --check
har2load select har annotated.har --plan selection-plan.json --output selected
```

`select plan --check` is also available instead of `--output`. The compiled
plan uses the ordinary strict range schema. If no selection is needed, skip
both commands. Follow [HTTP/1 checks](cli.md#http-compatibility-before-import)
and [comment verification](cli.md#accept-a-commented-saz). Import the final
bytes once, then switch to **final HAR indices**, never original positions.

## Read complete evidence

Prefer one file per needed section instead of shell loops. The stdout summary
includes the file hash. `inspect` puts a parsed JSON value or a complete text
view in `content`, not a JSON fragment to concatenate. `--index` replaces
`--exchange` at a pinned revision. For example:

```text
har2load inspect --workspace ws --revision 1 --section conflicts --output conflicts.json
har2load inspect --workspace ws --revision 1 --section field-map --output fields.json
har2load inspect --workspace ws --revision 1 --section candidates --output candidates.json
har2load inspect-json --workspace ws --revision 1 --index 0 --side response --pointer /items --output items.json
```

`field-map` sketches declared, selected JSON bodies. It shows keys, types,
counts and local aliases for matching scalar tokens, up to 40 keys, three
array examples and six levels. `partial` or a body `view` error is a gap;
check conflicts first. An alias is a lead within this view only, not a
stable key or a reason to bind. No implicit inner decoding. Inspect a
specific field or declared source for full evidence. `summary`, `validate`,
`audit bindings`, `inspect-json` and `inspect` also accept `--output FILE`
with `--revision`. Do not mix with `--offset` or `--limit`. Size limit
32 MiB; narrow a large view. Complete means every row of the bounded view,
not an exhaustive analyzer. Keep secrets out of the transcript.

## Focused analysis

Use the actual pinned revision and final HAR indices. Omit `--output` for
read-only work. Output paths must be new; full results remain private.

```text
har2load inspect-array --workspace ws --revision 2 --index 5 --pointer /content --output profile.json
har2load suggest loops --workspace ws --revision 2 --output proposals.json
har2load suggest loops --workspace ws --revision 2 --index 5 --pointer /content
har2load review issues --workspace ws --revision 2
har2load jmx structure generated/jmeter/scenario.jmx --output structure.json
har2load review issues --workspace ws --revision 4 --bundle generated --source annotated.har --selection selected --before-http1 selected/selected.har --output issues.json
```

1. `inspect-array` profiles one selected response array, including missing
   and null row indices, scalar types, distinct counts, duplicates and later
   matches. Omit `--pointer` for a root array. `recorded_presence:required`
   means present on **every recorded row**, even if null. It says nothing
   about future responses. In the file join `fields[].scalar_groups` to
   `matches` by local `group_id`; check `ambiguous`, `temporal_status`
   and `coverage`. Matches cover selected JSON leaves, query and form
   values, not embedded JSON, paths or headers. The stdout preview may
   truncate field or index lists independently of scan limits.
2. `suggest loops` checks simple response paths and adjacent JSON POSTs.
   Run after selecting representations and **before** binding the repeated
   requests. Review the compact `preview`, `partial`, `skipped` and
   `limit_reached` fields. The file's `candidates[].proposal` contains
   editable `layout.row_loops` items. Choose non-overlapping proposals,
   confirm intent and eligibility, rename them and check the whole plan.
   Ambiguous source columns and constant-only matches are not sufficient.
   No candidate is applied. No result is not proof of absence.
3. `review issues` returns only problem coordinates and counts. Check
   mismatches, unverified extractions, timing, unresolved conflicts, HTTP
   errors, body gaps versus contradictory sizes, and generation diagnostics
   (with a verified bundle). Non-extracted inputs are counted separately.
   `import_index` is zero-based; `source_index` requires verified provenance.
   The preview stops at 32 findings; the file contains the full table.
   Counts refer to findings, not distinct requests. A successful command
   means the analysis ran, not that every finding is acceptable.
4. `jmx structure` inspects the actual local JMX. Optionally require
   `--donor-sha256 DIGEST`. Read the private `nodes` tree via `parent_id`,
   `module_routes`, `udv_panels`, `counters`, `extractors`, `definitions`,
   `references` and `issues`. Check `xml_counts.HTTPSamplerProxy` for HTTP
   only; `physical_samplers` also includes Debug Samplers. Links are lexical
   candidates, not proof of scope, order or live availability. No script
   or plugin is executed. Do not display the XML or UDV values.

## Author a revision

```text
har2load author init --workspace ws --revision 1 --output author.json
```

Keep the generated schema, index base, base revision, capture and model
digests. Fill `author`, `rationale`, `evidence` and desired changes. Save
progress in `notes` and in the stage note, not in generated records.
Example **fields to edit** in a generated draft (not a standalone file):

```json
{
  "author":"offline-engineer",
  "rationale":"Use the issued order ID and preserve the original save template",
  "evidence":[{"exchange":1,"location":"/response/content"},
              {"exchange":2,"location":"/request/postData"}],
  "resolve_json_text":[2],
  "resolve":[],
  "layout":{"uc_id":"UC2","name":"EditOrder",
    "auth":[{"name":"SignIn","end":0}],
    "steps":[{"name":"OpenOrder","end":1},{"name":"SaveOrder","end":2}]},
  "variables":[
    {"name":"orderId","from":{"exchange":1,"json_path":"$.order.id"},
     "to":[{"exchange":2,"pointer":"/settings","inner_pointer":"/0/id"}]}
  ]
}
```

- Evidence: 1–32 real exchange/entry-relative pointer pairs. Fields other
  than the pins and author, rationale, evidence are optional. A plan is an
  **upsert delta**; omitting an old variable does not delete it.
- `resolve_json_text` accepts indices and inclusive `[start,end]` ranges
  from the reviewed `author init` candidates (strict JSON text paired with
  empty params, still unresolved). No automatic choice. Other individual
  decisions go in `resolve`, e.g. `{"exchange":1,"location":"/response/content/mimeType","representation":"header","header_index":5}`.
  Supply a verified zero-based `header_index` only for `header`. If the
  conflicts hide body evidence, prepare and apply just the resolutions first,
  then start a new pinned draft and inspect `field-map` at that revision.
- `layout` explicitly requests the layout upgrade if needed. Use English
  identifiers. `auth` may be empty; its steps create `TF_Auth` and SCs.
  Each `end` is an inclusive **final** index; start at zero and partition
  every request in order. A business step may add `"controller":"TC"` (SC
  default) or `substeps` with the same absolute end convention. The short
  business alias and full TF/TC display titles are automatic. Optional
  `group_names` renames every imported group in order, not layout steps.
- Each variable has `name` (up to 60 identifier characters), `from`,
  optional `to`, `type` (default `string`), `purpose`, `sensitive` (default
  true). Iteration scope. `var_<name>` and `ext_<name>` are model IDs.
  Use the full `var_` ID in selector dependencies. Supported `from` forms:
  - `{"exchange":1,"json_path":"$.order.id"}` for a definite scalar.
  - `{"exchange":1,"header":"Location"}` or `{"exchange":1,"boundary":{"left":"id=","right":"&"}}`
    for an explicit first occurrence. Verify earlier equal-looking fields.
  - `{"exchange":1,"selector":{"dialect":"json_chain_v1","path":"$.items","where":[{"field":"active","op":"==","value":true}],"document":true},"cardinality":"random_one"}`
    for one document. Full [selectors](model.md#native-extractor-chains)
    also accept `cardinality`, `occurrence`, `allow_empty` beside `selector`.
  - `{"input":"ACCOUNT","copy_form":{"exchange":0,"index":1}}` to copy a
    specifically authorized nonempty field to a private initial input
    without printing it. Bind its uses explicitly. Alternatively use
    `{"input":"TENANT","initial_value":"example"}`. Confirm field ownership.
- `to` accepts exact destinations, one index or a list of indices sharing
  that location. Examples: `{"exchange":[2,4,8],"pointer":"/order/id"}`,
  `{"exchange":0,"area":"request_form","index":1}`,
  `{"exchange":2,"area":"request_query","index":0,"url_encoding":"unreserved_v1"}`.
  No inferred positions, ranges, global text replacement or invented fields.
  Use normal [typed changesets](model.md) for other lifecycles, removals,
  nonstandard geometry and explicitly authorized code.

```text
har2load author check author.json --workspace ws --report preview.json
har2load author prepare author.json --workspace ws --plan-sha256 CHECK_DIGEST --output proposed
har2load changes validate proposed/change-001.json --workspace ws
har2load changes apply proposed/change-001.json --workspace ws
```

`check` without `--report` writes nothing. Check `jmeter_preview`, diagnostics,
audit and proposed model. For unsupported native encodings inspect the private
diagnostic's `exchange`, `destination`, `variable_id` and `hint` before
changing a producer. Preview uses editable arguments and default services,
not arbitrary generation flags. A valid proposal can still be blocked for a
target. Correct any issue before applying. `CHECK_DIGEST` is `plan_sha256`,
not the report digest. After **any** edit rerun check and use a new report.
`prepare` does not apply. Review `manifest.json` and the numbered changes;
validate and apply each authorized file in order against its own base. Do
not validate all changes against the first HEAD. Use the same files to
recover an interrupted batch. Recheck history, file pins and HEAD after
compact; on an unrelated revision create a fresh draft, never edit pins.

## One request per returned row

Before creating numbered variables, check whether a list response is
followed by the same ordered operation(s) per row. Confirm this is part of the
load profile, not incidental browsing. Prefer **one native Loop Controller**
over `file01`, `file02`, … and separate samplers. A
fixed subset, a random draw and a comma-joined `_ALL` string are different
requirements. Do not fold a sequence on endpoint or count alone.

Add `row_loops` **inside `layout`** in the editable author plan. Example
fragment for an array at exchange 5 and three consecutive requests:

```json
{"row_loops":[{"name":"roomPhotos","producer":5,"start":6,"end":8,
  "path":"$.content","counter":"photoCount",
  "fields":[{"name":"room","source":"roomAoid","target":"objectId"},
            {"name":"file","source":"photo","target":"fileId","optional":true}],
  "constants":{"getPreview":true}}]}
```

Coordinates refer to the final imported HAR. Keep the full interval in
the same controller with the producer, including all requests in the
step boundaries. Do not also declare the old numbered producers or
consumers. Check all rows, not just the first examples of `field-map`.

- One native Counter is the first child of the loop. Its starting value and
  increment are **1**; all-match exports start at `_1`, not `_0`. Each user
  has independent state, reset on each Thread Group iteration. This is not
  a reset on arbitrary re-entry within that iteration. `counter` is optional
  and defaults to the loop name plus `Count`. Never share a counter between
  two loops. All requests in one iteration read the same counter.
- **Required columns only:** the compiler emits `$.content[*].roomAoid`
  and `$.content[*].photo` with Match No. `-1`. The loop count is
  `${room_matchNr}`. Native lookups use `${__V(room_${photoCount})}`.
  Require both fields on every live row. No `_ALL` concatenation.
- **Optional column:** if one row lacks `photo`, independent wildcards
  can shift subsequent room/file pairs. Declare `optional:true` when the
  corresponding POST omits `fileId` but still occurs. One JSON JMESPath
  Extractor projects a complete object per row, match `-1`. The count is
  `${roomPhotos_matchNr}` and the body is `${__V(roomPhotos_${photoCount})}`.
  Do not substitute null, skip that row or use
  its neighbour's file. Confirmed nonempty IDs and omitted keys only.
- Current limits: at least 2 recorded rows, up to 1000 recorded loop
  requests total per group, simple dot path, flat JSON POST,
  1–8 string fields (at least one required, at most one optional), IDs
  of 1–256 ASCII letters/digits or `._~/-`, explicit boolean constants.
  No other bindings, extractors or code on repeated samplers. Verify the
  same endpoint, headers and scope. JSON is projected by field, not by
  original whitespace. For other cases explain the gap before unrolling.
- `author check` preflights the recorded mapping. In `verify delivery`,
  compare `row_loop_count`, physical `xml_counts.HTTPSamplerProxy` and
  logical `total`. The complete report maps each repeated exchange to its
  `row_loop.ordinal`, `request_slot` (both one-based) and `template_exchange_id`. Scalar `audit` and
  `extraction_counts` do not count these row fields. Keep the full SAZ.
  Never promise live cardinality, escaping of arbitrary IDs or native parity.

### Multiple requests per iteration

Use `requests` **instead of** the outer `fields` and `constants` for 2–8
ordered templates. For three rows, the recorded order below must be
`A1 B1 A2 B2 A3 B3`, not all A followed by all B. Endpoints may differ
between slots, but each slot must match across every row. Reusing the
same export name for the same required source shares one JSON Extractor.

```json
{"row_loops":[{"name":"roomActions","counter":"roomCount",
  "producer":1,"start":2,"end":7,"path":"$.content","requests":[
    {"fields":[{"name":"roomId","source":"id","target":"objectId"}],"constants":{}},
    {"fields":[{"name":"roomId","source":"id","target":"roomId"}],"constants":{"preview":true}}
  ]}]}
```

## Wait for completion

```text
har2load suggest polling --workspace ws --revision 2 --output polling.json
har2load suggest polling --workspace ws --revision 2 --index 1
```

After resolving representations, look for a creation response, reuse of its
ID, pauses, a change in the final response and a dependent action afterwards.
One repeated endpoint is not proof: rule out background refreshes, manual
actions and per-row requests. Never repeat the command that created the job.
For each loop show the actual status path, recorded states and
`decision_http_codes` from the private file. Ask the engineer which mean
waiting and completion, whether a distinct failure was observed or specified,
and which delay and limit to use. Do not invent `failed` or `cancelled`.
With only null → ready and HTTP 200, propose just `until`, no assertions.

The optional `--index` is the first **check**, not creation. Discovery looks
for at least two adjacent repetitions. It prefers the longest complete
span and then the smallest period. Its delay suggestion is the median of
usable positive gaps from the preceding response end to the first request
of each attempt, including the first. Inspect `uncertainty`, `partial`,
`skipped` and `limit_reached` (1,000 exchanges, 100,000 comparisons,
16 MiB text, 128 candidates, 20 preview rows). A private
`candidates[].hypothesis` may propose a changed status code or an unambiguous
known state. A null `until` or `delay_ms` is **not** an executable default.
Review all proposals; no automatic changes or inferred consent.

Example fields for an `author init` draft with creation at 0, three GET
checks at 1–3 and a result at 4. Set real author and evidence separately.
Here the first query value on each check is the ID; use the actual location
and only opt into `unreserved_v1` for verified safe tokens.

```json
{
  "layout":{"uc_id":"UC1","name":"Export","auth":[],
    "steps":[{"name":"Create","end":0},{"name":"Wait","end":3},{"name":"Result","end":4}],
    "polling_loops":[{"name":"WaitForTask","start":1,"end":3,
      "requests_per_attempt":1,"delay_ms":2000,"max_attempts":30,
      "until":{"source":"response_json","path":"$.state","operator":"equals","value":"ready"}}]},
  "variables":[{"name":"taskId","from":{"exchange":0,"json_path":"$.id"},
    "to":[{"exchange":[1,2,3],"area":"request_query","index":0,"url_encoding":"unreserved_v1"}]}]
}
```

- `until` is required. Optional `fail_when` takes priority. Use `response_json`
  with `$` or simple `$.a.b` and `equals`, `not_equals`, `in`, `gt`, `gte`,
  `lt`, `lte`, `length_gt` (array), `exists` or `not_null`. The last two
  mean non-null and omit `value`. A missing path behaves as null. Use
  `response_code` with `equals`, `not_equals` or `in` and integer codes;
  `response_text` with `contains` takes a literal nonempty substring.
  An explicitly empty response is a negative text match, unlike missing
  recorded content. Empty or malformed JSON is not JSON `null`. No
  caller regex, expression, or script. `in` takes 1–16 non-null scalars.
  Compare integer numbers only (absolute value ≤ 2^53−1); strings up to
  256 printable characters, no interpolation, and no backticks, double
  quotes or backslashes for JSON. Recorded decision text is limited to 1 MiB.
- Keep each inclusive span in one controller after a separate successful
  HTTP request. Each of up to 64 polls uses the While Controller index
  `__jm__WC_<name>__idx` starting at zero. Do not add a Reset element or
  Counter. An old `counter` field is accepted as a reserved name only.
  The generated `__jexl3` condition requires a successful preceding sample
  and index below the limit. It ignores stale status only on first entry:
  thread variables can survive a Thread Group iteration. Read live status
  via `vars.get`, never substitute a response into an expression.
  Use 1–8 fixed slots per attempt
  (default 1), e.g. A1 B1 A2 B2. Bind every recorded use, not just A1.
  At most 1,000 recorded requests per poll. Do not overlap another loop,
  attach ordinary response producers or custom code to folded requests,
  or rely on re-entering the loop in the same Thread Group iteration.
- `UDV Inputs` exposes separate settings for each named loop:
  `<name>DelayMs` (required, 1–3,600,000 ms) and
  `<name>MaxAttempts` (1–1,000, default 30 including the first attempt).
  For instance `ExportDelayMs=2000`, `ExportMaxAttempts=30` can coexist
  with `ImportDelayMs=500`, `ImportMaxAttempts=12`. Keep positive decimal
  integers without leading zeros. A Constant Timer delays the first
  slot of **every** attempt. Later slots require preceding HTTP success.
  The last response determines the decision.
- Simple `equals` with a string token (ASCII letter then up to 63 letters,
  digits, underscores or hyphens, excluding `true`, `false`, `null`), no
  `fail_when` and no strict outcome check uses one JSON Extractor. Lowercase
  the initial letter for the status variable only: `Export` produces
  `exportStatus <<< JSON Extractor`, default `ERROR_exportStatus`, and
  `vars.get('exportStatus')` in the While condition. A missing or unreadable
  live status cannot match and retries up to the limit. Typed comparisons,
  failure branches, strict checks, name collisions or a terminal token equal
  to the error marker use native decision extractors as needed.
  Success on the last attempt wins over timeout.
- No assertion by default. Timeout and `fail_when` stop the loop without
  changing a successful HTTP sample. Only if the engineer requires those
  outcomes to fail the sample use `"assert_outcome":true`. That separate
  variable assertion accepts `pending` and `complete`. Thread Group policy
  applies after exit; later steps are not automatically gated on completion.
- For a recorded `404 → 404 → 200`, **ask before allowing 404**. Only
  after confirmation add `"allowed_http_codes":[404,200]` on that loop.
  List 2–16 distinct observed codes including both 2xx and 4xx. Use
  `["2xx",404]` for all 2xx and a confirmed 404; use `["2xx","4xx"]` only
  on explicit approval of the entire class, including 401/403. Never 5xx.
  The native assertion uses Main sample only, Response Code, Ignore Status,
  Contains and Or, one row per approved code or class, on the decision
  sampler only, before any business assertion. It changes
  which codes pass, not the `until` rule. A 202 is already successful and
  needs no assertion. For a bodyless waiting response prefer a confirmed
  `response_code` condition rather than assuming an available JSON document.
- Check `polling_checks` in private author and delivery files. The recorded
  span must end at the first terminal outcome, even for one immediate
  success. If it does not, review the rule and capture completeness; do
  not invent a successful response or silently shorten the limit.
  `JMETER_POLLING_TEMPLATE_MISMATCH` means a slot or scope differs after
  native binding. Check URLs, headers, bodies and controller boundaries.
  Review `polling_loop.ordinal`, `request_slot` (one-based) and
  `template_exchange_id` against the full HAR and SAZ. `review issues`
  flags recorded failures. Inspect `polling_review_count` and `review_slots`:
  no equal extracted scalar or unequal coverage across slots requires
  manual correlation review. This does not identify which value is the
  operation ID or prove that every use is bound. `verify delivery` can verify an unsuccessful
  scenario with warnings. Structural checks are not live execution.

## Verify the pair

Run the normal pinned validation and generation checks. Export the SAZ from
the exact final HAR. For an original → selection → HTTP/1 conversion chain:

```text
har2load verify delivery --workspace ws --revision 4 --bundle generated --saz review.saz --source annotated.har --selection selected --before-http1 selected/selected.har --output verified.json
```

Use the actual final revision. Omit `--before-http1` without conversion;
omit `--selection` without selection. Pass `--capture-review` and/or
`--reconstruct-forms` only if used for the qualified archive. A file is
optional; omit `--output` in read-only mode. The check verifies the complete
native-editable JMeter bundle, exact SAZ re-export digest and nonblank HAR
comments. Check `data.status`, `warnings`, `xml_counts`, `extraction_counts`
and `audit`, even on exit 0. The private file includes all review rows,
providers, consumers, extractors and audit rows. Preserve the ordinary
comment check and business review; no live or GUI validation is implied.
