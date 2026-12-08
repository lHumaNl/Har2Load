# CLI invocation and recovery

Contents: [Discovery](#locate-the-executable) · [Recipes](#exact-command-recipes) ·
[Responses](#read-responses-accurately) · [Recovery](#writes-failures-and-resuming)

Baseline: Har2Load **0.21.0a4**, new workspace schema 2.1, default scenario schema 1.5;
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

### Explicit selection and exchange review

Use a private `plan.json` with `schema_version:"1.0"`, `index_base:0`, the exact
`source_sha256` (lowercase hex), and an ordered `decisions` array. Each range is
inclusive; cover every original entry exactly once and keep at least one.
For a synthetic three-entry recording, the array could be
`[{"start":0,"end":0,"action":"exclude","reason":"manual"},{"start":1,"end":2,"action":"keep","reason":"business"}]`.
Use reason labels matching `[A-Za-z][A-Za-z0-9_-]{0,63}`; never insert captured data.
Do not use a 1-based report without first reconciling its digest and numbering.

1. `har2load select har raw.har --plan plan.json --check`. Inspect counts, hashes and
   `session_review`; each example links an excluded source index to a later kept candidate.
   Cookie names are matched without checking domain/path; neither signal proves a dependency.
   A bounded or empty scan does not prove a session survived. Revisit decisions with the owner.
2. Repeat with `--output NEW_SELECTION` instead of `--check`. Compare all hashes.
   The map is written last. Preserve partial directories, choose a new destination on retry.
   `source_indices[derived_index]` gives the original index. Never alter either HAR.
3. Import `NEW_SELECTION/selected.har` into a **new** workspace. If you also need a
   representation conversion, the selection map does not authenticate that later file.
4. Generate the ordinary editable bundle. Use
   `har2load review exchanges --workspace WS --bundle BUNDLE --source raw.har --selection NEW_SELECTION`.
   Omit **both** optional arguments if original provenance is unavailable (`source_index:null`).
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
replace them with your actual paths. `certutil -hashfile "capture files\raw.har" SHA256`
prints the source pin. No WSL, admin privileges, `chmod`, ACL or policy changes.

```bat
"C:\Load Tools\venv\Scripts\har2load.exe" select har "capture files\raw.har" --plan "capture files\plan.json" --check
"C:\Load Tools\venv\Scripts\python.exe" -I "C:\Load Tools\har2load\scripts\jtl_summary.py" "run results\samples.jtl"
```

In PowerShell use the call operator; `(Get-FileHash -LiteralPath 'capture files\raw.har' -Algorithm SHA256).Hash.ToLowerInvariant()` gives the lowercase pin.

```powershell
& 'C:\Load Tools\venv\Scripts\har2load.exe' select har 'capture files\raw.har' --plan 'capture files\plan.json' --check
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
the target works with the original HAR, an HTTP/2 version label **alone** does not
require conversion. A refusal to derive a new HTTP/1.1 representation is not a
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
Check the `Test Plan` root and the plan-scoped HTTP Cache Manager (`clearEachIteration`
enabled). In ordinary plans edit the native request fields, not a Groovy
request builder: GET parameters in Parameters, POST query in Path, body in
Body Data or form rows. Guarded raw fallback and literal-only folding still apply.
For ordinary editable JMeter authoring with this skill, add
`--jmeter-json-extractor native` to both generation commands. Verify the count
in the target metadata and the extractor/consumer locations in `report.json`.
Native results are text; select explicit `strict` when response type or numeric
precision must not be coerced. Neither policy rewrites the rest of the JSON body.
Optional `--udv-config FILE` organizes generated variables, not their values:
`{"schema_version":"1.0","aliases":{"https://example.test:8443":"visor"},"groups":{"Browser":["userAgent"]}}`.
Only name variables that exist in the plan; unassigned variables stay in their
default group. Pass identical config bytes on check and output. For an eligible
future composition request, generate inputs explicitly with the legacy
`--host-layout defaults` or `--host-layout literal` instead.
A service is scheme, hostname and effective port. Start with captured endpoints;
the most frequent service is primary (ties: first in capture). Check HTTP Request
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
