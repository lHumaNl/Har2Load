# Authoring supported correlation

Contents: [Changeset](#complete-minimal-changeset) ·
[Selectors and bindings](#selectors-types-and-bindings) · [Lifecycle](#lifecycle-and-other-sources)

Use the current workspace's IDs and chosen representations, not copied IDs or
offsets from another HAR. Inspect the model and concrete producer/consumer locations
before editing. A valid model is not a promise of generation; unsupported native
components/selectors must not be disguised as supported declarations.

## Complete minimal changeset

This example assumes revision 1, a producer JSON body with a string `token`
and a later JSON request with an existing string at `/token`. Replace
`PRODUCER_ID` and `CONSUMER_ID` with actual IDs. Choose a unique stable change ID,
real author, accurate rationale and relevant evidence; do not apply an example
unchanged to unrelated traffic. Names here have no special business semantics.

```json
{
  "schema_version": "1.0",
  "change_id": "correlate-token-001",
  "base_revision": 1,
  "author": "har2load-agent",
  "rationale": "Reuse the producer's JSON token at the confirmed consumer location",
  "evidence": [{"exchange_id": "PRODUCER_ID", "location": "/response/content/text"}],
  "operations": [
    {"op": "upsert_extractor", "extractor": {
      "id": "ext_token", "exchange_id": "PRODUCER_ID", "area": "response_body",
      "selector": {"dialect": "json_path_subset_v1", "expression": "$.token"},
      "cardinality": "exactly_one", "allow_empty": false,
      "on_failure": "mark_error_and_continue"
    }},
    {"op": "upsert_variable", "variable": {
      "id": "var_token", "name": "token", "value_type": "string",
      "source": {"kind": "extracted", "extractor_id": "ext_token"},
      "initialize": {"event": "after_response", "exchange_id": "PRODUCER_ID"},
      "scope": "iteration", "reset": "iteration_start",
      "purpose": "Reuse the producer value within this iteration", "sensitive": true
    }},
    {"op": "upsert_binding", "binding": {
      "id": "bind_token", "variable_id": "var_token", "exchange_id": "CONSUMER_ID",
      "location": {"area": "request_json", "pointer": "/token"}
    }}
  ]
}
```

An upsert replaces the whole declaration. Keep existing fields deliberately, not
through assumed partial-update behavior. All references must be valid in the final
batch. Candidate IDs are evidence references, not an implemented candidate-approval
operation: author actual variables/extractors/bindings. Do not invent `accept_candidate`.
Group renaming uses `{"op":"rename_group","group_id":"GROUP_ID","name":"Agreed label"}`;
it does not reorder requests, create a new UC container or merge workspaces.

## Evidence and representation conflicts

`evidence[].location` is an RFC 6901 pointer into **one original HAR entry**
identified by `exchange_id`. For a JSON request carried in `postData.text`,
cite `/request/postData/text`; that field is a string in the HAR.
`/request/postData/text/token` does not exist just because the string decodes
to an object with `token`. The **binding** may use `/token` in the selected
parsed JSON view. Test evidence with `inspect --exchange ID --section entry
--pointer /request/postData/text` at the pinned workspace/revision. Do not
prefix the pointer with `/log/entries/N` or substitute an analyzer/report path.

Use `resolve_representation` only for an unresolved `(exchange_id, location)`
listed by `inspect --section conflicts`. For `/request/postData/params`, compare
the recorded `text` against the ordered `params`: consider the MIME, repeated
names, encoding and the intended submission before choosing `text` or `params`.
For example, if the captured text is confirmed as the submitted form, use
`{"op":"resolve_representation","exchange_id":"ID","location":"/request/postData/params","representation":"text"}`.
The conflict location identifies the disagreement; the evidence can point
to the text that justifies the choice. This matters even without a binding:
generation must render that request too. For a MIME conflict, a `header`
selection needs the **absolute zero-based index** of the chosen `Content-Type`
in the corresponding raw headers array. Do not add blanket resolutions for
all bodies. If the alternatives imply different requests and neither is
substantiated, leave the conflict open and ask which was intended.

## Remap after reimport

HTTP/1 conversion keeps entry order, but removing pseudo-headers can move an
ordinary header within `/request/headers`. Verify the original header **name,
occurrence and meaning** before reusing a header-index binding or evidence pointer.

Keep the old workspace and history. In the **new** workspace, map `source_index`
(zero-based original entry position, not display order) to the new exchange ID
from `summary`; use a verified old-to-new index map if entries were filtered.
Check method, path, business step and producer/consumer field for each mapping.
Even an order-preserving HTTP/1 conversion can change header indices. Recheck
group IDs, header/binding positions, evidence pointers and which conflicts still
exist. Create new audited changesets against the new base revision; run
`changes validate` before apply. Never replay an old change by replacing the
workspace path or globally substituting IDs.

## Selectors, types and bindings

**Two ways to find consumers, one way to apply.** For a known consumer, author
its typed binding directly. For many uses of one extracted ID, prefer
[the file-based binding plan](cli.md#bulk-bindings): one reviewed rule expands into
explicit operations. Use `analyze`/`inspect` for other candidates. A match,
even for a long UUID, does not prove identity:
check producer order, session, field role and exact location. If `orderId`
and `page` both contain `1`, only bind the order ID. Review included/excluded
locations and bounded search coverage; do not claim all uses were found when
coverage is partial. Validate the batch, apply within scope and verify the
generated consumer references. Never find-and-replace across JMX/XML, HAR,
or all matching request text; there is no wildcard at native runtime.

- Body JSON: `area: response_body`, selector
  `{"dialect":"json_path_subset_v1","expression":"$.order.id"}`. Only scalar paths,
  canonical array indices and JSON bracket keys; no wildcard/filter/full JSONPath.
- Body JSON with an explicit row choice: `{"dialect":"json_path_filter_v1","expression":"$.store.book[?(@.category == 'fiction')].id"}`.
  At least one equality condition; only ASCII field names, canonical indices and single-quoted
  literal strings (up to 64 Unicode alphanumerics, spaces, `.`, `,`, `_`, `-`). Limit: 256
  characters, 64 steps, 10,000 visits. Conditions can be nested across arrays. Check one
  observed match of the intended scalar type. No scripts, regex, `${...}` or automatic
   predicate discovery. Eligible native JMeter only; LoadRunner blocks this dialect.
- Random single scalar: `{"cardinality":"random_one","selector":{"dialect":"json_path_candidates_v1","expression":"$.items[*].id"}}`
  on a response-body extractor (no `occurrence`). Use an equality filter instead
  of `[*]` when only a subset is eligible. `match_count` counts candidate values;
  no selected value is returned by preparation. Bind the same variable to each
  later JSON consumer. Multiple IDs, entire objects and independent draws of
  related columns are not this feature.
- Optional all-ID text: same candidates dialect, `cardinality: all_concat`,
  `allow_empty: false`, `on_failure: native_concat`. Declare a string variable
  named e.g. `equipmentList_ALL`; the extractor uses base `equipmentList` and
  match `-1`, with concatenation enabled. For both outputs, add a separate
  random variable `equipmentId` and extractor on the same path. Never use the
  same base name. A no-match produces empty text, while a skipped/failed producer
  need not update `_ALL`. If a stale/empty value would be harmful, clarify the
  required behavior instead of promising a reset or substituting a JSON array.
- Body boundaries: selector `{"dialect":"boundary_v1","left":"<id>","right":"</id>"}`.
  The recorded check uses nearest non-overlapping pairs. For JMeter, an eligible
  string, `allow_empty: true` and explicit occurrence 1 use a native Boundary
  Extractor. Other occurrences are not equivalent for nested delimiters.
- Response headers: `name_v1`, ASCII token name 1–256 characters, case-insensitive.
  Values stay strings; numeric-looking text is not coerced. Use exactly-one or
  `cardinality: occurrence` with explicit **one-based** `occurrence`. LoadRunner capture
  is bounded (1 MiB, 1000 fields, selected ASCII value 64 KiB); trim only edge SP/HTAB.
  In JMeter, eligible literal header names with an explicit one-based occurrence
  and `allow_empty: true` use a native Regular Expression Extractor. This does
  not enable arbitrary user regex, enforce uniqueness or reject empty matches.
- Recorded `response_cookies/name_v1` checks exist, but native cookie extraction
  remains unsupported. Use the native jar for ordinary sessions. Selecting a whole
  `Set-Cookie` header is not extracting a cookie value.
- Types: string, integer, number, boolean, null. Distinguish missing, empty, null
  and failed values. `allow_empty` does not make missing matches valid.
- JSON consumers use an existing RFC 6901 scalar `pointer`. Query/header/form
  consumers use zero-based **absolute** array `index`, not occurrence by name.
  Path indices omit only the first slash separator; text ranges use half-open
  character `start`/`end`. Inspect the chosen view before assigning locations.
- Do not globally replace equal strings. Do not bind managed headers or Cookie,
  Authorization, Content-Type/Encoding to circumvent target restrictions.

### Native extractor chains

For a fixed sequence of one or more requests **per** row rather than a scalar choice or concatenation,
use [row loops](plans.md#one-request-per-returned-row). Preserve the full
row identity even when individual fields are absent. Do not declare a
separate scalar extractor for each recorded index.

Use separate `response_body` extractors and `extracted` variables
initialized `after_response` on their producer. Each selector below uses
`allow_empty: false`, `on_failure: mark_error_and_continue`, `exactly_one`
unless noted. `variable_id` is the **model ID** of an extracted string from
the same or an earlier sampler. The renderer orders dependencies, uses the
export name (not ID) for JMeter Variable scope and rejects cycles.

- For `Location`, first use `response_headers/name_v1` as above. Then use
  `{"dialect":"query_token_v1","variable_id":"var_location","key":"state"}`
  for one unencoded URL-safe token. Repeat for nonce, client ID or callback
  fields as required. Check for duplicates and actual encoding. The native
  regex takes the first valid match; no script or implicit URL decoding.
- For JSON stored as a string, use a normal JSON extractor for the string,
  then `{"dialect":"json_chain_v1","variable_id":"var_settings","path":"$[0].id"}`.
  Use `document: true` to export a JSON object or array as an intermediate
  document, never as a direct request binding.
- For one random row among the **first six before filtering**, declare
  `cardinality: random_one` and this selector on the response:
  `{"dialect":"json_chain_v1","path":"$.items","take":6,"where":[{"field":"deleted","op":"==","value":false},{"field":"id","op":"!=","variable_id":"var_current"}],"document":true}`.
  Read `$.id`, `$.name`, etc. separately from that **one** exported document.
  No independent random column draws. For a scalar instead, omit `document`
  and set `field: "id"`. For two distinct draws, exclude the first ID via `!=`
  on the second extractor, preserving the original eligibility conditions.
- `path` is a definite `$` path (dot keys, canonical indices). `where` joins
  1–4 `==`/`!=` tests with AND. Use boolean constants or one earlier ID
  variable (1–256 ASCII letters/digits or `./_~-`, including at runtime).
  For a recorded label, a comparison may explicitly specify `"operand":"label_v1"`
  (1–128 ASCII or Russian letters, digits, space or `._~-` only). When using
  both variable scope and a comparison, the scope must be a definite document;
  never combine independent random pools. Check the actual live alphabet.
  No arbitrary interpolated JSONPath. `take` is optional, 1–1000.
- For a search word only when justified, `{"dialect":"first_word_v1","variable_id":"var_name","min_length":6}`
  selects the first qualifying run of Latin ASCII or Russian letters (1–64 minimum).
  Explain this heuristic; it is not a general address parser.

Check `validate`, `audit bindings` and the actual extractor order. No draw
during preparation. A partial confirmation in a later recording is `partial`
and unverified, not evidence that every earlier choice succeeds. Same-response
dependencies must work for every candidate. A marker is not a successful match.

### JSON JMESPath Extractor

Use the same response event and failure policy as above, but `jmespath_v1`
for a bounded transformation that would otherwise require a more complex chain.
To return the largest available room's ID, use `exactly_one` with:

```json
{"dialect":"jmespath_v1","path":"$.rooms",
 "where":[{"field":"available","op":"==","value":true}],
 "max_by":"seats","field":"id"}
```

For a single object in `var_row`, use this selector to export an intermediate
string document, then read `$.id` or `$.name` from it:

```json
{"dialect":"jmespath_v1","variable_id":"var_row","path":"$","document":true,
 "project":{"id":"buildingAoid","name":"buildingAddress","checked":true}}
```

- `path` starts at `$` in the **model**. The JMX uses actual JMESPath, not
  JSONPath. Path: up to 256 characters, 64 dot fields or canonical indices.
  Optional `where` joins 1–4 boolean `==`/`!=` tests with AND. No dynamic
  operands, arbitrary expressions, function injection or script execution.
- `max_by` or `min_by` selects a unique numeric winner after filtering.
  A recorded tie blocks. Live ranking, precision and uniqueness are not
  enforced; avoid ambiguous scores. No ranking with `random_one`.
- `field` selects one field. Alternatively `project` maps 1–16 new names to
  source field names or boolean constants and requires `document: true`.
  A final array is split into matches. Use `random_one` with `where` for a
  random eligible row; no implicit first match or preparation-time selection.
  Check all recorded candidates (up to 1,000). No `all_concat` or LoadRunner.

### Encoded JSON request fields

Inspect the request with `--pointer /value --decode-string --inner-pointer /0`.
If `/value` is a string whose decoded array already contains the desired
object, keep the recorded structure. Use one operation per dynamic field:

```json
{"op":"upsert_binding","binding":{
 "id":"bind_room","variable_id":"var_room","exchange_id":"CONSUMER_ID",
 "location":{"area":"request_json","pointer":"/value","inner_pointer":"/0/id"}}}
```

Both pointers follow RFC 6901. No automatic descent, extra decoding, missing
field creation, overlapping destinations or whole-string replacement alongside
an inner binding. Keep fixed fields unchanged. Check each scalar against its
recorded type, including bare booleans and numbers. Use only native extracted
values for dynamic inner JMeter slots, not pre-escaped `json_string_outputs`.
The generator escapes fixed syntax and quotes the **failure** marker of an
unquoted scalar at the proper depth. Use separate exports when such a field
is also needed outside this encoding. Live string values must not contain a
double quote, backslash or U+0000–001F. Verify that contract separately from
recorded equality. If uncertain, report the limitation; never promise runtime
escaping. Verify `audit bindings` and inspect the actual Body Data.

## Lifecycle and other sources

Choose initialization separately from visibility/reset. Session scope resets at
`session_start`, iteration at `iteration_start`, request at `before_request`.
Extracted variables initialize `after_response` at their own producer and use
session/iteration scope. These fields describe model intent. JMeter does not add
reset processors; a skipped producer need not change its export.

Use literal only for an intentional constant. Native external input is
`{"kind":"external","key":"API_TOKEN","allow_empty":false}` with optional explicit
string `initial_value` in scenario 1.5. Follow the input preservation rules
below for confirmed scenario inputs. Do not guess initial values or read
environment/secrets files during preparation. In JMeter only an explicitly
seeded constant string at session or iteration start can be represented as a
visible UDV entry named by `source.key`. Never use the embedded Test Plan
table. If any alias is sensitive, use `UDV Secrets`, otherwise `UDV Inputs`.
Variables sharing that key use one UDV;
consumers use `${API_TOKEN}` for key `API_TOKEN`, not an alias. An absent seed,
disallowed empty value, non-string, `${` expression, backslash or other unsafe
literal blocks. Do not invent a value or relax a declaration to get past a blocker.

### Preserve run inputs

For private JMX authoring, preserve all required values from the supplied
scenario and approved recording. `sensitive: true` describes a value, not an
instruction to redact it. Unless the engineer requests a different input
method, classify each value by its role, not by whether it looks sensitive:

- **Reusable configuration** (e.g. account, password, test API key, client
  secret, tenant ID): use a populated visible UDV and `${...}` references
  at supported destinations. Keep distinct accounts and services separate.
- **Fixed request data** (e.g. contact details, account numbers, document
  identifiers): retain the intended values and types in their original fields
  unless parameterization is called for. Do not anonymize, truncate or replace
  them with examples. Sensitivity alone does not require a new variable.
- **Runtime data** (e.g. an issued token, OTP, nonce or server-assigned ID):
  preserve the producer and every required consumer, not an expired recording
  as a constant. Keep native cookie handling and explicit initial-cookie rules.

If a needed value is missing, masked at source, ambiguous or unsupported by
the renderer, identify the exact gap. Do not silently drop it, invent a value,
or weaken a binding to obtain a successful build. Verify the generated fields
against the selected source, including intentional empty values and encoding.
`audit bindings` leaves external inputs unverified; compare UDV defaults and
every reference separately. Report names and match status only. Keep values
out of command arguments, chat, logs, notes, fixtures and version control.

#### Login inputs

For private JMX authoring, preserve the test account and password supplied
for this scenario unless the engineer requests blank inputs or another
provisioning method. Confirm the login request and its selected representation.
Use the supplied brief or the unambiguous original form values in the approved
HAR. Decode form text once; already decoded fields must not be decoded again.
If values disagree, are missing, masked, transformed or unsupported, ask rather
than guessing, storing a transformed value as the password, or silently blanking it.

- Use two sensitive `external` string variables with explicit `source.initial_value`
  and `allow_empty: false` for nonempty inputs. Retain existing `source.key`
  names, e.g. `LOGIN_ACCOUNT` and `LOGIN_SECRET`. Bind each confirmed consumer;
  share the account key for repeated identical login fields. Keep distinct
  representations distinct. Do not hardcode the values in samplers or scripts.

### Generated sources

The model's generated sources are integer, string, uuid, utc_datetime and
utc_date_range; consult the installed tool's matching contract for their required
bounds/formats rather than guessing fields. These are event-driven runtime sources,
not preparation-time random values or CSV datasets. Do not promise these as
JMeter features or paste `${...}` functions into a literal.

Do not force a native transaction result. Check JMeter's native default at the
producer, not a simulator's assumed failure state. Recorded `validate` failures must be
explained/fixed, not hidden by deleting declarations or switching `allow_empty`.
Unavailable recorded evidence remains unverified, not a matched check.

Schema upgrades are explicit: 1.1→1.2 `upgrade_parameters`, 1.2→1.3
`upgrade_extensions`, 1.3→1.4 `upgrade_extension_runtime`, 1.4→1.5
`upgrade_native_inputs`. Inspect first and use only needed, approved audited
operations. Do not opt old code into wrappers or invent initial values as an upgrade.

## JMeter business layout

Starting at 1.5, include `{"op":"upgrade_jmeter_layout"}` once, then
`{"op":"set_jmeter_layout","layout": ...}` in the same or a later changeset.
Keep the normal base revision, rationale, author and source evidence.
Example layout (substitute stable IDs from the pinned workspace):

```json
{"uc_id":"UC1.3","name":"CreateBooking","prerequisites":["LOGIN_ID"],"steps":[
  {"id":"fill","name":"FillData","controller":"TC","exchange_ids":["ROOM_ID"],
   "substeps":[{"id":"select","name":"SelectRoom","exchange_ids":["ROOM_ID"]}]},
  {"id":"save","name":"SaveBooking","controller":"SC","exchange_ids":["SAVE_ID"],"substeps":[]}
]}
```

The order is prerequisites, then the original scenario's major steps. Their lists
must cover the entire HAR exactly once; each nonempty substep list partitions its
parent, not a second execution. Preserve local-only actions with empty lists if
appropriate. Use unique stable node IDs; names and step IDs are ASCII identifiers,
not captured text. Keep the main TC inside its TF. `changes validate`
before apply; verify `inspect --section jmeter-layout --workspace WS --revision REV`,
then inspect the generated artifact. To remove the layout explicitly, set
`"layout":null` in a new revision. Do not clear an approved layout as a workaround.

To substitute a local donor TF for recorded login in a **derived JMX**, keep
the recorded exchanges in this declaration. The [JMX-07 transfer plan](jmeter-composition.md#transfer-one-donor-test-fragment)
selects prerequisite exchange IDs from this pinned layout; it is not a changeset
and does not migrate the workspace. Do not remove modeled producers or bindings
to force a replacement. A donor HTTP call is not a modeled extractor.

### Named fragments within one recorded UC

For **any** input HAR, add the optional `fragments` array to the ordinary
`set_jmeter_layout` declaration. For the example above:

```json
"fragments": [
  {"name":"TF_Auth","prerequisites":["LOGIN_ID"],"prerequisite_steps":[
    {"id":"login","name":"SignIn","exchange_ids":["LOGIN_ID"]}]},
  {"name":"TF_UC1.3","steps":["fill","save"]}
]
```

Prerequisite fragments list **exchange IDs**; business fragments list entire
**major step IDs**, not exchange indices. Both lists partition the declared
order exactly once. Up to 64 named fragments; each contains traffic. Multiple
business TFs are allowed; assign any empty UI-only step alongside a nonempty
step. Declared names must be distinct ignoring case. `prerequisite_steps` partitions
the fragment's prerequisites exactly in order, with globally unique step IDs.
Use it for auth and bootstrap SCs. One `DebugTG` directly calls `MC_Auth` then
`MC_UC1.3` (and further business modules if declared). Every named TF owns
one main TC including `TC_Auth`; several business TFs have separate TCs.
When a single business TF is named `TF_<uc_id>`, the renderer expands that
shorthand. In this example `MC_UC1.3` calls `TF_UC1.3-CreateBooking` and its
transaction is `TC_UC1.3-CreateBooking`. Never append the title manually to a
recorder tag. Other explicit names and multi-fragment routes are not expanded.
Each module targets its root `TF_…`; the thread and cookie jar are
shared, auth is outside the business metric, and no HTTP is copied. This is
neither multi-UC composition nor donor transfer; those commands cannot be used
to rearrange a named layout.

For a tagged recorder handoff see [the CLI recipe](cli.md#propose-named-fragments).
Do not treat a step label, a timing gap, or an equal URL as a fragment assignment.
