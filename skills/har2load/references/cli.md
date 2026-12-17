# CLI invocation and recovery

Contents: [Discovery](#locate-the-executable) · [Recipes](#exact-command-recipes) ·
[Responses](#read-responses-accurately) · [Recovery](#writes-failures-and-resuming)

Baseline: Har2Load **0.30.0a4**, new workspace schema 2.1, default scenario schema 1.5;
`upgrade_jmeter_layout` explicitly enables 1.6.
Existing 0.11.0a1/0.12.0a1 workspaces need no migration. The 0.11.0a1 CLI
cannot compose; 0.12.0a1 can compose but has no `--shared-steps FILE`.
The skill is external to the Python package; loading it does not install the CLI.

## Locate the executable

An existing HAR remains sufficient: do not open a browser as part of offline
preparation. If `har2load-record finish` already published `annotated.har`,
use its manifest path; do not annotate it again. **Optional custom workflow:**
for an existing raw HAR and a hand-authored map of explicit assignments,
`har2load annotate INPUT.har --steps custom-steps.json --check` validates the map; replace `--check`
with `--output NEW.har` to publish a complete annotated copy when authorized.
The map has `schema_version: "1.0"`, `capture_sha256` (raw bytes), and `steps`,
each with a `label` and `entries` (zero-based indices in the original HAR array,
not a historically timestamp-sorted summary). Do not overwrite an existing comment or discard entries.
Import the annotated copy into a new workspace; its byte-derived IDs are its own.

### Accept a commented SAZ

When comments are requested, start from the manifest-verified `annotated.har`
with the approved labels in `log.entries[i].comment`. Use the requested language
for those labels (Cyrillic is supported). Do not use `_comment_ru`, a request
or response comment, a JMX label or a TF tag as a substitute. Keep one stable
label for each step; adding the method or URL to every label can colour requests
as separate steps. If the language or assignments are wrong, resolve them in a
new approved annotation from the pinned original; do not overwrite either HAR.

If excluding entries, pin the **annotated HAR's own SHA-256** in the selection
plan. For every retained index, compare `selected.har`'s standard comment with
the corresponding annotated source comment using `source_indices`. If HTTP/1.x
conversion is needed, convert **that selected file**, then verify the same
ordered comments and count in the final HAR. With no exclusions, convert the
annotated HAR directly if needed. Do not select from `raw.har` and hope to
recover labels later. A retained entry lacking an approved label is a gap;
never fill it by copying the preceding label or guessing from its URL.

For each final approved load-test HAR, run `har2load export saz FINAL.har --check`.
When writing is authorized, run `har2load export saz FINAL.har --output FINAL.load-review.saz`
on the same bytes, choosing a new path in the private handoff directory. An
existing full-capture SAZ is reusable only if its source digest matches this
final HAR and its archive digest verifies. With no identified final HAR, do
not synthesize one from a JMX, merge UCs or substitute an earlier capture.
If explicitly authorized to reconstruct a params-only URL-encoded POST for
viewing, add `--reconstruct-forms` to both commands on a CLI that supports it.
Report affected sessions from `reconstructed_form_indices` (zero-based); the
Fiddler Custom column marks them without changing the step comment or colour.
For an explicitly qualified viewing copy of incomplete HTTP/1.x captures, use
`--capture-review` on both commands if supported. Check `missing_response_count`
separately from `missing_response_body_count` and review `issues_by_entry` in
the archive. Do not edit the HAR or drop failed requests to pass the strict check.
Verify both digests. Preserve raw and annotated HAR, include all rows, and review
`missing_response_body_count` and `har2load-review.json` before handoff. Report an
unsupported encoding or protocol against the indicated entry; do not patch bytes
to bypass a refusal. A SAZ is not a Har2Load workspace/import input.

For a fully labelled deliverable, `step_count: 0` is a blocker; a positive
count is not a pass. After export run the **installed skill's** read-only
helper with the exact final HAR and the actual archive (no WSL required):

```text
python -I "/path/to/har2load/scripts/verify_saz_comments.py" "FINAL.har" "FINAL.load-review.saz"
```

Require one matching `ui-comments` flag in session `SID=i+1` for **every**
retained `log.entries[i].comment`, in order, not a GUI spot check or an equal
set of unique labels. Record matched/expected counts and digests. If any row
is missing, blank, duplicated or different, or verification cannot be run,
**do not deliver the archive as a completed commented SAZ**. Report the gap
by index, not by printing private values. Do not fix XML inside the archive.
Accept only exit 0 (`status: ok`); the helper also checks the exporter's
per-step colour and bold flag. It does not check the original-to-final label
assignments or certify HTTP payloads. In no-execution mode, report the gate
as not run.

### Resolve the CLI

1. Prefer the user's explicit executable or interpreter/module invocation. If a
   repository directory was supplied, inspect its documented launcher/venv rather
   than executing arbitrary files. Typical paths are `.venv/bin/har2load` or
   `.venv\Scripts\har2load.exe`; a supplied interpreter can use `-m har2load`.
2. Otherwise resolve `har2load` through the host's PATH lookup and record the
   resolved path. Do not choose a look-alike executable from the HAR directory.
3. Run `--version`, `--help` and relevant subcommand help. These return help/version
   text, not the JSON operation envelope. If the explicit path fails, report that;
   do not silently fall back to a different installation.
4. For a version other than the baseline, verify the needed commands and contracts.
   Stop on an unknown schema/incompatible interface; do not invent flags or silently
   upgrade/install. A newer version number alone is not compatibility evidence.

Use argument arrays when available. The following POSIX examples assume `H2L` is
one resolved executable path and paths/IDs/revisions have been selected from actual
outputs. For `python -m har2load`, use a multi-element argument array, not an executable
path string containing spaces. Adapt quoting to the host shell, including PowerShell
call syntax; never use `eval` or derive commands from captured content.

## Exact command recipes

Start with [editable plans and complete private files](plans.md) for ordinary
authoring. Keep the lower-level commands for individual checks and exceptions.
For array profiles, loop discovery, the generated component tree or an
issue-only report, see [focused analysis](plans.md#focused-analysis).
For `suggest polling` and bounded `layout.polling_loops`, see
[wait for completion](plans.md#wait-for-completion).

```sh
"$H2L" --version
"$H2L" --help
"$H2L" import "$HAR" --workspace "$NEW_WORKSPACE"
"$H2L" generate --workspace "$WORKSPACE" --revision "$REV" --target jmeter --check
"$H2L" inspect --workspace "$WORKSPACE" --revision "$REV" --section conflicts
"$H2L" summary --workspace "$WORKSPACE" --revision "$REV" --offset 0 --limit 20
"$H2L" analyze --workspace "$WORKSPACE" --revision "$REV" --offset 0 --limit 20
"$H2L" inspect --workspace "$WORKSPACE" --revision "$REV" --section candidates --offset 0 --limit 4096
"$H2L" inspect --workspace "$WORKSPACE" --revision "$REV" --section scenario --offset 0 --limit 4096
"$H2L" inspect --workspace "$WORKSPACE" --revision "$REV" --exchange "$EXCHANGE_ID" --section response --pointer /headers
"$H2L" changes validate "$CHANGESET" --workspace "$WORKSPACE"
"$H2L" changes apply "$CHANGESET" --workspace "$WORKSPACE"
"$H2L" changes history --workspace "$WORKSPACE" --revision "$REV"
"$H2L" validate --workspace "$WORKSPACE" --revision "$NEW_REV"
"$H2L" inspect --workspace "$WORKSPACE" --revision "$NEW_REV" --section runtime-plan
"$H2L" report --workspace "$WORKSPACE" --revision "$NEW_REV" --compare-revision "$REV"
"$H2L" report --workspace "$WORKSPACE" --revision "$NEW_REV" --compare-revision "$REV" --output "$NEW_REPORT_DIRECTORY"
"$H2L" generate --workspace "$WORKSPACE" --revision "$NEW_REV" --target jmeter --check
"$H2L" generate --workspace "$WORKSPACE" --revision "$NEW_REV" --target jmeter --output "$NEW_OUTPUT_DIRECTORY"
```

Use `--target loadrunner` or `--target both` when requested. Every workspace import,
report output and generated output destination must be **nonexistent**. A parent
session directory can exist. Do not pre-create the leaf that the CLI reserves.

Use `WORKSPACE` for the directory created by import and `REV` for its revision;
`NEW_REV` is the revision returned by apply. Windows `cmd.exe` example for a
newly imported revision 1 (`%WS%` is the workspace path, not the HAR path):

```bat
set "WS=C:\private work\booking"
".venv\Scripts\har2load.exe" generate --workspace "%WS%" --revision 1 --target jmeter --check
".venv\Scripts\har2load.exe" inspect --workspace "%WS%" --revision 1 --section conflicts
```

### Inspect JSON and audit bindings

```text
har2load inspect-json --workspace WS --revision 2 --exchange ID --side response
har2load inspect-json --workspace WS --revision 2 --exchange ID --side request --pointer /items/0
har2load inspect-json --workspace WS --revision 2 --exchange ID --side response --pointer /settings --decode-string
har2load inspect-json --workspace WS --revision 2 --exchange ID --side request --pointer /value --decode-string --inner-pointer /0
har2load audit bindings --workspace WS --revision 2
```

Read only the selected structure, not the whole raw capture. JSON object keys
may still be sensitive. `--decode-string` explicitly parses a JSON string once
(use `--inner-pointer /0` to inspect the first row of a decoded array);
it does not create an extractor or binding. Use an explicit [inner binding](model.md#encoded-json-request-fields)
for an existing scalar in the decoded request. Check all pages
(`--offset`, `--limit`, same revision). After parameterization compare binding
equality and timing separately. A difference may be intentional; a match is
not proof of causality or native execution. Also check for omitted consumers.

### Bulk bindings

If one captured identifier recurs in many later requests, first declare its
extractor and variable on the producer. Use the **model variable ID** (not a
`${...}` reference or a captured token); the command obtains the literal from
the recorded extraction check. For preparation and cross-chat handoff, author
**one JSON plan**, not a transcript of command-line flags. Example:

```json
{
  "schema_version": "1.0",
  "workspace": "../workspaces/orders",
  "base_revision": 2,
  "rules": [
    {"variable_id": "var_order", "purpose": "Reuse the created order ID", "exclude": []},
    {"variable_id": "var_owner", "purpose": "Identify the owner, not the operator", "exclude": []}
  ]
}
```

```text
har2load bulk check bindings-plan.json --report bindings-review.json
har2load bulk prepare bindings-plan.json --review bindings-review.json --output NEW_CHANGE.json
har2load changes validate NEW_CHANGE.json --workspace WS
```

Inspect counts and actual request locations, especially for short IDs. Check
timing: a later HAR row need not start after the producer completed. Treat
overlap and unknown times as unproven dependencies, not runtime evidence.
`summary.counts` in the report separates `selected`, `satisfied` (already bound), `excluded`,
`conflict`, `unsupported` and `unscanned`. These count rule/site rows, not
unique HTTP requests. Read `summary.can_prepare` and `summary.blocker`:
listing conflicts is a successful inspection, not permission to publish.
Copy an unwanted site's ID into the owning rule's `exclude` array with a
nonblank `reason`. Edit the **plan**, never the report. Repeat `check` using
a fresh report filename. No
priority or cascading replacement is inferred when rules compete. Resolve
conflicts first. Resource-truncated scans cannot authorize replacement of
an ambiguous prefix of matches. Set `"allow_partial": true` only after reviewing unsupported
destinations and coverage gaps; preserve these qualifications in the handoff.
If the base is still current and the reviewed change is authorized, apply the
new file, then `generate --check` and inspect the actual JMX at the new
revision. A model-level proposal is not evidence that the whole plan renders.

`bulk check PLAN` without `--report` writes nothing. With `--report FILE`,
stdout is still a compact summary; FILE is ordinary JSON with pins, producers,
counts and all sites. Use existing parent directories. The two file commands
resolve relative artifact paths against the **plan directory**, not the shell's
working directory (`changes validate/apply` retain their usual CLI paths).
Record actual plan/report/changeset paths, hashes and base revision in the
checkpoint and next prompt. Reopen them after compact. A changed HEAD, edited
plan or changed report requires a fresh check; do not fix up a saved report.
For a one-off inspection the original `bulk bindings --workspace WS --revision
REV --variable VAR --check` still supports bounded pages and explicit pins.

### Explicit selection and exchange review

Use a private `plan.json` with `schema_version:"1.0"`, `index_base:0`, the exact
`source_sha256` (lowercase hex), and an ordered `decisions` array. Each range is
inclusive; cover every original entry exactly once and keep at least one.
For a synthetic three-entry recording, the array could be
`[{"start":0,"end":0,"action":"exclude","reason":"manual"},{"start":1,"end":2,"action":"keep","reason":"business"}]`.
Use reason labels matching `[A-Za-z][A-Za-z0-9_-]{0,63}`; never insert captured data.
Do not use a 1-based report without first reconciling its digest and numbering.

1. `har2load select har annotated.har --plan plan.json --check`. Inspect counts, hashes and
   `session_review`; each example links an excluded source index to a later kept candidate.
   Cookie names are matched without checking domain/path; neither signal proves a dependency.
   A bounded or empty scan does not prove a session survived. Revisit decisions with the owner.
2. Repeat with `--output NEW_SELECTION` instead of `--check`. Compare all hashes.
   The map is written last. Preserve partial directories, choose a new destination on retry.
   `source_indices[derived_index]` gives the original index. Never alter either HAR.
3. Choose the **final HAR before import**, also checking SAZ export compatibility.
   - **Direct selection:** if no conversion is needed, import `NEW_SELECTION/selected.har`
     into a new workspace. After generation review with
     `har2load review exchanges --workspace WS --bundle BUNDLE --source annotated.har --selection NEW_SELECTION`.
   - **Converted selection:** if HTTP/1.x conversion is needed, convert the selected
     HAR to a new file, verify hashes/order/comments across that extra step and
     import the converted HAR into a new workspace. Recheck header indices.
     Use the same review command as for direct selection and add
     `--before-http1 NEW_SELECTION/selected.har` to reproduce the conversion.
     Keep both provenance steps in the handoff. A map by itself is insufficient.
4. In either route export the mandatory JMX delivery SAZ from the exact imported
   bytes, not a precursor. Omit **both** optional review arguments also when
   original provenance is unavailable (`source_index:null`).
   Review binds capture, model, report and JMX at the bundle revision, not the current head.
   Follow each continuation's `--offset`, `--limit`, `--review-pin` with identical inputs.
   Step ordinals start at one; HAR/header/operation indices start at zero. Inspect private
   materialized requests and `extraction-checks` at that revision for further evidence.
   In `consumers`, `implementation` distinguishes a runtime reference from a folded
   literal. A producer/extractor coordinate identifies where the declaration is
   mapped; it does not certify that the native extractor found a value during a run.
   `recorded_extraction_checks` contains statuses only. If an earlier a4/a5 JSON
   binding is refused (`REVIEW_FIELD_POLICY_UNSUPPORTED`), inspect that bundle's own
   report and sampler; do not claim current rendering rules verify the old artifact.
   Truncated lists, suppressed paths and structural agreement are not evidence of wire parity.
5. On rejection of `changes validate`, locate `diagnostics[].operation_index` and `record_id`
   when present; `entity_id` can identify the exchange. Use `location` relative to the
   changeset, parameter model or HAR as indicated by its prefix. A final-batch error need
   not have a responsible operation. Fix the described issue, then validate the whole batch.

**Windows, offline.** The following `cmd.exe` commands assume trusted paths with spaces;
replace them with your actual paths. `certutil -hashfile "capture files\annotated.har" SHA256`
prints the source pin. No WSL, admin privileges, `chmod`, ACL or policy changes.

```bat
"C:\Load Tools\venv\Scripts\har2load.exe" select har "capture files\annotated.har" --plan "capture files\plan.json" --check
"C:\Load Tools\venv\Scripts\python.exe" -I "C:\Load Tools\har2load\scripts\jtl_summary.py" "run results\samples.jtl"
```

In PowerShell use the call operator; `(Get-FileHash -LiteralPath 'capture files\annotated.har' -Algorithm SHA256).Hash.ToLowerInvariant()` gives the lowercase pin.

```powershell
& 'C:\Load Tools\venv\Scripts\har2load.exe' select har 'capture files\annotated.har' --plan 'capture files\plan.json' --check
& 'C:\Load Tools\venv\Scripts\python.exe' -I 'C:\Load Tools\har2load\scripts\jtl_summary.py' 'run results\samples.jtl'
```

The script ships with the **authoring skill**, not the wheel. It reads an **existing**
UTF-8 comma-delimited JTL with a header (`label`, `success`, `responseCode` required),
up to 64 MiB/128 Ki characters per CSV record. `first_failure.record` is 1-based
in file order (header not counted), not a physical line, timestamp or HAR index.
The label is hashed, not printed. `success=false` is a failure even with HTTP 200;
non-HTTP codes group under `other`. Invalid input is an error, not a passing run.
This helper neither starts JMeter nor attributes failures to selection decisions.

### HTTP compatibility before import

On a CLI advertising `convert http1`, run `har2load convert http1 INPUT.har --check`
before import. Check request and response versions **and** header evidence
independently: an HTTP/1.1 label can
hide pseudo-headers, and HTTP/2 need not have them. Read unchanged, convertible
and blocked counts separately from the body audit: absent `content.text` is not
an empty response. If every exchange is unchanged, import the original. If
all requested outputs support the original HAR, a version label alone is not a
reason to rewrite it. For JMX delivery, test SAZ compatibility too; do not
export from a separately converted sibling while building JMX from the original.
A refusal to derive a new HTTP/1.1 representation is not a
refusal to import an existing HAR. If conversion is needed and the check passes, use
`har2load convert http1 INPUT.har --output NEW.har`; verify input and output
SHA-256 against the check before importing the new copy. This represents HTTP/1.1
offline; it does not negotiate a downgrade or repair missing bodies. On a
blocked entry, inspect its indicated side/headers; do not strip rows or publish
a partial copy. On older CLIs without this command, report the limitation.

### JMeter host layouts

`inspect --section host-plan` is a private preview of captured host frequencies,
not evidence that a hostname is safe to redirect or that an entire workspace
can generate. `generate --host-layout defaults` requires native HTTP Request Defaults;
`auto` chooses it when supported, with a recorded reason when falling back, and
`literal` selects the previous layout. Do not change `Host`, absolute URL values
inside headers/query/body, cookie domains, or credentials implicitly.

In this version normal generation (no layout flag) creates enabled, plan-scoped
`UDV Target` and `UDV Base` elements, not a switcher. Target contains the
captured service settings; Base contains encoding and each distinct captured
literal User-Agent (`userAgent`, `userAgent2`, …). No header is invented.
The Test Plan's embedded table must be empty. `UDV Secrets` and `UDV Inputs`
are reserved visible panels for populated inputs. Check HTTP Cache Manager (`clearEachIteration`
enabled). In ordinary plans edit the native request fields, not a Groovy
request builder: GET parameters in Parameters, POST query in Path, body in
Body Data or form rows. A static field may retain its raw representation.
For whole `request_path` IDs and POST `request_query` values with a known
unreserved alphabet, add `"url_encoding":"unreserved_v1"` to the **binding**
(not its location). The direct `${name}` requires a matched extracted string
and nonempty `[A-Za-z0-9._~-]+` at both ends, including future values.
Otherwise retain `${__urlencode(${name})}` in Path. Editable GET and form
tables own encoding. Whole absolute URLs in unbound table values use service
references when the original origin spelling can be reproduced exactly.
Supply decoded values, not already percent-encoded exports. Path IDs must be
nonempty, printable, space-free and not `.` or `..`; verify that contract
for all producers. No pooled path selection or arbitrary header substitution.
For explicitly justified local outputs targeting JSON strings see the
[escaped-content contract](target-code.md#json-string-outputs).
An unsupported dynamic encoding blocks; it is not repaired with a script.
No extractor-mode flag is needed. Verify native extractor and consumer locations
in `report.json` against the JMX. Native JSON results are text; if the scenario
requires checks or escaping the component cannot provide, report the blocker.
Optional `--udv-config FILE` organizes generated variables, not their values:
`{"schema_version":"1.0","aliases":{"https://example.test:8443":"visor"},"groups":{"Browser":["userAgent"]}}`.
Only name variables that exist in the plan; unassigned variables stay in their
default group. Pass identical config bytes on check and output. For an eligible
static-only composition request, generate static inputs explicitly with the legacy
`--host-layout defaults` or `--host-layout literal` instead. Explicit historical
host layouts are not available for runtime generation.
A service is scheme, hostname and effective port. Start with captured endpoints;
the most frequent service is primary (ties: first in capture). Always keep
`mainHost`, `mainPort`, `mainPortSuffix` and `mainProtocol` (shared `protocol`
for a single scheme). A custom primary alias is normalized; existing group
members follow the rename. Use service-specific aliases only for secondary
origins. Check HTTP Request
Defaults against the primary protocol/domain/port and UTF-8 encoding variables,
primary sampler inheritance and secondary service references in the generated JMX.
Check transported `Host` against the request scheme, and addresses in other
headers against the service in the **value**, not necessarily the sampler.
Keep `Port` and `PortSuffix` consistent: an omitted port has an empty suffix;
an explicitly recorded `:443` or `:8443` retains it in the address that used it.
Exception: JMeter 5.5 HttpClient4 strips an explicit default port from the
outgoing `Host` header. Normal generation refuses that case instead of
claiming it can preserve it; `Origin` and `Referer` do not have this restriction.
For an alias error, check the exact service triple and collisions with other
aliases or scenario variables. Do not expect embedded query values, cookies,
bodies, bindings or authored code to be rewritten. Repeat identical flags/alias
bytes on publication. Report unsupported or ambiguous cases; do not silently
drop groups or transfer an unsupported layout into composition.

### Other workflows

If explicit producer/consumer JSON paths are available and targeted analysis is
requested, use `analyze --correlation-rules FILE` and, privately,
`inspect --section correlation-rules --correlation-rules FILE`. Schema `1.0` has
`rules` with `id`, `source_exchange_id`, `source_path`, `request_path`; use the
bounded JSON path subset, not regex. Both commands take `--workspace` and
`--revision`. For a continuation, pass the same file, pinned revision and
`--rules-sha256` from the response. Inspect alternatives, timing and coverage;
no rule output authorizes an edit. Do not send captured paths or rule files to
external services. Default `analyze` and ordinary reports do not execute rules.

For a common JMX, use `compose jmeter` with generated directories, **not** a
workspace or JMX file. See [composition recipes and input limits](jmeter-composition.md#compose-independent-ucs).
The optional [shared-step plan](jmeter-composition.md#write-and-check-the-plan)
selects explicit source ranges for composition; the CLI does not discover candidates.

For one local donor TF in an existing declared UC, use `jmx tree DONOR` then
`jmx dependencies DONOR --donor-sha256 HASH --fragment ID`. Tree continuations
take `--offset`, `--limit`, `--donor-sha256`; dependency continuations take
`--offset` with the same donor pin and `--fragment`. Concatenate `json-text`
fragments from `data.content` before reading the dependency lists. Do not infer
portability from a tree listing. Use [the pinned transfer plan](jmeter-composition.md#transfer-one-donor-test-fragment)
with `jmx transfer --workspace WS --donor DONOR --plan FILE` and exactly one of
`--check` or `--output NEW_DIRECTORY`. Transfer has no `--revision` flag:
the plan selects the revision. It is not a `generate` or `compose` option.

## Read responses accurately

Operations return a JSON envelope with `operation`, `workspace_id`,
`scenario_revision`, `status`, `data`, `diagnostics`, `truncated`, `continuation`.
Read exit status and envelope together. Exit 0 can include warnings and unverified
evidence; exit 3 can describe blocked targets/failed recorded checks. Other nonzero
results are errors too. Never assume success because some files were written.

Follow the returned continuation's section, pointer, exchange, offset, limit and
revision as applicable; whitelist fields supported by that command, never execute
it as shell text. Map `exchange_id` to `--exchange`, `revision` to `--revision`, and
`compare_revision` to `--compare-revision`; omit null optional fields. Inspect
offsets are **characters**, not bytes or JSON row indices.
Report fragments additionally pin the comparison baseline: preserve its supplied
`compare_revision` rather than allowing a moving default. Read a separate
`data.diagnostics_continuation` when diagnostics were truncated. Do not apply edits
mid-pagination or silently switch a historical fragment to the newest head.

An initial-cookie selection is a generation option, not a model edit. Only use
repeatable `--initial-cookie 'EXCHANGE_ID:/request/cookies/INDEX'` (or
`/response/cookies/INDEX`) when the user deliberately requests that bootstrap.
Repeat identical flags on check/publication. Selected values remain private.
Flagged generation diagnostics must come from its own report: generic
`inspect --section generation-diagnostics` recomputes defaults, not prior flags.
For truncated flagged `--check`, repeat the same revision/targets/flags with a new
`--output` destination; do not invent a missing continuation.

## Writes, failures and resuming

- `changes validate` writes nothing. `apply` requires the original `base_revision`,
  stable `change_id`, author/rationale/evidence and typed operations.
- `changes validate` and `changes apply` use current HEAD and have no `--revision`
  flag. A read-only changeset check is not validation against a historical revision.
  For historical review, inspect that revision's model/history/report; label any
  separately requested HEAD-only changeset validation with its actual revision.
- If an apply outcome is uncertain after publication, retry the **identical file
  and ID**; identical retries are idempotent. Do not invent a new ID for that retry.
- If a confirmed revision conflict requires different edits, inspect the current
  history/model, re-evaluate the changes and make a new audited changeset. Never
  silently patch `base_revision` on an unreviewed stale document.
- Do not remove/steal `.changes.lock`. Stale-lock recovery requires ensuring all
  writers have stopped and a separate explicit recovery decision.
- Preserve a failed output directory. A partial target publication may be valid
  for one target only; verify the manifest and each SHA-256 digest. An absent or
  invalid completion manifest means incomplete output, not a resumable valid bundle.
- Hash files as bytes, check paths stay inside the output directory and reject
  unexpected symlinks/path traversal when inspecting an untrusted manifest. Do not
  rewrite a manifest or report to make a failed check pass.
- Keep model-report checks, generated-target checks and native execution evidence
  distinct. `report --output` is not a substitute for `generate --output`.
- Existing schema 1.0 workspaces are read-only. Preserve them; do not silently
  migrate or manually edit them. Upgrades of supported scenario schemas require
  explicit audited operations, not filesystem mutation.

### Diagnostic code to first check

For any size refusal, report the installed CLI version, diagnostic code and
affected exchange/field if available. Identify what was limited: entire HAR,
actual request/response body, or estimated size after runtime substitution.
Report actual bytes, estimate and limit separately when known; otherwise say
unknown. A worst-case estimate is not a truncated capture. Never remove a
binding, replace an ID with its recorded literal or trim a body to make
generation pass. Investigate actual oversize bodies separately; no blanket
limit increase or hidden override.

| Code | First check |
|---|---|
| `REQUEST_BODY_REPRESENTATION_REQUIRED` | Check `postData` on the indicated exchange **even if it has no bindings**. Generation still needs a body representation. Compare text/params or MIME/header at the listed conflict. |
| `HAR_REPRESENTATION_CONFLICT` / `BINDING_REPRESENTATION_CONFLICT` | Page `inspect --section conflicts`; match the exchange **and location**. Compare the raw alternatives before selecting one. Older builds can report a binding conflict while rendering an unbound request. |
| `RESOLVE_WITHOUT_CONFLICT` | Is the exact exchange/location listed as a conflict in this workspace? Remove the unsupported resolution, not the captured data. |
| `EVIDENCE_PATH_MISSING` | Probe the offending evidence location with `--section entry` on the same exchange. Walk from the nearest existing parent; cite the raw HAR field, not a decoded JSON path inside a HAR string. |
| `GENERATION_HEADER_INVALID` | Use the reported header pointer/index on `--section entry`. If the older diagnostic gives only an exchange ID, find its `source_index` in `summary` and inspect `--section request --pointer /headers` to locate the invalid name/value by zero-based row. Check for HTTP/2 pseudo-fields; not every invalid header is an HTTP/2 issue. |
| `GENERATION_BODY_UNAVAILABLE` / `GENERATION_BODY_UNSUPPORTED` | Inspect the exchange's `/request/postData`, `bodySize`, MIME and encoding. Distinguish missing content from an empty or unsupported representation. |
| `JMETER_CONTENT_TYPE_REQUIRED` | Check the materialized Content-Type on the affected request; settle a reported MIME conflict from HAR evidence, not a guessed media type. |
| `SCENARIO_INVALID` / `CHANGE_INVALID` | Check changeset shape and IDs, then probe **each** evidence pointer on its raw exchange and check each selection against a real conflict. These are general errors, not proof the first binding is wrong. |
| `LOCATION_INVALID` / `LOCATION_NOT_FOUND` | Check the pointer relative to the selected section. Inspect its parent and descend one token/index at a time; stop at the missing key, out-of-range index or scalar string. See [model evidence](model.md#evidence-and-representation-conflicts). |

## Propose named fragments

With the recorder's `tf-map.json` and the **expected `tf_map_sha256` from its
finish manifest**, ask which TF starts measured business. For a new workspace:

```sh
har2load layout fragments tf-map.json --map-sha256 MAP_SHA --workspace WS --revision 1 --business-from TF_UC1.1 --uc-id UC1.1 --name SearchRooms --check
```

`--business-from` proposes a Simple Controller for each **retained, traffic-
bearing** prerequisite or business recording step (an ASCII identifier label, otherwise
`stepN`); steps with no retained exchanges are not inferred as measured
actions. Each named TF owns its main TC. If the scenario needs another
step tree, use `--layout BASE_LAYOUT.json` instead, or omit both options to
reuse the pinned revision's already declared layout. No automatic split of a
major step across TFs. If a UI-only step needs placement, make an explicit
named layout ([model](model.md#named-fragments-within-one-recorded-uc)).

For a directly selected HAR also pass `--source MAPPED.har --selection SELECTION_DIR`.
If the final preparation was `convert http1`, add `--before-http1 INPUT.har`
(the exact `selected.har` when both transformations were used). The CLI reproduces
the transformations before reusing original **entry** indices, not header indices.
Unknown bytes, retained gaps and conflicting order block; review evidence rather
than guessing. No TF map for an older HAR? Use the explicit layout above.

Inspect the preview counts and pending decisions. Repeat the same options with
`--output NEW_CHANGE.json` **instead of** `--check`. Neither invocation changes
the workspace. Compare `change_sha256`, inspect the private proposed changeset,
and only after confirmation use `changes validate`, `changes apply`, `generate`
and `review exchanges` on the resulting revision. The reviewed rows name their TF.
