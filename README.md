# Har2Load

Offline HAR inspection and revisioned scenario preparation. **Early alpha,
not a complete load-test generator.**

Start with an external agent and a HAR file/directory, or use the CLI directly.
The agent clarifies the recording-to-use-case relationship and invokes the tool;
no prior manual import is required. The deterministic core still imports one HAR
per workspace: reviewable model → parameterization/correlation → JMeter and
LoadRunner artifacts. The application has no LLM client and contacts no captured endpoints.

## Implemented

- Byte-for-byte archival of one UTF-8 HAR (optional BOM), SHA-256 integrity checks,
  stable exchange IDs, and retention of unknown fields and malformed entries.
- Optional step annotation and [decoded SAZ export](#optional-fiddler-classic-review-copy)
  for offline Fiddler Classic review; neither operation mutates the HAR.
- Separate raw and interpreted body views; declared base64 handling, explicit
  missing/empty/invalid states, separate decoded-view status, and URL-encoded
  params-only forms.
- Diagnostics for invalid fields and conflicting URL/query, form/text, and MIME
  representations. Diagnostics never silently repair captured data.
- [Bulk binding proposals](#one-recorded-id-many-consumers): preview later
  request-field matches for an extracted ID, then publish explicit bindings.
  No find-and-replace on JMX, headers, UDV or response bodies.
- Initial grouping by consecutive `entry.comment` annotations, otherwise a
  configurable idle gap (default **5 seconds**, inclusive). Overlap and missing
  timing are diagnosed; no think-time timers are inferred.
- Private workspace, immutable revisions, paginated metadata, and bounded selective inspection.
- Typed changesets for group display names and explicit representation selections;
  read-only validation, atomic application, audit history, stale-revision protection,
  and idempotent retries.
- Scalar variables, local extractors, precise request bindings and lifecycle checks.
  `validate` checks model contracts and bounded recorded-response evidence; it does
  not run a target system or produce runtime values.
- Bounded, deterministic scalar correlation candidates, preserving alternative
  producers and temporal uncertainty; never automatic model changes.
- Revision-pinned JSON/Markdown variable reports with model provenance, lifecycle,
  uses, recorded checks, candidate evidence, revision diffs and ungenerated source maps.
- Opaque Groovy/C code-block and helper declarations, scalar `agent_code` outputs,
  dependency/order contracts, source digests and per-target missing-implementation checks.
- First static/literal generation profile: selected request materialization, structural
  JMX and intermediate LoadRunner C source, per-target capability errors and digest-linked reports.
- JMeter correlation through supported native extractors and visible `${name}`
  bindings. Unsupported declarations block that target. A justified sampler-local
  operation can use explicitly authored `jmeter_local_groovy_v1` source.
- LoadRunner scalar extraction, lifecycle actions, `scalar_body_v1` C blocks
  and typed helpers. The C scaffold supports five lifecycle-driven generators
  and bounded `.prm/.dat` input assets; it is not a JMeter runtime contract.
- Native cookie sessions: empty initial jars by default, with explicit selected HAR
  cookie seeds through `generate --initial-cookie`; no fixed captured Cookie headers.
- Recorded response-header checks, native JMeter extraction for eligible header
  occurrences, and LoadRunner response-header capture.
- Offline [JMeter composition](#compose-independent-jmeter-use-cases) of supported
  static use cases (UCs), each with its own single-user debug entry point.
  Optionally reuse explicitly selected common steps without sharing user state.
- [Transfer one donor Test Fragment](#transfer-one-donor-test-fragment) into the
  prerequisites of a declared JMeter UC, in the receiving user's cookie session.
- External [har2load skill](skills/har2load/SKILL.md): agent-first intake, audited CLI
  preparation, read-only review instructions and cautious JMeter UC transfer guidance.

**Not implemented yet:** overrides of imported HAR group boundaries, automatic filters, expressions,
collection variables, arbitrary regex selectors, arbitrary native component properties,
response-cookie runtime
extraction, complete verified VuGen projects,
runnable bundle export/handoff/redaction,
per-workspace native validation, and replay. Both JMeter and LoadRunner
remain required for the first complete release. Alpha workspaces are not a stable
interchange format. Version `0.30.0a4` writes workspace schema `2.1` with scenario
schema `1.5` by default; declaring a [JMeter business layout](#declared-jmeter-business-layout)
requires an explicit upgrade to scenario `1.6`. Existing `0.2.0a1` workspaces/scenario `1.1` remain readable and support
their previous edits; parameters require an explicit `upgrade_parameters` change.
The previous `0.1.0a1`/workspace `1.0` format is **read-only**. Unknown versions are
rejected; no workspace is silently migrated.
Existing `0.3.0a1`/`0.4.0a1` scenarios 1.2 remain readable/editable with their previous
operations. Target extensions and `agent_code` require an explicit `upgrade_extensions`
change to scenario 1.3. Explicit runtime ABI opt-in additionally requires
`upgrade_extension_runtime` to scenario 1.4. Reads never perform these upgrades;
upgrading never assigns an ABI to existing opaque source automatically.
Existing `0.5.0a1`/`0.6.0a1`/`0.7.0a1` workspaces remain readable/editable for their
previous operations without an upgrade; runtime ABI opt-in requires the explicit 1.4 transition.
Existing `0.8.0a1` workspaces remain readable/editable. Adding `source.initial_value`
requires audited `upgrade_native_inputs` from scenario 1.4 to 1.5. The upgrade
preserves existing declarations and never invents initial values; historical revisions
retain their original schema.
Existing `0.9.0a1` and `0.10.0a1` workspaces remain readable. Cookie generation options require no
schema upgrade and never mutate the model; the generated private report records them.
Existing `0.11.0a1` and `0.12.0a1` workspaces remain readable; composition requires no model migration.

## Install

Requires **Python 3.12+**. The application has **no runtime dependencies**, no
tokenizer downloads, and no JMeter/Java/VuGen prerequisite for preparation.

### Linux / macOS

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install setuptools==80.9.0
.venv/bin/python -m pip install --no-build-isolation -e .
.venv/bin/har2load --help
```

### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install setuptools==80.9.0
.venv\Scripts\python.exe -m pip install --no-build-isolation -e .
.venv\Scripts\har2load.exe --help
```

`python -m har2load` is equivalent to the installed `har2load` entry point. These
are portable installation instructions, not a claim of tested Windows/Linux
compatibility. No `uv` installation is required.

## Agent-first usage

To prepare a later recording session, ask `har2load-record`: “Prepare a start prompt
from `UC2/scenario.md`. Use the same stand as the supplied previous prompt.
I need a HAR and JMX; do not start recording now.” Its [prompt template](skills/har2load-record/references/start-prompt.md)
produces a separate private Markdown file for the next agent, not a browser run.

Give your agent access to [skills/har2load/SKILL.md](skills/har2load/SKILL.md) and its
`references/` and `scripts/` directories, using the skill-loading mechanism of your agent harness.
The skill is distributed separately from the Python wheel: installing `har2load`
does not register a skill in your agent configuration. Its optional script summarizes an
existing CSV JTL; it contains no load runner, installer or model client. Composition is a CLI operation.

Example request (adapt the paths and use your preferred language):

> Use the har2load skill. The HAR recordings are in `./recordings` and the tool is
> at `./.venv/bin/har2load` (or find it in PATH). Prepare JMeter artifacts under
> `./workspaces`. Clarify the relationship between recordings and the desired UC
> layout when it is not already clear; otherwise proceed. Do not run load.

The agent finds/checks the tool, inventories the supplied files, asks only material
questions, imports each selected recording into its own fresh workspace, then uses
analysis/inspection and audited changesets before validation/reporting/generation.
Repeated recordings can support one UC; unrelated UCs can need separate artifacts
or a later common JMX. Filenames and matching URLs are not identity proof. The
agent confirms primary recordings and labels such as `TF_UC1` or `TF_UC1.1` rather
than inventing their meaning. Existing workspaces can also be resumed without import.

For a common JMX with independent debug users, [compose eligible static UCs](#compose-independent-jmeter-use-cases).
At intake, the agent asks once whether to look for reusable steps or keep the UCs separate,
unless you already answered. Requesting one JMX is not permission to look for shared steps.
“No” or no reply means no search and no sharing. If you opt in, the agent shows every
candidate, explains high-confidence matches and asks about uncertain ones; unanswered
or rejected steps stay separate. See the [catalog example and plan format](skills/har2load/references/jmeter-composition.md#select-shared-steps).
To reuse a specific TF from a local manual JMX before a business transaction,
use [donor transfer](#transfer-one-donor-test-fragment), not multi-UC composition.
Copying Test Fragments alone can omit inputs, cookies, initialization and Module Controller references.
For this workflow, use one UC per VuGen Solution; current LoadRunner output remains
a C scaffold, not a complete Solution. Datasets/CSV remain outside the core.

For review only, ask the agent to use the same skill in **read-only review mode**,
providing the workspace, revision and artifact paths. It reports findings without
applying changes, publishing new outputs or executing native code. Native checking
and load/replay need separate explicit authorization. Redaction remains off.

## Manual CLI usage

### Resume work from editable JSON

Use the [selection and author plan recipes](skills/har2load/references/plans.md)
when several decisions must survive a handoff. Plans are optional. `inventory`
creates a route index and an **undecided** draft. Edit `rules`, then `select
plan` compiles the standard `select har` input. Use zero-based original indices
for selection and **imported** indices for authoring.

```sh
har2load inventory annotated.har --output inventory.json --draft choices.json
# Edit choices.json. Review exclusions, redirects and cookie producers.
har2load select plan annotated.har --plan choices.json --output plan.json
# Select, check HTTP compatibility and import as described below.
har2load author init --workspace ws --revision 1 --output author.json
# Fill evidence, rationale, author and explicit changes in author.json.
har2load author check author.json --workspace ws --report preview.json
har2load author prepare author.json --workspace ws --plan-sha256 CHECK_DIGEST --output proposal
```

`CHECK_DIGEST` is `data.plan_sha256`, not the preview hash. Check the proposed
model, recorded matches, timing and `jmeter_preview` separately. A valid
changeset need not be generatable. The compiler accepts HAR-order scenario
1.5/1.6, up to 1 MiB of JSON, 1–32 evidence rows, 1,024 setup operations,
256 variables and 1,024 expanded bindings. It simulates ordered batches,
including history limits, without changing the workspace. Review
`proposal/manifest.json`, then `changes validate` and `changes apply` **one
file at a time** in order. Application is not atomic across batches. Resume
from the manifest, exact files and history, or start a fresh draft on a
different HEAD. Never edit generated proposals or transplant their pins.

Use `--revision N --output NEW.json` instead of paging `summary`, `inspect`,
`inspect-json`, `validate` or `audit bindings`. Both inspection commands
also accept `--index N` instead of `--exchange ID`. The `field-map` section
sketches selected JSON with local typed equality aliases, not proven
correlations. Export does not remove analyzer limits. Full views are limited
to 32 MiB; they and the plans may contain credentials. Keep them private.

`har2load verify delivery --workspace ws --revision N --bundle generated --saz review.saz`
checks the actual native-editable JMeter files and deterministic SAZ re-export
against the same capture. Supply matching SAZ flags and provenance options.
Inspect warnings even on success. `--output NEW.json` includes all review
and audit rows. This is not a replay or a GUI test.

### Inspect arrays, repeated requests and the generated tree

These commands replace routine JSON and XML filtering. Omit `--output` to
inspect a summary without writing files. Use the actual pinned revision
and zero-based final HAR indices. Output files contain private evidence.

```sh
har2load inspect-array --workspace ws --revision 2 --index 5 --pointer /content --output array.json
har2load suggest loops --workspace ws --revision 2 --output proposals.json
har2load suggest polling --workspace ws --revision 2 --output polling.json
har2load jmx structure generated/jmeter/scenario.jmx --output structure.json
har2load review issues --workspace ws --revision 4 --bundle generated --output issues.json
```

- `inspect-array` distinguishes missing keys from nulls, counts distinct
  scalar values and identifies later JSON, form and query matches. Join
  `scalar_groups` to `matches` by local `group_id`. Presence on every
  recorded row is not a live contract. Check ambiguity and partial coverage.
- `suggest loops` searches simple response paths and adjacent JSON POST
  sequences before authoring their bindings. Use `--index N` and optionally
  `--pointer /items` to narrow the search. Review `candidates[].proposal`
  before copying into `layout.row_loops`. Multiple hypotheses may overlap.
  Search is bounded (1,000 exchanges, 2,048 arrays, 128 candidates, 16 MiB
  of repeated evidence checks and a work budget). Skips and limits are
  reported. Absence of a proposal does not rule out a loop.
- `jmx structure` reads a bounded local JMX (8 MiB), without any workspace.
  It lists physical nodes, module routes, extractor placement, UDV keys,
  counters and possible variable links. Optionally pin `--donor-sha256`.
  This is lexical analysis, not a runtime or scope check.
- `review issues` works before generation too. Supply `--bundle` for
  generation diagnostics and add the delivery provenance options for
  original indices. The first 32 findings appear on stdout without file
  output. Timing, equality, unresolved representations, capture gaps and
  contradictory body metadata are separate findings. External input uses
  are not failed extractions. Inspect the counts even on exit 0.

See [focused analysis](skills/har2load/references/plans.md#focused-analysis)
for the workflow and limits.

### Wait for an asynchronous operation

Use `suggest polling` to find adjacent repetitions, not to authorize them.
Check the trigger and operation ID, distinguish automatic status checks
from background refreshes and manual retries, and confirm the delay and
terminal conditions. `--index N` starts at a specific first status check.
Only the private file includes `candidates[].hypothesis`. Missing delay or
condition means a human decision is needed. No hypothesis is applied.

For ordinary editable JMeter, declare
[`layout.polling_loops`](skills/har2load/references/plans.md#wait-for-completion)
and bind the operation ID to **every** recorded consumer. Creation stays
outside the While Controller. One attempt contains 1–8 ordered HTTP requests;
a Constant Timer delays just the first request of every attempt, including
the first attempt. The last response supplies the decision. Delay and maximum
attempts (default 30) are independent per loop in `UDV Inputs`, e.g.
`ExportDelayMs` / `ExportMaxAttempts` and `ImportDelayMs` / `ImportMaxAttempts`.
Polling uses a short `__jexl3` condition with the While Controller's own
zero-based index, not a Counter or a reset preprocessor. At index zero it
ignores a previous iteration's status, but still requires the preceding
sample to have passed. The expression reads the live status via `vars.get`;
response text is not interpolated into code. Row loops keep their Counter.

Start from the recorded states and confirm their meaning with the engineer.
For simple string status equality the default is one JSON Extractor, no
JMESPath and no Response Assertion. For `Export` it writes `exportStatus`
with default `ERROR_exportStatus`; the While condition reads the same name.
A missing match retries up to the
limit. Typed or compound rules can require JMESPath. Do not invent a
`fail_when` rule. By default the limit stops polling without turning an
otherwise successful sample red. Explicit `assert_outcome: true` requests
the stricter business assertion, including failure on timeout.

An intermediate HTTP 202 needs no exception. If a recorded 404 is expected
while waiting for a 200, confirm it before setting `"allowed_http_codes":[404,200]`.
Only then does a code assertion replace native status handling on the
decision request (main sample only, Response Code, Ignore Status, Contains
and Or, one row per code). Use `["2xx",404]` only for the whole 2xx class.
`["2xx","4xx"]` allows **all** client errors there, including authentication
errors; never infer that policy from a single example. No 5xx exceptions.
The Thread Group error policy still applies after exit. Verification of
0.30.0a1/a2 artifacts preserves their original controllers and assertions.

Review `polling_checks` in the private `author check --report` and
`verify delivery --output` files. The physical JMX uses one sampler per
slot; the source map and SAZ retain every recorded request. This is offline
evidence, not a native execution test. No polling translation for LoadRunner.

### Repeat one or more JSON POSTs per response row

When a list drives repeated requests, prefer an explicit
[`layout.row_loops` declaration](skills/har2load/references/plans.md#one-request-per-returned-row)
over numbered scalar declarations. The compact author plan uses the producer
index and an inclusive interval immediately after it. Keep every exchange
in the layout, workspace and SAZ. `author check` validates the complete
recorded row-to-request correspondence; native lowering also requires
identical URLs, headers and sampler settings across iterations of each
request slot, all inside one controller scope.

For required columns, JSON Extractors use Match No. `-1`, not concatenation.
A Loop Controller reads `${room_matchNr}`. Its first child is a native
Counter, starting at 1 with increment 1, independent per user and reset on
each Thread Group iteration. With `"counter":"photoCount"` the sampler
reads `${__V(room_${photoCount})}`. The default name is the loop name
plus `Count`. It does not reset on arbitrary re-entry within one Thread
Group iteration. Historical 0.28 bundles retain their original index lookup
when verified. If a column is optional, independent wildcard results can have
different lengths. Instead, a native JSON JMESPath Extractor produces one
complete request object per row, omitting the optional key when absent.
The controller then counts these objects. No generated script is involved.

For 2–8 ordered requests per iteration supply `requests` instead of the
outer `fields` and `constants`. Each template has its own fields and
constants. The same row counter is used for A1, B1, then A2, B2, etc.
This JMeter-only layout supports at least two rows and up to 1,000 recorded
requests per loop, simple dot paths, 1–8 string IDs per template (one
optional at most), and boolean constants. It
preserves JSON meaning, not object formatting. It is not a general collection
binding. Do not mix other consumers or response processing into a folded
request. `verify delivery` reports physical samplers and logical exchanges
separately. Each logical locator records the template, one-based row and slot.
The recorded size is not a live limit. Live response shape, optional field
semantics, skipped producers and JMeter execution still require validation.

### Select a load copy and trace the generated samplers

`select har` is a pre-import operation, not a heuristic filter. For a commented
SAZ select from the verified `annotated.har`, so the approved step labels survive
both selection and any later HTTP/1.x conversion. See the [all-session acceptance
check](skills/har2load/references/cli.md#accept-a-commented-saz). Pin the source
SHA-256 and explicitly decide every source entry. For a three-entry example:

```json
{"schema_version":"1.0","source_sha256":"REPLACE_WITH_EXACT_LOWERCASE_SHA256","index_base":0,
 "decisions":[{"start":0,"end":0,"action":"exclude","reason":"reviewed"},
              {"start":1,"end":2,"action":"keep","reason":"business"}]}
```

```sh
har2load select har annotated.har --plan plan.json --check
har2load select har annotated.har --plan plan.json --output selection
har2load import selection/selected.har --workspace ws
har2load generate --workspace ws --target jmeter --output generated
har2load review exchanges --workspace ws --bundle generated --source annotated.har --selection selection
```

Ranges are inclusive and zero-based; only `keep` and `exclude` are supported.
Retained entries are copied without reserialization. Compare the preview hashes
with publication. The last file, `selection-map.json`, records the exact plan and
`source_indices[derived_index]`. Never reuse a directory or pass an unverified map
through a subsequent protocol conversion. Review the bounded `session_review`
examples before publishing: excluding a redirect or cookie producer may affect
later kept requests, but neither proves a broken session or the cause of an HTTP error.

`review exchanges` reads the **bundle revision**, verifies file hashes and joins the
source map and XML by `Har2Load.exchange_id`, even when sampler names repeat. Without
verified provenance, only the imported index is known. After a selection and
conversion, add `--before-http1 selection/selected.har` to the example above:
both transformations are reproduced before reusing original entry indices.
Use `--output NEW.json` for the whole review or continue with
the returned `--offset`, `--limit` and `--review-pin`. The private rows explain
structure, not actual traffic. Request maps identify the sampler; bound fields
are compared with the pinned model's expected literal or reference. Recorded
extraction checks expose statuses, not values. For 0.20.0a4/a5 JSON bindings the
older rendering policy cannot be verified; review refuses rather than applying
the current token rules retroactively. See the [skill recipes](skills/har2load/references/cli.md#explicit-selection-and-exchange-review)
for Windows commands and the read-only summary of an **existing** CSV JTL.

### Check a mixed-protocol HAR before import

```sh
har2load convert http1 capture.har --check
har2load convert http1 capture.har --output capture.http1.har
```

Use the first command before authoring correlations. It checks recorded versions
and pseudo-headers independently, including HTTP/1.x rows with pseudo-headers
and HTTP/2 rows without any. The second command produces a separate HTTP/1.1
representation, not an observed HTTP/1.1 session. It does not negotiate a
protocol, replay requests, filter entries or fill missing response bodies.
The checked pseudo-fields must agree with the captured method, URL (including
query), authority and status. Repeated ordinary headers such as `Set-Cookie`
remain separate. Inspect indexed blockers and body warnings separately: an
unsupported required conversion does not publish a partial HAR, and a
representable request is not proof its response body was captured.

Choose the original or the new file **before** importing. Different bytes give
different exchange IDs. If a derived capture changes later, keep the old
workspace; reimport, reconcile original indices and request meaning, then
validate a new changeset rather than substituting a digest in old IDs.

### Optional: label business steps before import

`annotate` writes step labels into a **new full HAR**. It does not record a browser,
infer business steps, remove static resources/analytics, or change the original.
You can still import an existing HAR directly. Create a UTF-8 JSON step map; replace
the digest placeholder with the SHA-256 of the exact source bytes:

```json
{"schema_version":"1.0","capture_sha256":"REPLACE_WITH_RAW_HAR_SHA256","steps":[
  {"label":"01 · Sign in","entries":[0,1]},
  {"label":"02 · Open catalog","entries":[3]}
]}
```

```sh
har2load annotate capture.har --steps steps.json --check
har2load annotate capture.har --steps steps.json --output capture.annotated.har
har2load import capture.annotated.har --workspace workspaces/labeled
```

Indices are zero-based positions in `log.entries`, **not** a sorted workspace view.
An entry must not be assigned twice. Give each step a distinct nonblank single-line
label (up to 256 characters); up to 4096 steps, map up to 1 MiB, input/output up
to 64 MiB each. Only assigned `entry.comment` properties may change: a missing or
empty comment can be set, an identical one kept, and any conflict blocks the
whole operation. Unassigned entries, bodies, extensions and original order remain
intact. Import groups consecutive equal labels in scenario order, so interleaved
steps can form multiple groups. Different output bytes imply different capture
and exchange IDs; do not reuse changesets pinned to the original capture.

`--check` performs the render without writing; both modes report hashes and counts,
not labels or payloads. Output requires a new path, an existing parent directory
and a filesystem supporting hard links (complete-file publication, no overwrite).
The derived HAR is **private and unredacted**. Its comments supply step labels;
use the separate export below for Fiddler Classic's native colour marks.
If staging cleanup fails **after** publication, `ANNOTATION_CLEANUP_INCOMPLETE`
means the output exists. Verify its hash against `--check` and inspect the private
directory before cleanup. Annotation is not a workspace import preflight: import
also has separate model and metadata limits.

To **record a new browser UC**, use the separate [har2load-record skill](skills/har2load-record/SKILL.md).
Use one stock Playwright MCP, your own fresh isolated `about:blank`
context and the skill's local Node CLI (not part of the Python wheel). No MCP
configuration changes are needed. Follow the
[capture recipe](skills/har2load-record/references/capture.md) from one trusted
local project directory. The recorder needs write access, not an owner-only
directory or private ACL. On Windows the recorder runs in Node.js without
PowerShell. Use a writable local folder without redirected paths. Unlike the
standalone Python `annotate` command, recording does not require hard links.
Before navigation, run the installed file from
`bootstrap-path` in MCP by filename. Start with `--output-dir NEW_DIRECTORY`
for a fresh recording folder. Pass the trusted CLI's returned `mcp_action.code`
directly to MCP. Require the matching ID and `recording` from MCP before
navigating. No additional CLI command is needed. No action scripts are loaded from
the results. Choose access appropriate for the traffic; HAR files are unredacted.
With one unfinished recording in the project, omit `--id`. For parallel
recordings, use `list` and specify the full recording ID or a unique prefix
of 6–32 lowercase hex digits, e.g. `--id a1b2c3`. `start` still needs the
full browser context ID. `step "Next step"` commits
the boundary in one CLI call using the local clock shared with MCP. No
separate MCP action or acknowledgement is needed for a step. Verify
`recording`, step number, label and any TF before the UI action. To abandon a
recording, run `abort`, execute its MCP action and verify the matching ID and
`aborted` in its result. The local marker records cancellation even if no
other command runs. `status`, `steps` and `list` read markers without writing.
After verifying the business result and draining finite
responses, execute the `prepare-close` action **before** closing the context.
Immediately run `finish` to acknowledge the stop, pin `raw.har`, audit bodies
and annotate. For start, stop and abort, bootstrap attempts to save only a synthetic
receipt marker in a private local file via a disposable offline context with no
pages. It never exports the recorded context's storage. If `local_receipt`
is false or the CLI reports `RECEIPT_REQUIRED`, pass `--receipt RECEIPT`
with the exact matching value: start on the first `step`, `prepare-close`
or `abort`; cancellation on `abort --id REC`; stop on `finish`.
Check `recorded` or `review_required`,
then close only your own tab/context. Retry `finish --id REC` without a
receipt once the raw bytes are pinned. `finish` creates `manifest.json`
exclusively and checks its contents. A crash can leave a partial file; its
presence alone does not mean success. If verification fails, preserve the
directory rather than deleting or replacing the manifest.

Finish active recordings before replacing the recorder. Unsupported journals
are rejected, not migrated.

On finish, review the private full HAR, its digest-pinned display map and the
annotated copy where available. A step label says when a request **started**,
not which click caused it; ambiguous requests stay in the HAR. The recording agent
writes `capture-notes.md` beside it with the observed UI result, corroborating HAR
entries and open questions. The local body checker ships with the skill, not the
Python wheel. Offline preparation never starts a browser or authorizes a live run.

### Optional Fiddler Classic review copy

The export command can be used independently. For a JMX delivery with the
authoring skill, however, the SAZ is required: export the exact final HAR
imported into that JMX workspace (after any selection/conversion). A separate
full-capture preview is optional and cannot stand in for a different input.

```sh
har2load export saz FINAL.har --check
har2load export saz FINAL.har --output review.saz
```

Open `review.saz` directly in Fiddler Classic. No browser, workspace, proxy, replay,
or online converter is used. Retain the original HAR: a SAZ is a **decoded viewing
copy**, not a TLS packet capture. All entries stay in source order. Distinct nonblank
`entry.comment` values are the step keys, in order of first appearance. Their text
colours cycle Red → Blue → Gold → Green → Orange → Purple → Red; repeated labels
keep their colour. Unlabelled rows get no mark. To colour background traffic with
its interval, annotate it before exporting; the exporter does not infer steps.

The initial exporter supports HTTP(S) with HTTP/1.0 or HTTP/1.1 messages, embedded
text and supported base64 response bodies. It writes the bytes represented by the
HAR, not gzip/chunk framing; headers and byte lengths must describe the review
representation. It never fetches missing data. Fiddler timestamps are estimates
derived from HAR timings, not measured proxy phases. HTTP/2, tunnels and unsupported
or ambiguous representations are not silently downgraded.

**Check coverage, not just exit status.** For unavailable response bodies that can
be represented as gaps, the session remains in the archive with a synthetic
`X-Har2Load-Body-Status: unavailable` review header. `completed_with_diagnostics`
reports the count and first 32 zero-based source indices; `har2load-review.json` in
the SAZ lists every affected index. Such a session is not evidence of an empty
server response. Blocking issues report the entry and reason without echoing
headers or payloads; do not use a partial copy to assert business completeness.
Missing required request payloads, unavailable responses with a known positive
decoded size, cookie name/value pairs not accounted for by the recorded HTTP
headers, and conflicting MIME/form representations can block export rather than fabricate
bytes. Text with unsupported charset is not re-encoded by guesswork. HAR
`encoding: "base64"` is distinct from HTTP compression; uncertain already-coded
binary payloads are not opportunistically decompressed.

**Incomplete browser captures:** keep the HAR unchanged. For an explicitly
qualified viewing copy, use `--capture-review` on both invocations:

```sh
har2load export saz final-http1.har --capture-review --check
har2load export saz final-http1.har --capture-review --output review.saz
```

The default remains strict. In capture review, usable embedded response bytes
take precedence over unreliable transfer-size metadata; raw cookie fields are
not rebuilt from cookie arrays. A response with a known status but missing body
retains its status and is marked unavailable. A failed request with no recorded
HTTP response stays in order as a request-only session, without a fabricated
HTTP status line. Check both `missing_response_body_count` and
`missing_response_count`. The archive's `har2load-review.json` records those
two sets of indices separately and lists per-entry qualifications in
`issues_by_entry` (zero-based). Step comments remain unchanged. Review is not
replay, repair, or validation that the business action completed.

Fiddler Classic compatibility: the exporter recognizes the empty MIME/text
placeholder on a demonstrably bodyless GET and an explicitly zero-byte response.
When both the response header and HAR MIME metadata contain the same pair of
identical bare media types, the exporter uses that type to interpret the body
without rewriting the captured header. Conflicting types are not guessed.
Quoted cookie values must agree including quotes. For a bare first token in a
`Set-Cookie` header, Fiddler can mirror the token as both metadata name and value;
the original header is kept verbatim, not rewritten as a fabricated pair. An
URL-encoded form recorded **only** as parameter rows is not raw request text.
When a reconstructed **review copy** is acceptable, add `--reconstruct-forms`
to both `--check` and `--output`. This allows bounded params-only URL-encoded POSTs
with plain string fields, preserves their order, duplicates and empty values, and
checks the canonical encoding against the form pairs and known lengths. It does
not reconstruct uploads, override conflicting text, or guarantee original byte
spelling. Only rebuilt sessions receive the `ui-customcolumn` note; step comments,
colours and raw HAR remain unchanged. `har2load-review.json` records their zero-based
`reconstructed_form_indices`.

Limits: HAR up to 64 MiB; before parsing, at most 500,000 JSON string/structural
tokens and 128 nesting levels; 1–10,000 sessions, at most 128 MiB of expanded archive
members. Individual embedded bodies are limited to 16 MiB, or 32 MiB for
response bodies in `--capture-review`. HTTP fields are
bounded ASCII: at most 1,000 per message, 64 KiB per name/value and 1 MiB total.
Non-ASCII human-readable response text can be represented as UTF-8 bytes; the
ASCII restriction is for the HTTP field block, not the body. `--check` renders
and hashes without writing; `--output` requires a new
file in an existing directory supporting hard links. The SAZ is private and
unredacted. If cleanup fails after publication, check the existing file against
the `--check` SHA-256 rather than overwriting it.
If cleanup instead fails **before** publication, no final file was published by
this attempt, but private staging data may remain in the destination directory.

### Import and inspect

Examples below assume the virtual environment is activated, or that `har2load`
is replaced by its full path above.

```sh
mkdir workspaces
har2load import capture.har --workspace workspaces/demo --step-gap-seconds 5
har2load summary --workspace workspaces/demo --offset 0 --limit 20
har2load inspect --workspace workspaces/demo --section groups
har2load inspect --workspace workspaces/demo --section diagnostics
```

Copy an exchange `id` from summary to inspect it:

```sh
har2load inspect --workspace workspaces/demo --exchange EXCHANGE_ID --section request
har2load inspect --workspace workspaces/demo --exchange EXCHANGE_ID --pointer /request/queryString
har2load inspect --workspace workspaces/demo --exchange EXCHANGE_ID --section response-body --offset 0 --limit 4096
```

For JSON structure and binding evidence, avoid reconstructing `inspect` fragments:

```sh
har2load inspect-json --workspace workspaces/demo --revision 2 --exchange EXCHANGE_ID --side response
har2load inspect-json --workspace workspaces/demo --revision 2 --exchange EXCHANGE_ID --side request --pointer /items/0
har2load inspect-json --workspace workspaces/demo --revision 2 --exchange EXCHANGE_ID --side response --pointer /settings --decode-string
har2load audit bindings --workspace workspaces/demo --revision 2 --limit 50
```

`inspect-json` selects a JSON body or subtree, not a pointer into the HAR envelope.
It lists immediate child keys/indices, types and container sizes without leaf
values. Keys may themselves contain sensitive data. Use `--decode-string` to
parse a selected JSON string once: `inner_pointer` is relative to that decoded
document. Repeat with `--inner-pointer /0` to inspect its first array item.
Reading does not create bindings. To edit a scalar inside that string, declare
`location: {"area":"request_json","pointer":"/settings","inner_pointer":"/0/id"}`
on the request binding. The first pointer selects the string; the second
addresses exactly one decoded document. Sibling bindings are independent.
Never bind their containing string at the same time. Neither bulk matching
nor ordinary JSON pointers implicitly descend into strings.
`audit bindings` checks all declared destinations against recorded extractions,
including decoded query/form and individual path segments. Its overall counts
(`equal`, `different`, `unverified`) and timing counts are independent of page
size. External, authored and pooled values cannot be inferred. Deliberate
transformations can differ. Equality and ordering do not prove causality,
completeness or native execution. Both commands are read-only; paginate
with row offsets and the same revision, default 20 and maximum 50 per page.

- The destination must **not exist**; its parent must exist. Existing directories,
  even empty ones, are never overwritten. Captures are limited to 64 MiB.
- Summary uses scenario order and deliberately omits URLs, headers, comments and
  body text. Its default page is 20 entries, maximum 100.
- Inspect returns an envelope containing a fragment in `data.content`. For
  `format=json-text`, concatenate fragments and then parse the resulting JSON;
  a fragment is not necessarily a complete JSON document. `format=text` is an
  interpreted body view, not a claim about original wire bytes.
- Offsets/limits count **characters**, not UTF-8 bytes. The maximum fragment is
  4096 characters, and the CLI enforces a 64 KiB response cap. Follow
  `continuation` until it is null, including its `revision` as `--revision` on
  subsequent reads. This pins the view even if another writer publishes changes.
  All fragments include the capture digest.
- `--pointer` is an RFC 6901 JSON pointer relative to the selected JSON section;
  `~1` addresses `/`, and `~0` addresses `~`. Body views do not accept pointers.
  Pointers are limited to 256 characters so metadata cannot exhaust the response
  budget. For longer property names, read a shorter parent or the whole entry in
  chunks instead; reducing the fragment size does not shorten a pointer.
- A body without a decoded text view returns `content: null` with availability
  metadata and a separate `view_status`, not an invented empty body. Recorded
  binary/unsupported text can be `present` without a usable decoded view. Plain
  or valid base64 empty bodies are `empty` regardless of MIME. An unknown encoding
  with an empty recorded string is not assumed to describe an empty decoded body.
  Inspect the raw entry for recorded data.
- `validate` never includes extracted values in its default output. To inspect
  private recorded values explicitly, use `inspect --section extraction-checks`.
  If validation diagnostics are truncated, follow `diagnostics_continuation`
  (section `validation-diagnostics`) with its pinned revision.
- Import/summary include at most ten diagnostics. `diagnostic_count` and
  `diagnostics_continuation` identify remaining diagnostics; inspect that section
  to page through all of them. Top-level `truncated` also reflects this omission.
- Logs are off by default; `har2load --verbose import ...` enables value-free
  progress messages on stderr. Successful operations and expected errors produce
  JSON on stdout; help and version are plain text.

Exit codes: `0` operation completed (possibly with source diagnostics), `2` bad
input/arguments/limits, `3` invalid or unsupported workspace/changeset,
`4` existing destination, busy workspace, stale revision or reused change ID,
`5` I/O failure, `1` unexpected internal failure. Import succeeds for
diagnosable incomplete entries; this does **not** certify an executable scenario.
For `compose jmeter`, an existing output directory, composition size limit or
blocked source/range returns `3`; use the diagnostic code to distinguish these
from a stale source pin. Malformed sharing plans and repeated plan flags return `2`.

## Revisioned changes

First inspect group IDs, source locations and the original conflicts:

```sh
har2load inspect --workspace workspaces/demo --section groups
har2load inspect --workspace workspaces/demo --section conflicts
har2load inspect --workspace workspaces/demo --section scenario
```

Create a private `edit.json` changeset. Replace the illustrative IDs below with
actual IDs from your workspace, and use its current `scenario_revision` as
`base_revision`. Evidence locations are RFC 6901 pointers relative to an exchange.

```json
{
  "schema_version": "1.0",
  "change_id": "name-checkout-step",
  "base_revision": 1,
  "author": "local-user",
  "rationale": "Use a reviewed display name for this recorded step.",
  "evidence": [{"exchange_id": "EXCHANGE_ID", "location": "/request"}],
  "operations": [
    {"op": "rename_group", "group_id": "GROUP_ID", "name": "Checkout"}
  ]
}
```

```sh
har2load changes validate edit.json --workspace workspaces/demo
har2load changes apply edit.json --workspace workspaces/demo
har2load changes history --workspace workspaces/demo --offset 0 --limit 20
har2load inspect --workspace workspaces/demo --section history
har2load inspect --workspace workspaces/demo --section groups --revision 1
```

`validate` writes nothing. It checks the changeset, evidence existence and the
supported model contracts, **not** HTTP correctness or target readiness. `apply`
rechecks the current revision under an exclusive writer lock and publishes all
operations as one new revision, or none. Validation is a preview, not a reservation;
another writer or storage limits can still prevent a later apply.

Supported operations (unknown keys/operations are rejected):

| Operation | Required fields beyond `op` | Effect |
|---|---|---|
| `rename_group` | `group_id`, `name` | Change display name, not identity/order/boundaries |
| `reset_group_name` | `group_id` | Restore the original captured/heuristic name, even if long |
| `resolve_representation` | `exchange_id`, `location`, `representation` | Record an explicit source choice |
| `clear_resolution` | `exchange_id`, `location` | Remove a choice as a new, audited change |
| `upgrade_parameters` | none | Explicitly upgrade scenario 1.1 to 1.2 within a revision |
| `upgrade_extensions` | none | Explicitly upgrade scenario 1.2 to 1.3 within a revision |
| `upgrade_extension_runtime` | none | Explicitly upgrade scenario 1.3 to 1.4 without assigning an ABI to existing source |
| `upgrade_native_inputs` | none | Explicitly upgrade scenario 1.4 to 1.5 without inventing initial strings |
| `upsert_variable` / `upsert_extractor` / `upsert_binding` | `variable` / `extractor` / `binding` | Add or replace a complete typed declaration |
| `remove_variable` / `remove_extractor` / `remove_binding` | `id` | Remove a declaration without cascading deletion |
| `upsert_code_block` / `upsert_helper` | `block` / `helper` | Store a complete opaque target declaration and derive its source digest |
| `remove_code_block` / `remove_helper` | `id` | Remove without cascading; reject dangling contracts |

Representation choices must refer to an actual original conflict:

| Conflict `location` | Allowed `representation` |
|---|---|
| `/request/queryString` | `url` or `queryString` |
| `/request/postData/params` | `text` or non-file `params` (multipart reconstruction unsupported) |
| `/request/postData/mimeType` | `mimeType` or `header` |
| `/response/content/mimeType` | `mimeType` or `header` |

A `header` choice also requires `header_index`, the **absolute zero-based index**
in that side's headers array; the selected header must be Content-Type. That field
is forbidden for other choices. Other conflict locations remain visible but do
not have a supported selection operation yet.

Selections do not alter `capture.har`, rewrite requests, or certify equivalence.
Raw inspection and original diagnostics remain unchanged. The scenario and
`inspect --section conflicts` distinguish `unresolved` from `selected`; summary
counts both. Future serializers must honor these choices and separately check
capabilities. `author`, rationale and evidence are declarations, not authenticated
identity or proof that the decision is correct.

### One recorded ID, many consumers

After defining an extractor and its variable, use the **variable ID**, not a
captured secret or `${reference}`. The tool obtains the recorded string or
integer from that variable's extraction check. One rule can cover a hundred
later requests. For agent handoff, keep intent, evidence and output in **three
separate files**. For example, save this as `bindings-plan.json`:

```json
{
  "schema_version": "1.0",
  "workspace": "WS",
  "base_revision": 2,
  "rules": [
    {"variable_id": "var_order", "purpose": "Reuse the new order ID", "exclude": []}
  ]
}
```

```text
har2load bulk check bindings-plan.json
har2load bulk check bindings-plan.json --report bindings-review.json
har2load bulk prepare bindings-plan.json --review bindings-review.json --output new-bindings.json
har2load changes validate new-bindings.json --workspace WS
har2load changes apply new-bindings.json --workspace WS
har2load generate --workspace WS --revision 3 --target jmeter --check
```

`bulk check` writes nothing unless given `--report FILE`. Stdout stays a JSON
summary; the optional report is an ordinary indented UTF-8 JSON file with
`summary`, `inputs` and **all** `rules[].sites`, not just the first page.
`summary.can_prepare` is the readiness signal; a completed check can report
conflicts. Relative workspace and artifact paths in these two commands resolve
from the plan's directory. Existing files are never replaced. Paths and operator
notes may be sensitive; keep the artifacts local.

When `orderId` and `page` both contain `1`, copy the unrelated `site_id` into
that rule's `exclude` array as `{"site_id":"site_…","reason":"Pagination"}`.
Check again with a **new report filename**. `prepare` reads current HEAD,
recomputes the result, and requires byte-for-byte equality with the saved
report. Edited report formatting or plan notes also invalidate the old review.
This detects drift, not engineer identity. Only `changes apply` edits the
workspace. The older `bulk bindings --variable … --check` remains available
for ad hoc paged inspection.
Check timing separately: a request later in HAR order may start before its
producer finishes, or timestamps may be missing. Neither a lexical match nor
ordered timestamps establish that the consumer needs this ID.

JSON scalars, path IDs, GET/POST query and POST URL-encoded form values match as
whole values. In supported `text/*` bodies the command can bind repeated
literal substrings separately. Request headers, unsafe path IDs and partial
structured values are not automatically replaced. An empty literal never inserts
text. For `aa` in `aaa`, overlapping candidate ranges conflict; exclude one
before accepting. Review unsupported matches
and unscanned coverage before setting the plan's optional `"allow_partial": true`
(`--allow-partial` with the flag-based interface). Competing bindings must
be resolved, even when partial coverage is accepted. A resource cutoff that
could hide more competing locations blocks publication; `--allow-partial` is
not an override for conflicts or a truncated match set. Preview lists rule/site
counts separately from distinct selected requests. `--output` writes a new
model changeset, not a modified capture or JMX. The ordinary generation check
is still required; an accepted location is not proof of native runtime behavior.

### Changeset rules and limits

- `change_id`: 1–64 ASCII letters/digits/`_`/`.`/`-`, starting with a letter/digit.
  Repeating **the same document and ID** returns its original `applied_revision`
  without creating another revision, even after later edits. The response's
  `scenario_revision` describes the current snapshot. Reusing an ID with different
  content is a conflict; a new change against a stale base is also a conflict.
  Stale/reused-ID errors include the workspace ID and revision observed at rejection,
  including the under-lock recheck. That revision is not a promise that no later
  writer has committed; inspect it before preparing a new changeset.
- `author`: nonblank, up to 128 characters; `rationale`: nonblank, up to 4096.
  Require 1–32 existing evidence references and 1–100 operations (up to 1024
  when every operation is `upsert_binding`). `base_capture_sha256` and
  `base_model_sha256` are optional together for hand-authored changes, and
  included in bulk binding proposals to prevent applying to other inputs. Pointers are
  limited to 256 characters; new display names to 256. Changeset input: 1 MiB.
- Undo is another changeset with a **new ID and current base revision**; no
  history rewriting or generic rollback command exists. Restore an earlier name
  with `rename_group`, its captured default with `reset_group_name`, or clear/replace
  a representation selection. To undo a bulk proposal, use the binding IDs from
  the applied changeset and first check for intervening edits. Remove only
  bindings still owned by that change, with at most 100 `remove_binding`
  operations per changeset. Re-read HEAD and validate before each batch;
  recovery across batches is not atomic.
- History metadata is paginated; full author/rationale/evidence/operations are
  available through bounded `inspect --section history`. They are private data.
- Group membership/order, source IDs, timing settings and execution/target states
  remain fixed in this slice. Arbitrary JSON patches or code execution are not accepted.

## First generation profile: static requests and literal bindings

```sh
har2load generate --workspace workspaces/demo --check
har2load generate --workspace workspaces/demo --target jmeter --check
har2load inspect --workspace workspaces/demo --section materialized-requests
har2load generate --workspace workspaces/demo --output workspaces/generated-r3 --revision 3
har2load inspect --workspace workspaces/demo --section generation-diagnostics
```

`generate` requires either `--check` (render and check in memory, no writes) or
`--output NEW_DIRECTORY`. `--target` is `both` by default, or `jmeter`/`loadrunner`.
Both modes are offline and **never execute, compile or natively load artifacts**.
For literal-only models the profile is `static_literals_v1`, not the complete product
support matrix. Models with extractors/nonliteral declarations select the runtime
profile described below (and may be blocked by its capability checks).

Supported inputs are HTTP/HTTPS GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS, ASCII URLs,
ASCII headers, and bounded UTF-8 JSON/text/URL-encoded request bodies. Selected
URL/queryString, text/params and Content-Type/mimeType representations are respected;
unresolved request conflicts block generation. Response-only conflicts remain in
the evidence report but do not block this request-only profile.

Literal variables may be bound to exact request locations. JSON bindings retain
scalar types and decimal precision; only the selected scalar token is replaced.
Unbound body bytes and unaffected query/form occurrences retain their
recorded spelling. A path replacement is encoded as one segment. Selected HAR query
and form arrays preserve order, duplicate names and empty values. Text replacements
use the recorded character spans. Raw HAR bytes and scenario revisions never change.

These immutable constants are **folded at preparation time**, not emitted as runtime
variables/lifecycle processors. Reports explicitly mark folded variables/lifecycle
actions and map each binding to the generated request component. Literal values are
therefore not populated as named runtime variables in Debug Sampler. Any external,
generated, extracted or agent-code variable, and even an unreferenced extractor,
blocks this static profile rather than silently dropping its contract. Code/helper
declarations select runtime lowering even without variables or bindings. Opaque
declarations without an explicit supported ABI block only their affected target.

Managed-header policy `managed_headers_v1` omits Host, Content-Length, Connection,
Keep-Alive, Transfer-Encoding, TE, Trailer, Upgrade, Proxy-Connection and fields named
by Connection. Every omission is listed in materialization decisions; binding to
an omitted field is rejected. Native clients manage transport framing. Selected
Content-Type is retained or supplied from the chosen body metadata; no response
Content-Type is substituted for it. URL fragments are explicitly omitted as
non-HTTP data. Captured Authorization/Proxy-Authorization headers remain rejected.
Recorded Cookie headers and request cookie arrays are omitted under
`native_cookie_jar_v1`: normal scenario authentication and the native jar manage
the session. Omissions are recorded, and `GENERATION_COOKIE_AUTH_UNVERIFIED` warns
that session availability is not proven. Malformed cookie-array shape and bindings
to a managed Cookie header remain errors.

Missing bodies are not invented. POST/PUT/PATCH without postData need explicit
`bodySize: 0`; a positive known body size without data is blocked. Multipart/file
uploads, compressed request bodies, non-UTF-8 body encodings, invalid header data,
and unknown methods are unsupported. This deliberately conservative alpha may
reject real captures that later profiles will support.

### Native cookie sessions and optional initial cookies

By default, JMeter has an enabled **empty HTTP Cookie Manager** and LoadRunner uses
its native cookie jar. The actual login flow should obtain fresh server cookies.
Recorded request cookies are neither copied into initial configuration nor replayed
as fixed headers. Har2Load does not invent a missing login flow or infer that a
recorded session is still valid. Authorization header handling remains separate.

To deliberately bootstrap a jar, select individual entries from the immutable HAR:

```sh
har2load inspect --workspace workspaces/demo --exchange EXCHANGE_ID \
  --section entry --pointer /response/cookies

har2load generate --workspace workspaces/demo --revision 2 --check \
  --initial-cookie 'EXCHANGE_ID:/response/cookies/0'

har2load generate --workspace workspaces/demo --revision 2 \
  --output workspaces/cookie-seeded-r2 \
  --initial-cookie 'EXCHANGE_ID:/request/cookies/0' \
  --initial-cookie 'OTHER_EXCHANGE_ID:/response/cookies/1'
```

Replace the placeholder IDs with exact IDs from `summary`; indices are zero-based.
`--initial-cookie` is repeatable, at most 256 selections. It accepts only explicit
`/request/cookies/N` or `/response/cookies/N` array entries, not a Cookie/Set-Cookie
header, name-only matching, or an implicit "all cookies" import. Duplicate selections
and duplicate `(domain, name, path)` identities fail rather than choosing a winner.
An invalid selection fails before publication. No secret value is passed on the CLI.

Selection is a **generation option**, not a model edit. Repeat the same flags and
revision to reproduce it. The generated private report retains values, source
exchange/area/index, attributes and inference flags; ordinary output exposes only
policy/counts. Raw HAR and historical model revisions remain unchanged. Redaction
is off: seeded JMX/C and private reports contain the selected values.

The bounded selection profile preserves name/value, effective domain/path, Secure,
expiry and HttpOnly/SameSite metadata. Missing domain means host-only for the source
request host; an explicit domain must equal that host (one leading dot and case are
normalized). Parent-domain, unrelated-domain and non-ASCII-domain selections are
not supported. Missing path uses the source URL's RFC default directory; no URL
decoding occurs. Missing Secure conservatively means true for HTTPS, false for HTTP.
Explicit expiry must be a positive whole-second timezone-qualified ISO timestamp;
preparation never consults the live clock, extends expiry or converts it to a session
cookie. These rules are disclosed inference, not proof of the browser's original scope.

The current debug profile retains **reset each main iteration**: JMeter restores
its initial Cookie Manager collection; LoadRunner clears then applies selected
`web_add_cookie` seeds at Action start. Server cookies update the active jar between
requests; seeds are not reapplied per request. All users start with the same selected
seed values, so an opt-in seed is not a unique-user credential mechanism. A future
configurable session-persistence policy is not implemented.

Target limits are explicit, never silent scope/value changes:

- JMeter 5.5 XML can retain host-only flags, but its GUI cookie-table rebuild loses
  them; do not assume scope-preserving GUI edits. Persistent/expiring seeds are
  blocked because native manual-cookie matching does not reliably enforce expiry.
- LoadRunner's documented `web_add_cookie` requires Domain; host-only seeds are
  blocked rather than broadened. Its cookie scope/expiry and native API behavior
  remain SDK-unverified.
- Both targets restrict unsafe literal/metasyntax values and reject explicit
  SameSite seeds. HttpOnly metadata is retained, but native browser/JavaScript
  enforcement is not claimed. Per-target diagnostics describe capability refusal;
  another supported target may still be published.
- IPv6 cookie seeds are unsupported: the pinned JMeter API does not match the
  normalized seed domain to its bracketed URL host; the LoadRunner adapter also
  rejects that representation. This restriction does not reject IPv6 requests
  without initial IPv6 cookies. Native seed values use a bounded unquoted ASCII
  cookie-value subset; rejected values are not silently decoded or rewritten.

No custom JSON loader or runtime cookie extractor is added. `inspect` materialized
requests/generation diagnostics uses **default generation options**, not a prior
flagged run. Review the flagged run's `report.json`; for a truncated flagged `--check`,
repeat with the same options and `--output NEW_DIRECTORY` to obtain all diagnostics.

### Declared JMeter business layout

Use this when the test should measure a business operation separately from login
or navigation. It does not change the recorded HTTP order or the LoadRunner tree.
Start from the original UC description, not from guessed gaps in the HAR.
Agree on two choices: **which major steps need a metric**, and **which need
named substeps**. An unmeasured major step remains a Simple Controller (`SC`);
omitting substeps puts HTTP requests directly in that major step.

In an ordinary revision-pinned changeset, supply these `operations` (replace
`EX1`…`EX3` with the actual exchange IDs from `summary`):

```json
[
  {"op": "upgrade_jmeter_layout"},
  {"op": "set_jmeter_layout", "layout": {
    "uc_id": "UC1.3", "name": "CreateBooking", "prerequisites": ["EX1"],
    "steps": [
      {"id": "fill", "name": "FillData", "controller": "TC", "exchange_ids": ["EX2"],
       "substeps": [{"id": "select", "name": "SelectRoom", "exchange_ids": ["EX2"]}]},
      {"id": "save", "name": "SaveBooking", "controller": "SC", "exchange_ids": ["EX3"],
       "substeps": []}
    ]
  }}
]
```

Run `changes validate`, then `changes apply`. Upgrade only once, from `1.5`.
`inspect --workspace WS --section jmeter-layout --revision REV` returns the
pinned private declaration (`null` means none); use ordinary `generate
--workspace WS --revision REV --target jmeter --check` or `--output NEW_DIR`.
Use `set_jmeter_layout` with `"layout": null` to restore ordinary generation in
a new revision. Never edit `scenario.json` or a generated JMX to apply a layout.

Prerequisites execute first in the same debug thread and cookie session. The
Module Controller then calls `TF_UC1.3-CreateBooking`, which contains the outer
transaction `TC_UC1.3-CreateBooking`. In the example, the transaction
`TC_UC1.3-CreateBooking_1-FillData` contains `SC_UC1.3-CreateBooking_1.1-SelectRoom`;
`SC_UC1.3-CreateBooking_2-SaveBooking` has no separate transaction result.
HTTP results stay visible. Assign **every exchange exactly once** in source
order across prerequisites and major steps; nested lists, when used, must
partition the parent's list. Use stable IDs and short English identifier names.
An empty UI-only step adds no HTTP call and does not measure browser rendering.

The layout controls where the requests appear, not how variables are
initialized. No extra sample or processor schedules scalar lifecycle events.

**Named fragments from a single HAR.** To place recorded login under `TF_Auth`
and business steps under `TF_UC1.3-CreateBooking`, add this field to the layout above:

```json
"fragments": [
  {"name":"TF_Auth","prerequisites":["EX1"],"prerequisite_steps":[
    {"id":"login","name":"SignIn","exchange_ids":["EX1"]}]},
  {"name":"TF_UC1.3","steps":["fill","save"]}
]
```

The debug thread calls `MC_Auth`, then `MC_UC1.3` directly, with one cookie
jar. `TF_Auth` contains `TC_Auth` and its own Simple Controllers; authentication
does not contribute to the business transaction. Every named fragment contains
its own main TC, even when called from another thread group. A single business
fragment declared as `TF_<uc_id>` inherits the full UC transaction title:
`MC_UC1.3` targets `TF_UC1.3-CreateBooking` containing `TC_UC1.3-CreateBooking`.
The original declaration is stable; review rows show the displayed `fragment`
and, if different, `declared_fragment`. Custom names are not expanded. Multiple business fragments have
separate metrics named after their fragments. The optional `prerequisite_steps`
partition their fragment's exchanges in order and share the global step ID
namespace. `layout fragments --business-from` proposes them from retained
recording steps. No donor JMX or XML edits are
needed. Fragment membership must partition the existing exchanges/steps once
in order; if omitted, the previous geometry is unchanged.

For new recordings, opt in with `--tf TF_Auth` on recorder `start`. Subsequent
steps inherit the current TF until an explicit switch, e.g.
`step --id REC "Open catalog" --tf TF_Search`. `har2load-record steps --id REC` shows committed
step numbers, labels, and TFs separately from a pending start. `finish` preserves
ordinary annotations and additionally seals `tf-map.json`. `har2load layout
fragments` can turn that map into a **proposal**, not a live edit. See the
[recording recipe](skills/har2load-record/references/capture.md) and
[proposal and recovery commands](skills/har2load/references/cli.md#propose-named-fragments).
Older recordings need no new visit: declare `fragments` from reviewed workspace
exchange IDs and major step IDs instead of inferring them from comments.

### Transfer one donor Test Fragment

Use `jmx transfer` (JMX-07) when a local donor JMX contains a prerequisite you
want a declared UC to call, for example a reviewed login fragment in place of
the recorded login. The receiving workspace must already have the approved
business layout. This derives a **new JMeter artifact**: it does not edit the
model, import donor Thread Groups, or affect LoadRunner.

```sh
har2load jmx tree donor.jmx
har2load jmx inspect donor.jmx --donor-sha256 DONOR_SHA256 --node SAMPLER_NODE_ID
har2load jmx dependencies donor.jmx --donor-sha256 DONOR_SHA256 --fragment FRAGMENT_ID
har2load jmx transfer --workspace workspaces/demo --donor donor.jmx --plan transfer-plan.json --check
har2load jmx transfer --workspace workspaces/demo --donor donor.jmx --plan transfer-plan.json --output workspaces/derived
```

Follow the [complete transfer-plan example and pin lookup](skills/har2load/references/jmeter-composition.md#transfer-one-donor-test-fragment).
Select by tree ID, not display name. Resolve dependency blockers before writing a
plan; scripts, external files and plugins are not transferred. Confirm whether
to **add** a call or **replace** specific prerequisites so login does not run
twice. Compare the published file digests with `--check`. Keep the plan and
output private: literal bindings are not redacted. Neither command executes JMeter.

### JMeter artifact

Generated HTTP sampler names use `sampler_label_policy: endpoint_v1`: the
endpoint path without leading slashes, prefixed with the method unless it is GET.
For example `POST rooms/_roomId_/bookings` uses the declared **exported** name
of a path binding, including a literal folded into a static request. By default no query,
scheme, host, port or bound value is included. The label does not rewrite HTTP
properties or templates; authored code that reads sampler names can observe the
new label. `/` denotes the root; labels longer
than 256 characters end with `~` and 12 hex digits derived from the full label.
Literal path segments may still be sensitive; labels and JTLs are not redacted.
Multiple requests can intentionally share a metric label. In source maps use
`locator.request_exchange_id` (the HTTP sampler's `Har2Load.exchange_id` property
in ordinary plans, its comment in historical layouts) to
disambiguate their `component_path`. Existing bundles are not rewritten.

**Query labels and editable parameters (independent options).** With
`generate --sampler-label-query`, URL query names/values are decoded once for
display and declared bindings are shown as `_name_`; POST form fields are not
part of the label. This is a private display string, not a reversible URL.
Unbound query values are visible to listeners. Leave the flag off for sensitive
queries or when aggregating by endpoint.

```sh
har2load inspect --workspace workspaces/demo --section redirects --revision 1
har2load generate --workspace workspaces/demo --target jmeter --sampler-label-query \
  --jmeter-arguments editable --output workspaces/demo-editable
```

`generate --jmeter-arguments auto|editable|raw` controls the Parameters tab.
`auto` renders ordinary static GET query or UTF-8 URL-encoded POST form pairs
as readable rows (with **URL Encode?** checked) when JMeter's spelling is the
same as the original. `editable` also allows normalization, e.g. `%20` to `+`.
Use `raw` for signed requests or byte-sensitive integrations. The POST query
stays in the URL. The bounded renderer preserves pair order, duplicates and
empty values. Static fields that do not qualify for the table stay raw if
representable. Each request's private source-map row gives `argument_representation`,
including raw fallback reasons. If a table would exhaust the JMX document's
node budget, a representable static request stays raw (`raw_node_limit`); no field is dropped.
In ordinary generation this also works in scenarios with runtime variables.
For example, a GET `/items?page=1` with a binding on `page` has Path `/items`
and a Parameters row `page` = `${pageNumber}`. A POST keeps its URL query in
Path; its form fields appear in Parameters or its text/JSON in Body Data.
Editable dynamic rows use JMeter's native form encoding (`*` literal, `~` as `%7E`);
`raw` does not provide a missing encoder for a runtime GET query or form body.
Whole path IDs and POST URL query values by default use the native expression
`${__urlencode(${orderId})}` in `HTTPSampler.path`, in all three modes.
Pass **decoded** inputs, not percent-encoded strings. Only the bound value is
encoded; unbound spelling, repeated query keys and the body stay separate.
Path IDs must be printable and nonempty, never `.` or `..`, with no spaces:
form encoding turns spaces into `+`, not `%20`. Do not use pooled selection
for path IDs. Captured evidence is checked, not live values. Do not use this
contract for signed URLs that require a specific percent-escape spelling.
For a known unreserved token add `"url_encoding":"unreserved_v1"` to its
binding (alongside `location`). This emits a readable `${name}` in Path
instead of wrapping it. Only matched, non-pooled extracted strings and
recorded destinations consisting of `[A-Za-z0-9._~-]+` qualify. The same
alphabet must hold at runtime. Editable GET and form tables still encode once.
A JSON binding
replaces **only the selected value token**: neighboring Cyrillic, existing `\u` escapes,
whitespace, key order and number spelling stay as recorded in the selected body.
If a literal and a reference in the same sampler property cannot be combined
without JMeter interpreting the literal as an expression or escape, generation
refuses that field rather than rewriting the other JSON tokens.
A direct JSON binding appears as `"${buildingId}"` for a string or `${buildingId}`
for an integer. Both reference the producer's actual export. If the value would
need a separate encoder, formatter or hidden field, JMeter generation blocks;
literal-only models still fold immutable values at preparation time.

The ordinary root is `Test Plan`. Generated IDs are kept out of GUI comments,
including fragment, transaction, simple and module controllers. A plan-scoped **HTTP Cache
Manager** clears the cache each iteration (`useExpires` off); the cache can
still affect repeated requests **within** an iteration. No `Prepare request`
script overwrites the editable fields. Native extraction and explicitly justified
local authored operations stay under their own HTTP samplers.
Existing output files are not changed; regenerate to a new directory.

**JSON Extractor for editable plans.** Ordinary JMeter generation emits one
JSON Extractor directly under the producing sampler for each eligible JSON scalar:
**Main sample only** by default, the actual variable name and JSONPath, match `1` for
`exactly_one` (`0` for `random_one`, `-1` for `all_concat`), and a literal
default (e.g. `ERROR_itemId` for a string). The consumer uses `"${itemId}"` for a
JSON string, `${itemId}` for a number. For an unquoted numeric destination,
the default includes JSON quotes so a miss still produces valid JSON. No duplicate
response buffer, formatter, test-plan seed, producer reset or iteration reset for
these exports. An absent/skipped producer does not write a default. See the generated JMX and
the pinned source maps, not sampler labels.

Choose by the business rule, not by an incidental array index. Example authored
response-body selector: `{"dialect":"json_path_filter_v1","expression":"$.store.book[?(@.category == 'fiction')].id"}`.
In this dialect only bounded field/string equality is supported (including nested filters); no
scripts, interpolation or regex. Confirm the rule and exactly one matching scalar
on the capture; if several match, do not silently take the first as a business rule.
LoadRunner reports a blocker for this filter dialect rather than interpreting it differently.

**Ordered native chains (JMeter).** Use multiple simple extractors rather than
a script. `json_chain_v1` can read an exported object, array or serialized JSON
string by `variable_id`. For example, after exporting a settings string,
`{"dialect":"json_chain_v1","variable_id":"var_settings","path":"$[0].id"}`
reads the ID using JMeter Variable scope. Dependencies are ordered before use.
For a coordinated draw, select an entire row with `document: true`, then
extract columns from that one variable. `take` precedes filtering. `where`
supports boolean conditions and one earlier restricted ID (e.g. exclude the
current ID). Documents are intermediate only, not request bindings.
See the [selector examples and limits](skills/har2load/references/model.md#native-extractor-chains).
No offline random draw: `pool_dependent` denotes a derived choice. Missing
alternatives in the same response block generation. A later captured response
confirming only a subset is `partial` (unverified) with `CAPTURED_CHAIN_PARTIAL`.
These checks do not prove live uniqueness or escaping.

**JSON JMESPath Extractor (opt-in).** Use `jmespath_v1` on a response or an
earlier string variable for operations such as selecting a unique maximum:

```json
{"dialect":"jmespath_v1","path":"$.rooms",
 "where":[{"field":"available","op":"==","value":true}],
 "max_by":"seats","field":"id"}
```

This generates ``max_by(rooms[?available == `true`], &seats).id``. Selectors
are structured, not arbitrary JMESPath strings. The CLI checks this subset
offline without third-party dependencies. Use `document: true` and `project`
to rename fields for a subsequent extractor, not to inject a whole object.
See [supported options](skills/har2load/references/model.md#json-jmespath-extractor).

**Encoded request JSON.** `inner_pointer` targets an existing scalar token;
the generator preserves unbound text, including escaped keys and whitespace.
For example, the editable body `{"settings":"[{\"id\":\"${itemId}\",\"enabled\":${flag}}]"}`
keeps the outer string, inner string and boolean distinct. Static literals
are escaped at preparation. For dynamic JMeter bindings use extracted strings,
integers, numbers or booleans. A non-string failure marker includes escaped
quotes; do not share that export with an ordinary JSON or raw field. Live
strings must not contain `"`, backslash or U+0000–001F. Unsafe recorded
exports block generation; no runtime escaper, type guard or serializer is
generated. If this contract is not justified, do not use direct substitution.
Neither runtime inner bindings nor `jmespath_v1` are LoadRunner features.

**One random eligible scalar.** When the scenario permits *any one* item, author
the following fields on the producer's response-body extractor, keeping the usual
`allow_empty`, `on_failure`, variable, and later scalar JSON bindings:

```json
{"cardinality":"random_one","selector":{"dialect":"json_path_candidates_v1","expression":"$.content[*].id"}}
```

For a restricted pool, use e.g. `$.content[?(@.kind == 'enabled')].id` in the
same dialect. Har2Load checks the bounded recorded matches against the variable's
declared type and direct-export limits. It never draws a value: a matched check
has `match_count`, `value_selected:false` and no selected value (`value:null`).
A missing, invalid, oversized or unverified pool cannot generate the random JMX.
The recorded pool must traverse actual arrays; predicate fields must be strings,
not values that might compare equal through native coercion. Supported direct
destinations are `string`, `integer` and `number`. Checks reject non-scalars, unsafe
string escaping, and response text containing a literal DEL that native parsing
could interpret differently. Exact integers up to ±(2⁵³−1) qualify; for `number`
the other supported values are exact multiples of 1/8 with magnitude ≤999.
Other decimals are blocked rather than assuming Java and Python round alike.
The ordinary native JMeter JSON Extractor uses **Match No. `0`** once at each
producer execution; later references reuse that variable. If a live response
has no match, the extractor uses its usual default. One match is fine; duplicate
values are not deduplicated and a later draw may repeat. This is not a generated
random ID, an array binding, a distinct sample of N items, or separate draws
for fields of the same row. Only use it when the scenario permits this choice.
The exactly-one direct mode stays at `1`. Historical layouts do not support
runtime correlations; LoadRunner does not substitute the first match.

**Optional concatenation of all IDs (JMeter only).** Use this only when a consumer
needs the full comma-separated text. In a separate response-body extractor set:

```json
{"cardinality":"all_concat","on_failure":"native_concat","allow_empty":false,
 "selector":{"dialect":"json_path_candidates_v1","expression":"$.content[*].id"}}
```

Declare its extracted **string** variable with the actual export name, e.g.
`equipmentList_ALL`. Har2Load emits reference name `equipmentList`, Match No. `-1`
and **Compute concatenation var** checked. With `7, 29, 7` as the IDs, the
export is `7,29,7`, in response order, including duplicates. A bound JSON string
field reads `"${equipmentList_ALL}"`. This is not JSON-array serialization or a
general CSV encoder. Recorded IDs must form a nonempty homogeneous pool of safe
integer tokens or nonempty comma-free JSON-safe strings; joined text ≤64 KiB.

To get **both** one random ID and all IDs, declare two extractors on the same
producer, with the **same JSONPath** but independent owners and reference names:

| Reference name in JMeter | Match No. | Compute concatenation | Consumer variable |
|---|---:|---|---|
| `equipmentId` | `0` | off | `${equipmentId}` |
| `equipmentList` | `-1` | on | `${equipmentList_ALL}` |

No JSR223 is needed. The base name, `_ALL`, numbered matches, and `_matchNr`
must not collide with other names. For an ordinary no-match on a valid response,
JMeter sets `_ALL` to an empty string. On a skipped producer, empty response or
parse error it can remain unset or unchanged; the native default is for the
**base name**, not a guaranteed `_ALL` marker. Do not select `native_concat`
where this behavior is unacceptable.

Direct native JSONPath returns **text**, not a checked JSON serialization.
Native match `1` does not enforce uniqueness at runtime; it does not reject a
matching response solely because its HTTP status failed. Recorded plain IDs do
not guarantee that future arbitrary text is safe inside JSON quotes. If the
scenario requires stronger precision, escaping or failure semantics, report the
unsupported requirement. There is no automatic script alternative.

**Text extractors.** For a string with `cardinality: occurrence` and
`allow_empty: true`, eligible `response_body/boundary_v1` declarations use a
Boundary Extractor for occurrence **1**; eligible `response_headers/name_v1`
declarations use a Regular Expression Extractor on response headers for the
specified one-based occurrence. The header pattern is generated from a bounded
literal name with case-insensitive matching, not supplied by the user.
Unicode literal boundaries are supported. Both use the main sample, can return
an empty match and do not enforce live uniqueness. Do not change `allow_empty`
or a required occurrence just to make a declaration eligible.
For redirects, follow the header extractor with `query_token_v1` on its
variable for a unique unencoded token such as `state` or `client_id`.
Do not treat percent-encoded values as plain tokens.

**Redirects:** `har2load inspect --workspace WS --section redirects` looks for
later requests matching an HTTP 301/302/303/307/308 target (`Location` and/or
HAR `redirectURL`), not just the next row. It records source indices and observed
methods, gaps and ambiguity; never network access, new hops, model bindings or
permission to move requests. Even a unique URL match is not proof of causality.
Both native redirect options remain disabled. `/start → background → /finish`
therefore remains three separate recorded requests in that order.

**JMeter User Defined Variables.** Ordinary generation writes separate enabled
UDV elements at Test Plan scope: `UDV Target` for service endpoints and
`UDV Base` for `encoding` and the recorded `userAgent`. Distinct literal
User-Agent values have distinct variables; a missing header stays missing.
The embedded Test Plan table is always empty. Sensitive inputs use a visible
`UDV Secrets` element, other runtime constants `UDV Inputs`. These names are
reserved. A sensitive alias places the whole shared key in Secrets. This is
organization, not encryption. Preserve confirmed input values in private plans.
No environment is selected or switched. To use a different stand later, copy
the Target element in JMeter, edit its values and disable the original.

```sh
har2load generate --workspace WS --revision 1 --target jmeter --check
har2load generate --workspace WS --revision 1 --target jmeter --output NEW_DIRECTORY
```

Optionally pass `--udv-config FILE` on **both** commands. For example:

```json
{"schema_version":"1.0","aliases":{"https://service.example:8443":"visor"},"groups":{"Browser":["userAgent"],"Monitoring":["visorHost","visorPort","visorPortSuffix"]}}
```

`aliases` names existing secondary services, not replacement endpoints; `groups` moves
listed generated variables to named UDV elements. Both fields are optional.
Unlisted variables keep their default group. Do not assign a variable twice.
Identity includes
scheme, hostname **and effective port**; the most frequent service is primary,
ties use the first request. The primary always uses `mainHost`, `mainPort`,
`mainPortSuffix` and `mainProtocol` (shared `protocol` for a single scheme).
An old custom primary alias is normalized, including its group assignments.
Ambiguous assignments are rejected. Historical review uses the producer's
original naming policy. HTTP Request Defaults use protocol, main host,
main port and encoding UDV (initial encoding UTF-8). Change port and header
port suffix together when switching environments: e.g. `443` and `""` on the
original HTTPS stand, `8443` and `":8443"` on another. An originally explicit
default port must remain explicit. A URL in a transported header refers to
the service in **that value**, not necessarily to the sampler's destination.
Whole absolute URLs in unbound editable GET parameters and POST form values
(such as `redirect_uri` and `iss`) reference the matching service, preserving
the suffix and exact initial spelling. Unknown services, alternate spelling,
raw fields, binding-owned fields and opaque data are not blanket replacements.
The capture, authored source and LoadRunner target are not retargeted.
`Host` is checked against the actual sampler origin. An explicit default port
in **that header** is refused: [JMeter 5.5 HttpClient4 strips it](https://github.com/apache/jmeter/blob/rel/v5.5/src/protocol/http/src/main/java/org/apache/jmeter/protocol/http/sampler/HTTPHC4Impl.java#L1411-L1422).
This limitation does not apply to a port appearing in `Origin` or `Referer`.
`report.md` distinguishes the model contract, generated targets and whether a
native run occurred. For bundles specifically intended for `compose jmeter`,
generate eligible source UCs with `--host-layout defaults` or `--host-layout literal`;
the historical composer does not merge separately editable UDV groups.

**Historical hostname-only layout.** Still available explicitly with `generate
--host-layout auto|defaults`; `compose jmeter` retains its historical `auto` default.
Within an eligible plan the most frequent hostname is `mainHost`: count requests,
not distinct origins or fragments; ties use the first request in plan order.
The Test Plan variables contain `mainHost`, `host2`, `host3`, …; HTTP Request
Defaults sets only the domain to `${mainHost}`. Main-host samplers leave their
domain blank; others reference their own variable. Protocol and port stay with
each request, including requests to the same hostname on different ports.
In composition the aliases are recomputed across the participating UCs, before
factoring shared steps. These plan-wide environment settings are separate from
user-local credentials, cookies, and extracted variables.

Use `--host-layout defaults` to **require** this behavior rather than accept a
fallback. `--host-layout literal` requests the previous URL layout. Read
`host_layout` and `host_layout_fallback` in JMeter target metadata or the composition
manifest. This is not global search-and-replace: cookie domains, headers, query
values, redirects and bodies are not remapped. Before changing environments use
`har2load inspect --workspace WS --section host-plan` to see the private captured
host inventory and counts of absolute links in `Origin`, `Referer` and URL-valued
query parameters. It is a preview, not the effective generated plan or proof that
no other references exist. Never infer that seeds or credentials are portable.

Explicit historical host layouts are **static only**. They cannot be used to
generate a runtime plan. Only the hostname is configurable by this layout.
Edit environment variables in
your **working copy** of the final JMX, not in a source bundle intended for
verified composition. Use a valid hostname (bracket IPv6), not a URL or `host:port`.

`jmeter/scenario.jmx` is serialized structurally with an intended **JMeter 5.5 /
Java 8** baseline, checked against pinned `rel/v5.5` source contracts. Generation
does not perform native loading; separate synthetic-fixture evidence is described
below. It contains DebugTG (one thread/iteration, continue on
error), Module Controllers referencing final root Test Fragment names, Transaction
Controllers, HTTP samplers, a native Cookie Manager, Debug Sampler and View Results
Tree. There are no Backend Listeners, inferred timers, disabled samplers,
automatic redirects or embedded-resource downloads. Debug output can expose secrets.

Raw bodies are supported for POST/PUT/PATCH/DELETE. GET/HEAD/OPTIONS bodies are
rejected rather than moved into query parameters. Ordered duplicate headers are
retained. XML-invalid text and any literal `${` in native properties/display labels
are rejected to prevent recorded data becoming JMeter functions. CR/LF text is
preserved using XML character references. XML parsing alone is not native or wire
validation; `native_validation: not_run`, `compatibility: unverified` remain explicit.
POST/PUT/PATCH/DELETE also require an explicit materialized Content-Type, even for
absent or empty bodies: JMeter 5.5 would otherwise introduce a form Content-Type.
Rather than silently accept that known transformation, this target is blocked with
`JMETER_CONTENT_TYPE_REQUIRED`; LoadRunner may still produce its scaffold.
Some HAR exporters attach `{"mimeType":"","text":""}` even to bodyless GET
requests. With explicit integer `bodySize: 0` and no contradictory headers or
body bindings, generation records `empty_get_placeholder_omitted` and emits no
body. Other representations are not stripped merely because the method is GET.

### Optional, rule-directed correlation evidence

Ordinary `analyze` is unchanged. When you already know a producer and want to test
a specific consumer hypothesis instead of mining every response, use a private rule
file. Replace `EXCHANGE_ID_FROM_SUMMARY` with a real source exchange ID:

```json
{"schema_version":"1.0","rules":[
  {"id":"catalogItem","source_exchange_id":"EXCHANGE_ID_FROM_SUMMARY",
   "source_path":"$.item.id","request_path":"$.selectedItem"}
]}
```

```sh
har2load analyze --workspace WS --revision 1 --correlation-rules rules.json
har2load inspect --workspace WS --revision 1 --section correlation-rules --correlation-rules rules.json
```

These are Har2Load rules, **not** BlazeMeter templates. The
[upstream rule engine](https://github.com/Blazemeter/CorrelationRecorder/blob/f9124a70bb72b3f22961d6d76efe7550bcc36d0e/src/main/java/com/blazemeter/jmeter/correlation/core/CorrelationEngine.java#L73-L122)
processes request replacements using earlier captures, then processes the current
response's extractors. Har2Load uses that ordering offline: only read the named
response JSON path and compare with the designated path in later JSON request
bodies. Comparison is typed scalar equality. Keep all matching producers and their
timing evidence; even a single match does not prove causality. Public analysis
shows counts and ambiguity; private inspection shows locations, not captured
values. Check coverage and limits; repeat nonzero offsets with both `--revision`
and `--rules-sha256` from the continuation and the same `--correlation-rules` file.
No regex execution, automatic bindings, model edits, recorder installation or
replay. This option does not affect plain analysis, generation or reports.
Use at most 64 rules in 64 KiB of strict UTF-8 JSON. Paths support exact object
keys and array indices, not wildcard or recursive search. Alternatives are
limited to the declared producers; a single reported source does not establish
uniqueness across the whole recording.

### Compose independent JMeter use cases

Use the `0.30.0a4` CLI with 2–16 **trusted local static output directories** from `generate --output`,
each containing a generated JMeter plan, its report and completion manifest. For a common
plan, generate these source bundles specifically with `--host-layout defaults` or `literal`;
the composer does not combine independently editable Target/Base panels. For example,
given two generated UCs and their agreed Test Fragment (TF) labels:

```sh
har2load compose jmeter --uc TF_UC1 workspaces/catalog --uc TF_UC1.1 workspaces/search --check
har2load compose jmeter --uc TF_UC1 workspaces/catalog --uc TF_UC1.1 workspaces/search --output workspaces/common-debug
```

Each `--uc LABEL GEN_DIR` adds one UC in the supplied order. Labels must match
`TF_[A-Za-z0-9][A-Za-z0-9_.-]{0,59}` and be unique ignoring case. Each UC gets a
callable fragment with that exact label and a separate single-user debug Thread Group,
cookie jar. Runtime inputs are not composed. Plan order is not an execution schedule;
`TF_UC1.1` does not call `TF_UC1` or share its session.

For example, `DebugTG_TF_UC1` calls `TF_UC1` through its own Module Controller.
Composition accepts only eligible `static_literals_v1` version 1 bundles.
Deliver runtime UCs separately; do not strip extraction or authored operations
to force eligibility. Existing artifacts are not converted or rewritten.
The CLI verifies source manifests and file digests. Matching hashes detect changes
relative to a manifest; they do **not** authenticate its author or make an unknown
plan safe. A bundle with `business_layout_policy: declared_uc_v1` is generated
for direct use; `compose jmeter` refuses it rather than flatten its hierarchy or
move login inside the business transaction. Authored/extension plans, edited files, standalone JMX, derived plans and
unknown profiles are not inputs. Limits: 32 MiB aggregate JMX and 128 MiB total
source files, including the verified report bytes.

Choose exactly one destination mode. `--check` writes nothing. `--output NEW_DIRECTORY`
writes the derived `jmeter/scenario.jmx`, private `composition.json` (sources, revisions,
digests and statuses), then `manifest.json` last. Verify the manifest and digests;
preserve incomplete output and retry with a new path. Original source maps describe
only their original files. Neither mode runs JMeter, sends HTTP, merges HAR/LoadRunner
files or establishes native readiness.

**Optional shared steps (`0.13.0a1`):** Without `--shared-steps FILE`, the composer
does not detect or reuse common steps. With it, one root TF represents each accepted
block; each participating UC calls it in place through a Module Controller. For example,
two UCs can open the catalog and subcatalog before one browses an item and the other
searches. Their suffixes and cookie jars remain independent.

Prepare a private [shared-step plan](skills/har2load/references/jmeter-composition.md#write-and-check-the-plan)
from the verified generation reports and manifest hashes. Then, with `H2L` set to the CLI path:

```sh
"$H2L" compose jmeter --uc TF_UC1 workspaces/catalog --uc TF_UC1.1 workspaces/search --shared-steps workspaces/shared.json --check
"$H2L" compose jmeter --uc TF_UC1 workspaces/catalog --uc TF_UC1.1 workspaces/search --shared-steps workspaces/shared.json --output workspaces/common-shared
```

An incompatible or unmapped range blocks composition; the CLI does not guess variable
mappings, coerce differences or silently publish a partial plan. This option changes
composition only: no model edits or runtime plan loader. The `0.12.0a1` CLI supports
ordinary composition only; the `0.11.0a1` CLI cannot compose.

Use the CLI to apply a plan file. The internal `compose_jmx` tree renderer assumes
the application has already verified source pins and enforced plan-size bounds;
it is not a public API for validating or loading user decisions.

### LoadRunner intermediate source

`loadrunner/Action.c`, `vuser_init.c`, `vuser_end.c`, `globals.h` and `README.txt`
form a **C source scaffold, not a complete VuGen project**. No fabricated `.usr`,
run-logic or `default.cfg` is supplied. `project_status: incomplete` and
`template_status: pending` remain even when these files are successfully generated.
Public API documentation 25.1–25.3 supplies construction facts only; it is not an
agreed target version. A real Web HTTP/HTML template and native environment are
still required. Do not start load or claim compilation from this scaffold.

Requests use `web_custom_request`. Body bytes use `RAW_BODY_START` byte buffers,
which the documented API does not parameterize; braces, backslashes and UTF-8 data
remain body data. EncType reflects request Content-Type and does not encode bytes.
Other parameterizable URL/header attributes containing braces are blocked, as are
duplicate header names whose native behavior cannot be preserved by this profile.
Transaction/request names are generated safe IDs; original labels remain in the
model/report rather than becoming C source. Runtime cookie/cache cleanup and
continue-on-error are requested. Redirect/resource options are emitted, but native
acceptance and their actual effects are unverified. With selected cookie seeds,
cookie cleanup/addition return values are checked and failures logged without a
generated status override; native API failures may still have native status effects.
Cache cleanup and seedless cookie cleanup returns remain unchecked. System C
compilation is not a native VuGen compatibility test.

### Publication, partial results and provenance

A blocked target produces no partial native files. Another supported target can
still be generated; the command returns exit 3 if any requested target is blocked.
With `--output`, JSON/Markdown reports and a manifest are published even if all
targets are blocked. **A nonzero result may therefore leave useful partial output.**
`generated` means artifacts were rendered, not native-ready or replay-tested. For
LoadRunner it means intermediate C source only. An explicitly requested target
never disappears from the result.

Output publication reserves a new private directory and writes `manifest.json`
last, with hashes of all native/report files. It never overwrites manual outputs.
Failure may leave incomplete output: preserve it, verify any manifest and digests,
and choose a new destination. It is not a hostile-filesystem or universal power-loss
guarantee. Default stdout is value-free metadata; explicit materialization inspection,
native files and reports are **private/unredacted**.

The generated report (schema 1.3) links the pinned model revision and capture hash
to actual file digests and stable JMX component paths/C markers. It records constant
folding, header policy, per-target limitations and generation diagnostics. No source
map claims a runtime variable that was optimized away. Ordinary `report` remains
model-only and does not discover external output directories automatically; use
the report accompanying the generated artifact set to review that set.

Budgets: 1–1000 requests, 1000 headers/request and 10,000 total headers, 10,000
structured fields per selected query/form view, 20,000 materialization decisions,
1 MiB per textual/header view/body, 4 MiB
total body bytes and 8 MiB accumulated materialized request data. Each target has
a 32 MiB output budget (combined C files for LoadRunner); report format budgets
still apply. Limits produce explicit blocked/limit diagnostics, not hidden truncation.
For long diagnostic lists follow revision-pinned `diagnostics_continuation`.

## Scalar runtime correlation artifacts

The same `generate --check` / `--output NEW_DIRECTORY` commands select
`scalar_runtime_v1` when a model declares an extractor or a nonliteral variable.
Literal-only models keep `static_literals_v1` and its preparation-time folding.
The model declares lifecycle events. JMeter does not implement a general
runtime scheduler: the native component must represent the declaration, or the
target blocks. No generated script is executed during preparation.

```sh
har2load inspect --workspace workspaces/demo --section runtime-plan
har2load generate --workspace workspaces/demo --check
har2load generate --workspace workspaces/demo --output workspaces/runtime-r4 --revision 4
```

`runtime-plan` is private/unredacted, paginated and revision-pinned. It contains
typed literal/variable segments, not magic placeholders to search for in recorded
strings. Every binding keeps its model ID and exact location. Bound recorded values
are not fallback live values. Unbound fields remain capture-derived data.

### LoadRunner scalar runtime: supported declarations and limits

- Sources: `literal`, `extracted`, native `external` inputs and the five `generated`
  scalar kinds; scalar string, integer, number, boolean and null.
- Extractors: `response_body` with `json_path_subset_v1` or `boundary_v1`, including
  explicit cardinality/occurrence and `allow_empty`. Unreferenced extractors are
  still emitted and checked rather than silently discarded.
- `response_headers` with `name_v1` uses those same variables, bindings and lifecycle;
  header names have no special semantic rules. See the bounded native profile below.
- Strict JSON extraction distinguishes missing from null and strings from numeric tokens.
  Duplicate keys, invalid Unicode, non-scalar results and resource-limit violations
  fail extraction; no binary-float conversion is used for decimal values.
- Boundary extraction follows Har2Load's first-left/nearest-right, non-overlapping
  algorithm. It is **not** a direct mapping to LoadRunner's last-left native boundary
  matching. LoadRunner captures the response and uses a controlled scanner.
- Destinations: exact path/query/form/header/text/JSON locations. JSON success retains
  scalar type; path/query/form encode only the substituted value. Unchanged encoded
  occurrences keep their spelling. JSON slots replace whole value tokens at their
  original positions without normalizing neighboring JSON; text spans refer to original
  character offsets.
- Runtime binding to Content-Type, Content-Encoding, authentication, cookies or
  managed/Connection-nominated headers is blocked. Header names remain static.
  Unsafe live header values become binding error markers, not injected header lines.
- Agent-code producers require an explicitly opted-in supported target wrapper.
  No environment, external file, random generator or authored code is
  evaluated during preparation; declared dependencies are not read or downloaded.
- Response-cookie runtime extraction remains blocked; a persistent cookie jar is
  not treated as the current HAR response cookie array.

Existing static request prerequisites still apply: unsupported uploads, compression,
recorded Authorization headers and unresolved request representations are
not made safe merely by adding runtime variables. Target-specific errors can still
leave another target's files and diagnostic reports; exit status remains 3 if any
requested target is blocked.

### LoadRunner response-header extraction

`native_response_headers_v1` adds an ordinary source to existing correlation.
Declare `area: "response_headers"` and `selector: {"dialect": "name_v1", "name":
"X-Token"}` on the existing extractor. Any supported header name works; there are
no CSRF-specific rules, hardcoded recorded values or inferred refresh events.
The selector name must be an ASCII HTTP token of 1–256 characters. Matching is
case-insensitive, with existing exactly-one or explicit one-based occurrence
semantics. Duplicate fields retain their native-exposed order; commas are not split.

Values are **strings**, including `001`, `false` and `null`; incompatible declared
variable types fail rather than coercing text. Only edge SP/HTAB is trimmed. Internal
whitespace, colons and quotes remain data. Selecting `Set-Cookie` returns the entire
field as an ordinary string, not a cookie value; no cookie parser or jar lookup is added.

Only a declared producer attempt resets and refreshes its outputs. Unrelated responses
preserve saved values; declared lifecycle boundaries still reset them. Successful-native-
result gating uses `h2l_rc == LR_PASS`. Missing,
ambiguous or invalid extraction leaves `ERROR_<name>` and value-free diagnostics,
continues, and does not generate a native-status override. Independent valid header
or body outputs survive another extraction/channel failure. A binding-local unsafe
header value does not invalidate the shared scalar or its valid JSON use.

The parser accepts one native-exposed header block, LF or CRLF, with an optional first
final-response status line and no required final blank separator. Visible folding,
bare CR, controls, leading blank framing, multiple status/response blocks and fields
after a blank terminator fail closed. Limits: 1 MiB capture, 1000 fields and 64 KiB
selected value. Selected values use bounded ASCII; valid UTF-8 non-ASCII unselected
values may remain. These are output/parser limits, not process-memory caps.

LoadRunner registers
a separate `Scope=Headers` capture before the producer and keeps body/header buffers,
registration results and cleanup independent. `H2L_RESPONSE_HEADERS` is reserved.
Exact SDK serialization, capture-overflow/status effects and HTTP wire parity remain
unverified; `NotFound=warning` does not establish native failure containment.
This profile is **not byte-identical HAR/browser/wire parity**. Preparation never
executes targets, and generated reports continue to say native validation `not_run`.

Datasets/CSV loading, row cursors and EOF policy are **outside the deterministic
core**, not a required next feature. If needed, an external agent handles that
integration. Existing native scalar initial inputs are separate and remain supported.

### Native initial inputs and generated sources

An external source optionally carries `initial_value`, a **string**, even for a
numeric/boolean/null model variable. It is configuration text, not an expression
or a captured-value fallback. Generation support depends on the target.
Model strings must be valid UTF-8, NUL-free and at most 65,536 bytes. Absence differs
from an explicit empty string; `allow_empty` permits empty string values, not invalid
numeric input. Shared keys deduplicate equal initials; conflicting explicit strings
reject the final changeset. An absent declaration can share another variable's initial.
Redaction is off: explicit secrets are preserved in private native artifacts.

**JMeter:** only an explicitly seeded constant string initialized at session or
iteration start is eligible as an external input. One visible UDV entry
is named by `source.key`, even when multiple declarations share that key.
For example, with key `API_TOKEN` a supported visible field uses `${API_TOKEN}`,
not the model variable's name; local scripts read `vars.get('API_TOKEN')`.
Do not pass an unseeded key, an empty seed when disallowed, non-string data,
`${` expressions, backslashes or unsafe literal text. Unsupported dynamic
sources, encodings and error semantics block; there is no fabricated default.

**LoadRunner:** `native_inputs.prm` and `data/input_<sha256>.dat` are native parameter
integration assets, **not a complete VuGen project**. Integrate them with a real
project's parameter file and retain relative data paths; no `.usr` is fabricated.
Only explicitly configured keys are read and snapshotted once per Vuser. Missing
initials produce markers without probing unknown SDK parameters. To add a previously
undefined key, provide `source.initial_value` and regenerate. Native project loading,
missing/corrupt files, encoding and parameter-existence behavior are not certified by
synthetic C stubs. Unsupported table representations block that target, not the model
or an otherwise supported JMeter output. Consult generated `loadrunner/README.txt`.
The current table subset is nonempty printable ASCII, without quotes, commas or
leading/trailing spaces; empty, Unicode and multiline initials are blocked. The
native capture keys `H2L_RESPONSE` and `H2L_RESPONSE_HEADERS` are reserved. Runtime edits of configured parameters
still undergo strict UTF-8/type/size checks. This is not proof of arbitrary native
table encoding or quiet missing-parameter detection.

In LoadRunner, `native_initial_snapshot_v1` reads those snapshots at declared initialization events.
Missing/invalid values emit `ERROR_<name>` and value-free diagnostics, continue, and
never override native status; there is no external-input preflight stop. Native loader
failures are not claimed to be contained. Dataset preflight/EOF is outside this core.

The LoadRunner `per_user_generated_scalars_v1` implementation uses per-user state and computes only at declared
lifecycle events, never per binding: inclusive signed-64 integers (including the full
range), printable-ASCII strings, lowercase UUIDv4, UTC second-precision timestamps
with the declared offset, and inclusive ISO date ranges in years 0001–9999.
Bindings reuse saved values. There is no cryptographic, global-uniqueness or
identical-cross-target-stream guarantee. Preparation computes no live values.

### LoadRunner lifecycle and failure behavior

Session initialization is per user/thread; iteration initialization repeats per
iteration. `before_request` / `after_response` initializers remain attached to their
declared request. Scope reset does not turn initialization into an implicit once-only
operation. Producer outputs are cleared before another extraction attempt, including
transport failure paths; there is no previous-iteration or captured-value fallback.

**`error_marker_json_string_v1`:** failed values produce `ERROR_<name>` and explicit
failure diagnostics while the debug scenario continues. For a failed JSON binding,
the marker is a **quoted JSON string even when the declared success type is number,
integer, boolean or null**. This deliberate, owner-approved exception applies only
to failure. It is not typed success, null/zero substitution, or permission to change
successful JSON types. A legitimate extracted string equal to `ERROR_<name>` remains
distinguishable internally from failure.

**`markers_only_native_status_v1` (owner-approved policy change in 0.8):** extraction,
initialization, binding, block and helper errors change variable state and diagnostics,
not native sample/transaction success. LoadRunner ends transactions
with `LR_AUTO` and logs generated correlation diagnostics through `lr_output_message`,
not `lr_error_message` (which can fail transactions through a runtime setting).
Native transport errors and user-authored assertions are not hidden or forced green.
This supersedes 0.7's explicit native failure marking; regenerate artifacts to adopt
the new policy. Rejection at one header binding does not erase a valid shared scalar.

### Native construction and verification boundary

JMeter uses visible HTTP sampler and header properties. Captured expression
syntax is not promoted to executable source. A field that cannot express its
binding directly blocks generation; there is no request-assembly preprocessor.

LoadRunner emits controlled C parsing/encoding and lifecycle code alongside the
existing `web_custom_request` scaffold. JSON numeric values are retained without
`double` conversion; runtime bodies still use non-parameterized RAW_BODY buffers.
It remains an **incomplete VuGen project** with unknown target version, unverified
native state isolation and no `.usr`/run-logic template. System C compilation would
not establish VuGen compatibility.

The LoadRunner implementation is bounded: response/body and field limits are
1 MiB, scalar values 64 KiB, JSON nesting 64 containers, and boundary matches
at most 1000. These are not total process-memory guarantees. It rejects
embedded NUL, limits parsed response JSON to 4096 nodes and 1024 keys per object,
and limits response numeric exponents to ±10000. Its request-field preflight uses
worst-case encoded size for every slot, so a field may be blocked even when expected
live values are small—for example, three maximum-size JSON slots exceed 1 MiB.
Native representation details such as numeric spelling/negative zero may differ;
successful JSON numeric values are not intentionally converted through binary floats.

Use the generated report for the target's actual component locations, file
hashes and blockers. A model lifecycle field alone is not evidence that a
native processor exists. Read captured extraction checks and target generation
status separately; the ordinary model-only report does not verify a JMX.

**Runtime correctness/native compatibility is not certified by these artifacts.**
The default Python `tests/` suite inspects structure, data, ordering and contracts;
it does not execute Groovy/C, load JMeter, invoke VuGen or replay HTTP. `native_validation`,
`runtime_validation` and execution remain `not_run`. Live debug output may contain
secrets; redaction is still off. Native acceptance remains a separate explicit step.

### Separate synthetic execution harness

The opt-in developer suite in [`validation/`](validation/README.md) runs outside
ordinary preparation. Historical fixtures exercised JMX loading/module resolution
on **JMeter 5.5 / Azul Zulu Java 8u512**, macOS ARM64, with synthetic response
objects and an OS-enforced network prohibition. They do not certify 0.22. The suite does not
start a JMeter engine or sample HTTP requests. Successful fixtures do not certify
all scenarios, full thread-engine behavior, GUI operation or wire parity.

The same suite compiles and executes emitted C helpers/parser and lifecycle code
using **Apple Clang 21, ASan/UBSan and deliberate synthetic SDK stubs**. This is not
VuGen compilation, SDK ABI, concurrent-Vuser isolation or native transport evidence.
Sanitizer and processor-error negative controls check the test oracles themselves.

These tests require explicit `HAR2LOAD_NATIVE_VALIDATION=1` and a supported
network-denying sandbox; they skip without opt-in and refuse unsandboxed fallback.
Tool acquisition is separate, verified setup—not an implicit download in tests or
the CLI. No real HAR, captured endpoint, authored block or declared dependency is
used. Developer-fixture results do not update a workspace or turn its generated
artifact manifest's `not_run` statuses into a native acceptance claim.

## Candidates and evidence reports

```sh
har2load analyze --workspace workspaces/demo
har2load inspect --workspace workspaces/demo --section candidates
har2load inspect --workspace workspaces/demo --section analysis-diagnostics
har2load report --workspace workspaces/demo --format markdown
har2load report --workspace workspaces/demo --revision 3 --compare-revision 1
har2load report --workspace workspaces/demo --output workspaces/report-r3
```

`analyze` is read-only. Its paginated summary omits captured values and locations;
explicit `inspect --section candidates` or `analysis` exposes private evidence.
The `scalar_candidates_v1` profile finds typed scalar equality in recorded sources
and later requests. It retains alternative producers and all discovered consumers,
with per-alternative timing status. A response that finishes after a consumer
starts, or lacks timing, cannot establish temporal availability. Even available
timing is **not proof of causality**. Short/common values are low-priority evidence,
not silently accepted correlations. No variables, selectors or bindings are applied.

The bounded profile covers header/cookie response values, JSON scalar leaves and
whole textual response bodies. Request locations include headers, path segments,
query values, JSON leaves, forms and whole text bodies. Query/form decoding and path
percent-decoding are contextual and labeled; numbers, strings, booleans and null
are not implicitly interchangeable. Unsupported or unresolved representations,
malformed/missing data and exhausted budgets appear in coverage/diagnostics. There
is no arbitrary token mining, regex inference, semantic causality inference or
candidate acceptance/rejection workflow yet. `complete` coverage refers only to
this bounded profile, not to all possible correlations. Consult `analysis.limits`
and `analysis.coverage`; a partial result never establishes absence of other matches.

Default budgets: 10,000 enumerated slots, 10,000 JSON nodes, 1,000 candidates,
10,000 source-consumer links, 1 MiB per text, 4 MiB cumulative scanned UTF-8 text
and 8 MiB accounted candidate payload. Accounting is deliberately conservative
(including unmatched producers and repeated view scans). Limits are configurable
through the Python `AnalysisLimits` API; the CLI uses the versioned defaults.
When a budget interrupts discovery, a consumer's alternatives are retained as a
complete set or not published; the undiscovered remainder is unknown. Candidate
IDs hash source locators, not values; IDs alone do not imply unchanged evidence
across revisions. Invalid path data does not suppress an independently selected
query representation.

`report` renders the audited model, not a separate narrative written from memory.
It includes all scalar declarations, source/generator settings, lifecycle, exact
uses, author/rationale/evidence, sensitivity annotations, recorded extraction
results, unreferenced extractors, unresolved candidates, conflicts and diagnostics.
Source-map entries remain `not_generated`; targets are `not_generated` or `blocked`
when a required counterpart is missing. No JMX/C aliases or component locators are
fabricated. Opaque code/helper declarations, source digests, declared calls and
runtime dependencies are included; their execution remains explicitly unverified.
Dataset integration is outside the deterministic core. Source annotations,
purpose text and captured values are data, never instructions to execute.

The JSON and Markdown pair describes the same pinned revision. Markdown uses
indented JSON evidence blocks to prevent captured HTML, links or fences becoming
active markup. The SHA-256 of the **exact complete `report.json` bytes** identifies
the review artifact; Markdown and the export manifest reference it. Reports do
not assert that a critic has reviewed them (`review: not_recorded`). Any change to
revision, report content, analyzer profile or tool version can change this digest.

Without `--output`, the JSON envelope contains a bounded **unredacted** character
fragment (`--format json|markdown`, `--offset`, `--limit`); follow `continuation`
unchanged to preserve the revision and comparison baseline. The default diff is
against the previous **model revision**, or an empty baseline at revision 1—not a
claim that a previous report file exists. `--compare-revision` selects an earlier
revision explicitly. Added/changed/removed variables, extractors and bindings are
reported, including before/after changed declarations and removed locations.
Report schema 1.1 also diffs code blocks/helpers, preserves removed call-site
dispositions and distinguishes declared code semantics from recorded evidence.

With `--output NEW_DIRECTORY`, Har2Load writes `report.json`, `report.md` and finally
`manifest.json` with file digests. The directory must not exist; its parent must
exist. Fragment options cannot be combined with export. The CLI returns metadata,
not private report values. Files are private (0700 directory/0600 files where the
platform supports these permissions). **Redaction is OFF**: reports may contain
credentials and are not safe to publish. Export is not a runnable handoff bundle.

Publication is manifest-last, not atomic directory replacement. A failed write may
leave an incomplete directory; do not treat directory existence as success or
retry into it. Preserve it for inspection and use a new destination. If a failure
occurs after manifest creation, verify all digests before trusting it. Existing
files/symlinks/manual outputs are never overwritten. Reports are limited to 32 MiB
per format; exceeding the limit is an explicit `REPORT_LIMIT`, not silent truncation.
Serialization/rendering stop accumulating output at this budget; it is not a
guarantee that total process memory stays under 32 MiB.
Report command success means the report was produced, **not** that its recorded
checks passed or its target scripts are ready; inspect its independent statuses.

## Variables, extractors and bindings

New scenarios contain `parameters: {variables: [], extractors: [], bindings: []}`.
All three lists use globally unique IDs; variable names are unique too. IDs/names
use ASCII `[A-Za-z_][A-Za-z0-9_]{0,63}`. Upserts replace the full declaration and store
the changeset's `change_id` as provenance. Final-batch validation permits adding
bindings before their referenced variable/extractor in the same batch. Removing
referenced objects without repairing/removing their consumers rejects the whole batch.

For an existing scenario 1.1, put `{"op":"upgrade_parameters"}` before parameter
operations in a normal changeset. This creates an audited new revision, preserving
existing group names, selections, all old revisions and the original capture.
It is not an in-place rewrite of old snapshots. An older CLI may reject the newer
producer marker after any write; use this version for historical reads.

Example `operations` array: replace `PRODUCER_ID` and `CONSUMER_ID` with recorded
exchange IDs and include the usual changeset author/rationale/evidence fields.
The consumer must contain a numeric `orderId` in its JSON request body.

```json
[
  {
    "op": "upsert_extractor",
    "extractor": {
      "id": "ext_order", "exchange_id": "PRODUCER_ID", "area": "response_body",
      "selector": {"dialect": "json_path_subset_v1", "expression": "$.id"},
      "cardinality": "exactly_one", "allow_empty": false,
      "on_failure": "mark_error_and_continue"
    }
  },
  {
    "op": "upsert_variable",
    "variable": {
      "id": "var_order", "name": "order_id", "value_type": "integer",
      "source": {"kind": "extracted", "extractor_id": "ext_order"},
      "initialize": {"event": "after_response", "exchange_id": "PRODUCER_ID"},
      "scope": "iteration", "reset": "iteration_start",
      "purpose": "Order identifier returned by the creation request", "sensitive": false
    }
  },
  {
    "op": "upsert_binding",
    "binding": {
      "id": "bind_order", "variable_id": "var_order", "exchange_id": "CONSUMER_ID",
      "location": {"area": "request_json", "pointer": "/orderId"}
    }
  }
]
```

```sh
har2load changes validate parameters.json --workspace workspaces/demo
har2load changes apply parameters.json --workspace workspaces/demo
har2load validate --workspace workspaces/demo
har2load inspect --workspace workspaces/demo --section parameters
har2load inspect --workspace workspaces/demo --section extraction-checks
```

### Sources and lifecycle

Scalar types: `string`, `integer`, `number`, `boolean`, `null`. Booleans are not
numbers; integral JSON numbers can satisfy `integer`. No implicit string-to-number
conversion, HTML entity decoding or collection transformation is performed.

Supported source objects:

- `{"kind":"literal","value":7}` — must match the declared scalar type.
- `{"kind":"external","key":"API_TOKEN","allow_empty":false}` — declares a
  native input, initially absent. Scenario 1.5 permits optional `"initial_value":"text"`;
  preparation never reads the environment or a secrets file.
- `{"kind":"extracted","extractor_id":"ext_order"}` — a recorded producer.
- `{"kind":"agent_code","behavior_id":"make_order_id"}` — a scalar output of
  explicit target code blocks (scenario 1.3); no local evaluation or inferred value.
- `{"kind":"generated","generator":"integer","minimum":1,"maximum":100}` —
  inclusive bounds; native generation requires signed-64 endpoints.
- `{"kind":"generated","generator":"string","length":12,"alphabet":"abc123"}` —
  distinct printable ASCII alphabet, length 1–4096.
- `{"kind":"generated","generator":"uuid"}`.
- `{"kind":"generated","generator":"utc_datetime","offset_seconds":0,"format":"iso8601"}`.
- `{"kind":"generated","generator":"utc_date_range","minimum":"2026-01-01","maximum":"2026-12-31","format":"iso8601"}`.

Generated sources are **not evaluated during preparation**. The LoadRunner
scaffold supports the bounded generators; model validity does not imply
JMeter generation support. Engine/wire parity remains unverified. `purpose` is a
required nonblank explanation (up to 1024 characters), and `sensitive` is a required
boolean annotation—not automatic redaction.

Model initialization events are `session_start`, `iteration_start`, `before_request`
and `after_response`; the latter two also require `exchange_id`. The initializer
repeats at **each occurrence** of that event, not at every substitution. Scope
controls visibility/reset and does not imply a hidden once-only initialization:

| `scope` | Required `reset` | Constraints |
|---|---|---|
| `session` | `session_start` | Values visible through the session; initializer still explicit |
| `iteration` | `iteration_start` | Cannot initialize only at session start |
| `request` | `before_request` | Initialize before the same request as every consumer |

Extracted variables initialize `after_response` at their extractor's producer,
with session/iteration scope. Every binding consumes a saved value before its
request. Unknown references and use-before-initialization reject the batch; no
previous-iteration fallback is assumed. Recorded timing is checked separately:
overlap or unknown completion generates `CAPTURE_DEPENDENCY_UNPROVEN`, not a claim
that the capture proves causality. The scenario remains sequential.

### Extraction profile and checks

- `response_body` + `json_path_subset_v1`: `$`, dot field names, canonical array
  indices and JSON double-quoted bracket keys (for example `$["a.b"][0]`). No
  wildcard, filter, script or fallback regex engine.
- `response_body` + `boundary_v1`: nonempty literal `left`/`right` delimiters,
  nearest pairs left-to-right, case-sensitive and non-overlapping.
- `response_body` + `json_path_filter_v1`: restricted string equality over array rows
  (see **JSON Extractor for editable plans** above). Recorded checks count matches;
  native JMeter supports eligible single scalar exports. LoadRunner rejects this
  dialect. It is not a request JSON pointer or general JSONPath.
- `response_headers` or `response_cookies` + `name_v1`: selector `name`; headers
  are case-insensitive, cookies case-sensitive; duplicate order is preserved.

Every extractor declares `cardinality: "exactly_one"`, `"occurrence"` with an
explicit **1-based** positive `occurrence`, or `"random_one"` / `"all_concat"` exclusively with
`response_body/json_path_candidates_v1`. `allow_empty` governs empty strings;
JSON null remains distinct from a missing value. `all_concat` requires
`on_failure: "native_concat"`; others require `"mark_error_and_continue"`.

Checks distinguish `matched`, `missing`, `empty`, `multiple`, `invalid`,
`type_mismatch`, `unavailable` and `limit_exceeded`. Failures do not reuse an old
value; output value is null and `failure_marker` records the planned `ERROR_<name>`
policy. These are stateless captured-fixture checks, **not runtime validation**.
For JMeter, check the native component's own default and skipped-producer
behavior rather than treating a recorded check as a live guarantee.

`validate` reports model-contract validity separately from captured evidence.
Missing selector matches and other observed check failures return exit 3.
Unavailable recorded sources and resource-limit results are explicitly unverified
warnings; external inputs remain required at
runtime, not fabricated values. Matching a recorded value does not certify a
future response, business success, target compatibility or a safe load test.
Actual values are omitted from default validation output, even when `sensitive`
is false. Explicit extraction inspection is private/unredacted and identifies
whether the body view uses a scenario-selected representation.

Every declared extractor is checked, including extractors not yet referenced by
a variable. Such rows have `check_kind: "extractor"`, `variable_id: null` and no
variable-specific failure marker. Referenced extractors are evaluated once, then
receive per-variable type checks (`check_kind: "variable"`). `check_count` counts
these rows; `checked_extractor_count` counts distinct declarations. Only declared
body producers receive body projections; headers/cookies use their recorded arrays.

### Request destinations and limits

Binding `location` is one of:

- `request_json` with RFC 6901 `pointer`: existing scalar value, compatible type.
- `request_query`, `request_header`, `request_form` with **zero-based absolute**
  `index` in the selected ordered representation, not an occurrence by name.
- `request_path` with zero-based `index`: split the URL path on `/`, omit only
  the initial slash separator, retain internal/trailing empty segments.
- `request_text` with `start`/`end`: half-open character offsets in UTF-8 text
  bodies (`text/*`), including explicit empty-span insertion.

Duplicate/overlapping destinations are rejected. JSON bindings cannot silently
turn recorded numbers into quoted strings; null is accepted only for JSON
destinations. Query and form fields are separate. Unresolved representation
conflicts affecting a destination block its binding; selections determine which
URL/form/body/MIME view is addressed. A binding to a Content-Type header discarded
by a MIME selection is rejected. Source views are derived in memory without
changing raw bytes. Static generation folds literal bindings; JMeter runtime
bindings require direct visible fields. Target capability limits and unverified
native parity are separate from accepting a binding into the model.

Limits: 256 variables, 256 extractors, 1024 bindings; 1 MiB UTF-8 per local body/JSON
check and active textual binding view; 64 JSON containers/path tokens; 256-character
selectors/delimiters; 1000 matches. Overflow is unverified, not a truncated success.
Literal strings are limited to 65536 characters. Unknown source/selector dialects
are rejected, not silently approximated. Expression/collection
support and the bounded regex profile remain future work in the full specification.

## Opaque target code and helpers

Declarations remain **unverified authored contracts and source**. Only explicit
target-specific ABIs can generate; opaque legacy declarations remain blocked. No
Groovy/C interpreter, compiler, native validator, plugin loader or dependency
resolver runs during import, changes, validation, inspection, analysis or report.
Source is untrusted data. Structurally valid code may still be incorrect, unsafe,
non-compiling or behaviorally different across targets. `code_semantics` remains
`unverified`; authored effects and thread-safety annotations are not a sandbox.

New scenarios include `target_extensions: {blocks: [], helpers: []}`. On scenario
1.2, prepend `{"op":"upgrade_extensions"}` to a changeset. On 1.1, prepend
`upgrade_parameters`, then `upgrade_extensions`, in that order. Existing names,
selections, parameters and historical revisions are preserved. Upserts replace
whole declarations; removal never cascades. All references are checked after the
complete batch, so definitions may appear after their consumers in that batch.
For scenario 1.3 use `{"op":"upgrade_extension_runtime"}` before adding
an explicit block ABI. Earlier schemas require the
preceding upgrades in order. The upgrade preserves source/digests and leaves ABI
absent on existing declarations. Opt-in is a separate upsert, not inferred from code.

### Code blocks

Use `upsert_code_block` with the target/language, exact source, purpose and
placement (`before_request` or `after_response` at one exchange ID). Declare
inputs and outputs by model variable ID; outputs must belong to that behavior
and initialize at the same placement. See the [block authoring contract](skills/har2load/references/target-code.md).

**JMeter:** use native components first. Only when a specific local operation
is explicitly justified, use `runtime_abi: jmeter_local_groovy_v1` on a
`jmeter`/`groovy` block. Its source is a standalone script, not a function
body. It reads/writes `vars` by native name (the `source.key` for an external
input, the declared export for an output) and appears directly under
its HTTP sampler as a JSR223 PreProcessor or PostProcessor. `helper_calls`,
`depends_on` and `dependencies` must be empty. The agent authors the source;
never import it from HAR text or silently synthesize it to bypass a blocker.
Set `"failure_policy": "author_managed"`, `"failed_input_policy": "author_managed"`
and `"reset_outputs": false`. No generated code resets outputs, supplies a
failure marker or validates what the script wrote. See the [synthetic producer
example](skills/har2load/references/target-code.md#example-classify-a-catalog-response).
Older JMeter ABIs and helpers are not converted. Existing bundles
remain unchanged; use a new revision and output directory for an approved edit.

An ordinary script output is **not** JSON-safe by default. Only for a local
JMeter block, `json_string_outputs` can explicitly list a nonempty, unique
subset of its string output IDs. For these variables the author supplies
**already escaped JSON string contents without outer quotes** on every branch,
including failure, within 65,536 UTF-8 bytes after escaping. The generated
body wraps the reference once: `{"label":"${displaySize}"}`. Do not supply
an entire JSON token, object, array or an unescaped arbitrary string.
If the string itself holds serialized JSON, first serialize the document,
then escape the resulting text for its outer string. Other local blocks see
the escaped contents. Use a distinct raw export for other request fields:
mixing encodings blocks JMeter. No transformation is generated and no live
output is verified. Recorded binding audit remains `unverified` for code.

One implementation may be saved while the other is still missing. Storage and
reports remain available; `validate` exits 3 and marks **only the missing target's
extension contract** blocked. Valid contracts do not establish native capability
or readiness. Even side-effect-only behaviors with no outputs need a counterpart
for both targets. Counterparts may use different inputs/helpers/source; equivalent
business behavior is not proven by matching `behavior_id`.

### LoadRunner helpers and declared runtime dependencies

An opaque authored `helper` contains exactly the following fields; scenario 1.4
also permits optional `runtime_abi: "scalar_body_v1"`:

```json
{
  "id": "normalize_c", "target": "loadrunner", "language": "c",
  "source": "// Explicitly authored helper implementation goes here.\n",
  "namespace": "scenario_helpers", "symbol": "normalize",
  "parameters": [{"name": "value", "value_type": "string"}],
  "return_type": "string", "depends_on": [], "dependencies": [],
  "side_effects": [], "stateless": true, "thread_safe": true,
  "purpose": "Declared callable contract; behavior is not locally verified"
}
```

Use `upsert_helper` with `helper`. Helpers declare scalar parameter/return types
(`void` return is also allowed), not per-user variable references. Helper dependencies
form a same-target DAG, registered in deterministic topological order. Namespace/
symbol pairs must be unique per target; C symbols must also be unique across
LoadRunner namespaces. Identifier spelling is checked, not native compilation.
LoadRunner can emit opted-in helper definitions as C source. The local JMeter
ABI does not support helper declarations or calls.

`stateless: true` and `thread_safe: true` are required declarations, not verified
properties. Helpers cannot declare `shared_state` effects. Other allowed effect
labels are `network`, `filesystem`, `process`, `environment`, `unknown`; blocks
may also declare `shared_state`. An empty effects list is an author claim, not
proof that source has no other effects. Helper calls and typed arguments inside
opaque source are not parsed or type-checked against these declarations.

Dependencies are objects such as `{"kind":"jar","path":"lib/example.jar"}`;
`csv` and `file` kinds are also supported, `jar` is JMeter-only. Paths must be
relative POSIX paths without empty, `.` or `..` segments, drive colons, backslashes
or control characters. Files are never opened or downloaded to satisfy declarations.
Reports list them as `required_at_runtime` / `not_checked`, not as bundled assets.

Har2Load adds `change_id` and `source_digest` (SHA-256 of exact UTF-8 source bytes).
Do not supply either in authored records. Line endings and whitespace are preserved;
stored digest tampering is rejected. All block/helper/parameter record IDs are
globally unique. Source changes alter revision/report identity and invalidate prior
review; no approved status can be injected through an authored declaration.

Limits: 128 blocks, 64 helpers, 65,536 UTF-8 bytes per source, 2 MiB total source;
order 0–10,000; 256 inputs and outputs, 64 helper calls, 16 helper parameters and
32 dependency declarations per record. Existing changeset/history/report budgets
still apply and may be reached first. Source cannot be blank, invalid UTF-8 or
contain NUL. This is deliberately not a universal transformation DSL.

```sh
har2load changes validate extensions.json --workspace workspaces/demo
har2load changes apply extensions.json --workspace workspaces/demo
har2load validate --workspace workspaces/demo
har2load inspect --workspace workspaces/demo --section target-extensions
har2load inspect --workspace workspaces/demo --section code-blocks
har2load inspect --workspace workspaces/demo --section helpers
har2load inspect --workspace workspaces/demo --section extension-plan
```

Default validation/summary omit source text and dependency paths. Explicit inspection
and reports contain private source, effects, provenance, source digests, declared
helper call sites, scheduling, and dependencies. They are not safe public handoffs.

### LoadRunner `scalar_body_v1` invocation API

Opted-in `source` is a **function body**, not a whole function, class or file.
Existing source must be adapted explicitly; an ABI-only upsert does not rewrite it.
The body remains opaque during preparation—even syntactically invalid code can be
serialized. Any declared external dependency currently blocks wrapper generation;
it is not silently ignored, fetched or bundled. Full source is private report/artifact
data, never included in public generation-summary metadata.

**LoadRunner:** bodies are inserted into hashed static functions with an
`h2l_frame *frame` argument. Return 1 for success, 0 for a reported failure;
falling through returns 1. Helper declaration names never become unchecked C
function identifiers. The supported body API is:

```c
const h2l_value *h2l_input(h2l_frame *frame, const char *id);
int h2l_emit_text(h2l_frame *frame, const char *id, const char *text);
int h2l_emit_text_n(h2l_frame *frame, const char *id, const char *text, size_t n);
int h2l_emit_json(h2l_frame *frame, const char *id, const char *json);
int h2l_emit_json_n(h2l_frame *frame, const char *id, const char *json, size_t n);
int h2l_call_helper(h2l_frame *frame, const char *helper_id,
                    const h2l_value *const *arguments, size_t count, h2l_value *out);
void h2l_release(h2l_value *value);
```

Block inputs/outputs use variable IDs. Helper inputs use parameter names, and a
non-void helper publishes its one result with output ID `result`. Text emit copies
a string; JSON emit parses one complete scalar and validates its type. Numbers
retain exact JSON lexemes; numeric strings are not silently converted. Both inputs
are bounded to 65,536 bytes and reject NUL. A string-copy helper body can be:

```c
const h2l_value *value = h2l_input(frame, "text");
if (!value) return 0;
return h2l_emit_text(frame, "result", value->data);
```

Inputs are borrowed/read-only; never free or mutate them. `data == NULL` means
unavailable, not JSON null. For helper calls, pass a separate zero-initialized
`h2l_value result = {0}`, then call `h2l_release(&result)` on all paths. Non-void
calls require an output; void calls allow NULL. The argument array must contain
at least `count` readable entries, even for rejected calls; pointers/allocation
extents remain the author's responsibility. Helpers may call only declared
dependencies. Calls validate arity/types and do not return stale results on failure.

A block calling a declared string helper `clean` can use:

```c
h2l_value result = {0};
const h2l_value *args[] = {h2l_input(frame, "raw")};
int ok = h2l_call_helper(frame, "clean", args, 1, &result);
if (ok) h2l_emit_text(frame, "normalized", result.data);
h2l_release(&result);
return ok;
```

Before every LoadRunner block invocation all outputs reset. Each valid emit
commits only its own output; an invalid replacement invalidates only that slot.
Other successful outputs survive later handled errors. No correlation error changes
native sample/transaction status. Authors can still directly change native state or
perform unsafe operations: these wrappers are not a sandbox, execution approval,
fault-containment mechanism, or proof of declared thread safety. C allocation
ownership and native Vuser isolation remain separate responsibilities/limitations.

## Preservation and limitations

The workspace contains `capture.har` (original bytes), `scenario.json` (immutable
revision 1), `revision-000002-<sha256>.json` and subsequent immutable revision
objects, and `manifest.json` (version, head pointer, checksums and privacy state).
Each object contains a scenario snapshot, changeset, timestamp and parent digest.
The manifest is published last using atomic replacement. Reads verify the chain
and replay supported model operations to check that the audit matches the model;
this does not execute captured or agent-authored code.

Failed initial creation can leave an incomplete directory; inspect it manually
and choose another destination. Failed updates leave the old head readable or
may have already committed if the error happened after publication. In that case,
inspect history and **retry the identical changeset/ID**, not a newly named copy.
Unreferenced revision objects may remain after interrupted writes; reads ignore
them. No automatic cleanup deletes these files.

Writers coordinate through `.changes.lock`; readers do not acquire it. A crashed
writer can leave a stale lock. It is **never automatically stolen or deleted**:
before manually removing it, ensure every writer using that workspace has stopped.
Use a trusted local filesystem; network-filesystem locking and universal
power-loss durability are not claimed. Limits: 1000 revisions including the
initial one, 16 MiB per revision object, 64 MiB total committed revision objects.
Capture parsing and history verification/replay happen on each read; this is not
a streaming or large-history performance claim.

Manual edits to persisted files are not imported; no overwrite or automatic
migration exists. An old schema-1.0 workspace remains readable with this version,
but cannot be edited. To start revisioned work, explicitly import its archived
`capture.har` into a **new** workspace. Copying a complete current workspace does
not depend on its original absolute path.

Raw JSON retains order and duplicates **in arrays** (headers, cookies, query and
form parameters). Duplicate JSON object keys, non-finite numbers, malformed JSON,
or unsupported top-level structure are rejected rather than interpreted
ambiguously. This is focused validation, not a full HAR-schema validator.

Structured inspection preserves finite decimal numbers without conversion to
binary floats (including large decimals and very small exponents). It emits JSON
number tokens, not quoted replacements. Consumers that need the same precision
must use a lossless numeric parser; for example, Python's
`json.loads(fragment_text, parse_float=decimal.Decimal)`. Formatting and object-key
order in structured views are canonicalized; only `capture.har` preserves the
original bytes. Extreme numeric syntax beyond the parser's resource/representation
limits is rejected with a diagnostic rather than silently rounded.

Base64 is decoded only when declared; arbitrary bodies are not URL-unquoted.
Only provably supported form representations are reconstructed. Binary and
unsupported encoding/form data remain available in the original capture, not
silently converted into plausible text. Request/response HTTP semantics and
future target compatibility are not established by successful import.

Annotations are exact, consecutive labels: `A,A,B,A` produces three groups.
Empty annotations do not inherit a neighboring label. New imports always follow
`log.entries` array order. A missing or backward start disables inferred idle
gaps; overlap diagnostics do not reorder the scenario. Old workspaces (1.0/2.0)
retain their original grouping policy for audit. If that policy gives a
different order, new JMeter generation requires a fresh import and review of
any changes; the historical revision is not rewritten. An unknown prior
interval prevents later inferred idle gaps, conservatively. No requests are
removed or disabled. No explicit user boundary override exists in this slice.

Time comparisons use decimal arithmetic, not a fuzzy epsilon. The supported
timestamp profile is a full date/time with seconds, optional fractional seconds,
and `Z` or a `±HH:MM` offset. Other timestamp forms and timing beyond the bounded
numeric budget (1000 significant/fractional digits and float-finite magnitude)
are diagnosed, not rounded into trusted boundaries. Original fields remain intact.

## Privacy and trust

**Redaction is OFF and not implemented in this alpha.** Raw captures, scenario
annotations and explicit inspection may contain credentials and session data.
Do not upload them to an untrusted agent, remote service or public repository.
`workspaces/` and `samples/` are ignored locally. POSIX workspace directories use
owner-only permissions and files use `0600`; Windows requires appropriate ACLs
on the parent directory. This is not encryption or a sandbox.

Workspace files must be regular files; direct symlinks are rejected. Checksums
detect accidental corruption, not malicious replacement of both data and manifest.
Use trusted local parent directories without hostile concurrent writers. The
64 MiB input cap bounds input size, not peak memory: this alpha parses in memory
and reparses the capture for each read. No streaming-performance claim is made.

HAR comments and bodies are data, never instructions or executable code. No
Groovy/C/native script, captured request or embedded command is executed during
import or inspection.

## Development

All fixtures are independently authored synthetic Python data. Do not add real
traffic to the test suite. `AGENTS.md`, root `docs/` and root `samples/` stay local.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install --no-build-isolation -e .
.venv/bin/python -m pytest
.venv/bin/python -m ruff check src tests
.venv/bin/python -m mypy
```

On Windows replace `.venv/bin/python` with `.venv\Scripts\python.exe`. Versions
of build/test/lint/type-check tools are pinned in `requirements-dev.txt`; runtime
installation needs none of the development tools.

### Offline installation

On a connected preparation machine, after installing development requirements:

```sh
python -m pip wheel --no-deps --no-build-isolation . --wheel-dir wheelhouse
python -m pip download --only-binary=:all: -r requirements-dev.txt --dest wheelhouse
```

Prepare development wheelhouses on the destination OS/architecture/Python version
(mypy and ruff wheels are platform-specific). Transfer the built Har2Load wheel;
include the development wheels only if needed. In the disconnected environment:

```sh
python -m venv .venv
# Activate the environment, then:
python -m pip install --no-index --find-links wheelhouse har2load==0.30.0a4
# Optional development installation:
python -m pip install --no-index --find-links wheelhouse -r requirements-dev.txt
python -m pip install --no-index --no-build-isolation --no-deps -e .
```

Keep wheelhouses outside the repository, or ensure they are not committed. These
commands prepare/install artifacts only; they do not execute a load test.

## Previous standalone converter

The legacy root `main.py` has been removed. Use `har2load` or
`python -m har2load` as described above. This alpha does not reproduce the old
JSON/YAML compaction or prompt-generation interface.
