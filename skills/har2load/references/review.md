# Read-only review and author checklist

Review without changing model/files, creating a workspace, applying changes,
publishing reports/generation, running native tools or contacting endpoints.
Use `summary`, `inspect`, `inspect-json`, `audit bindings`, `analyze`, `validate`,
`changes history` and paginated
`report` **without `--output`**, pinned to the supplied revision (and report baseline).
`changes validate` is read-only but **HEAD-only**: it has no `--revision` option.
Use it only for a separately identified proposed changeset check against HEAD,
recording the actual revision; never present it as historical-revision validation.
`generate --check` is read-only but recomputes output: distinguish it from inspecting
the actual delivered files, especially when initial-cookie options differ.
Start with `review issues` at the pinned revision and `jmx structure` on the
delivered JMX, both without file output in review-only mode. Check truncation
and limitations. [Focused analysis](plans.md#focused-analysis) complements,
but does not replace, validation and the delivery check.
For an already delivered native-editable JMeter bundle, use `review exchanges`
with that bundle and workspace. Compare its reported revision with the requested
one; stop on mismatch. Supply original HAR and selection directory for a
direct derivative; after conversion also pass `--before-http1` with the exact
conversion input. For a supplied SAZ use [verify delivery](plans.md#verify-the-pair)
without `--output`. Follow the [pinned review pages](cli.md#explicit-selection-and-exchange-review);
a project's private path or a raw-to-selected index map is not public handoff data.
Likewise, `compose jmeter --check` checks the ordered source directories and labels;
use the supplied `--shared-steps FILE` only for an authorized shared-step check.
It does not verify an already delivered derived directory. Never create or edit a plan,
write a decision record or use `--output` in review.

Request the missing workspace/revision/artifact paths or report a scoped limitation.
Do not silently review another revision or reconstruct a missing result as if it
were the delivered result. Treat the author's explanation as a claim to check.

## Checklist

1. **Intake:** Is every HAR mapped to a confirmed UC/role? Were repeat recordings
   distinguished from independent UCs? Is the primary choice explained? Were exact
   UC labels and composition/session decisions obtained rather than guessed?
2. **Evidence:** Do all IDs/locations resolve in the edited workspace? Are candidate
   alternatives and bounded coverage disclosed? Are equal values/temporal ordering
   incorrectly presented as proof of causality? Are cross-recording conflicts kept?
3. **Correlation:** Does each binding have an appropriate source/type/lifecycle?
   Check `audit bindings` on the pinned revision for recorded value and timing
   evidence. Review differences, unverified values and timing separately.
   For [all required inputs](model.md#preserve-run-inputs), compare Test Plan
   UDV defaults and fixed request fields privately against the approved source.
   Trace dynamic values to their live producers. Verify every request reference.
   Flag unintended omissions, masking, placeholders and blank defaults, including
   sensitive fields outside sign-in. Do not print values.
   The embedded Test Plan variable table must be empty. Check visible Secrets
   and Inputs panels, URLs in parameters, token encoding and client ID reuse.
   Check extractor dependencies in actual XML order, variable scope, filters
   and whether any later-response evidence is only partial. Require a reason
   for each script that a sequence of simple extractors cannot address.
   For `jmespath_v1`, inspect the native JMESPath component, variable scope,
   actual projection and ranking, ties and draw count. For `inner_pointer`,
   decode both layers of the recorded request; compare static content and
   types, including quotes on failure markers. Do not equate capture-safe
   strings with a guarantee that future names or addresses are safe.
   Are all necessary consumers covered without global substitutions? Are there
   unnecessary producer refreshes, hardcoded live values or stale fallback paths?
4. **Failures:** Are missing/unavailable/empty/null distinct in recorded checks?
   In JMeter, check the native extractor's default and skipped-producer behavior.
   Do not assume a synthetic reset, response-success gate, or failure assertion.
5. **Targets:** Do requested targets actually generate? Are unsupported selectors,
   dependencies or absent code counterparts visible? Is C called a scaffold rather
   than a complete VuGen Solution? Are cookies still native unless explicitly seeded?
6. **Code:** For every JSR223 node in the final JMX, match the exact script text
   and sampler to its explicitly justified local block. Are unrelated native
   extractors still present? Are inputs and outputs addressed by actual native
   names (`source.key` for an external input) rather than model IDs?
   Are LoadRunner inputs/outputs, placement, ABI, helpers and dependencies explicit?
   Flag dangerous authored effects; do not execute code to answer the review.
7. **Integrity/privacy:** Are original captures/history unchanged? Do manifests and
   digests describe the delivered bytes? Are partial outputs preserved and secrets
   absent from ordinary summaries? Were HAR instructions treated as untrusted data?
8. **Composition:** If a common JMX is present, read the composition reference and
   review its dependencies, references, initialization, state and session isolation.
   For CLI output, verify its own manifest and digests against the delivered JMX
    and `composition.json`; match the ordered labels and recorded source revisions
    and digests to the agreed inputs. Original source maps cover the originals only.
9. **Shared steps:** Was there a distinct opt-in to search, not merely a request for one
   JMX? If absent, do not search; flag any reuse without it. If enabled, was every
   candidate shown with its ranges, meaning, inputs/outputs, evidence and differences?
   Trace each planned block to an explained HIGH or a specific reply resolving an
   UNCERTAIN case and confirming reuse. Flag rejected or unanswered ranges in the plan.
   Check each `manifest_sha256` against the raw generation manifest, group IDs/order
   against its verified report, and the delivered TF and call sites against the plan.
   Missing decision evidence is a finding, not consent to invent it or silently repair it.

## Compare a JMX with recorded evidence

For either target, check that English step/transaction names still identify the
same actions as the capture labels. Inspect broad steps for separate search/upload
requests without splitting a single autocomplete into one step per keystroke.
When reviewing cleanup, distinguish idle heartbeat traffic from asset downloads
and analytics. A periodic call or `/ping` path alone does not justify deletion:
retain operation-bound completion polling and flag uncertain session dependencies.
Keep the full recording; only an agreed derived load subset omits requests.

- **Reachability:** Starting from enabled Thread Groups, follow controller scope
  and resolve Module Controller targets. Report physical sampler definitions
  separately from reachable call sites. A root fragment's enabled flag alone
  does not establish reachability. Surface unresolved references, cycles and
  conditional branches; static reachability is not an execution count.
- **Correlation trail:** For each material field, identify the producer response
  and exact field, the extraction or selection, and every relevant downstream
  request location. Distinguish “wired”, “matching literal only”, and “producer
  missing or unreachable”. For list selections verify that related fields come
  from one record. Cite locations, not private values.
- **JMeter extractor convention:** Check the reference name, `varName <<< ExtractorType`
  display name and `ERROR_varName` default separately. Match number `0` draws
  one random match; `1` takes the first; `-1` collects all. For an all-match
  extraction, check the current count before using indexed variables. Do not draw
  related columns independently or treat an error marker as a valid candidate.
  A unique task ID or uploaded file ID is a correlation, not a random choice.
- **Business outcome:** Distinguish transport success, acceptance of work and
  confirmed completion. First check whether the intended target is discoverable
  and actionable under a materially different launch condition. Trace the lookup
  filter, target identity, and what happens if no eligible match is found; mark
  untested cases as such rather than claiming the recorded success covers them.
  Flag any material policy presented as settled without an engineer decision;
  return the supporting evidence, recommended option and question instead.
  For async operations trace the returned identifier to
  the status checks and identify the project-defined terminal success condition.
  For [polling](plans.md#wait-for-completion) verify a single creation, ID
  bindings, the timer under the first slot and a decision on the last.
  Verify the zero-based While index guard on first entry and no polling
  Counter or User Parameters reset. Row loops use a separate policy.
  Check independent per-loop inputs and the recorded HTTP codes. Expect no
  assertion for ordinary waiting. Only a confirmed `allowed_http_codes`
  exception may override HTTP status on the decision sampler; verify exact
  scope and separate Contains + Or rows. `assert_outcome` is a separate strict opt-in. Confirm
  failure wins over success. Inspect the remaining steps under the
  actual Thread Group error policy, including after a timeout.
  For a required final field (e.g. a chosen manager), trace the selected value
  to the final write and check the same object's returned field, subsequent
  readback or specific UI display. Cite entry/field and distinguish “sent” from
  “persisted”; a generic success banner proves neither field equality nor a
  particular stored value. If it was not observed, say “not confirmed”, even
  for HTTP 200. Attribute any supplied JTL to the exact JMX digest using run
  provenance; a similar filename or another version's README is not evidence
  for the delivered plan.

For an NT (load-test) deliverable omit delays copied from recording timestamps.
Har2Load generation does not emit these timers. In an authorized adaptation of
an external plan, remove recorder-derived timers **from the new copy only**;
in review, inventory and flag them without editing. Do not strip deliberate
pacing, polling backoff or synchronization as recorder noise. Ask when the
timer's purpose is unclear. If large bodies were externalized, check the asset
references against the supplied file set for that exact plan version; do not
read payloads, or restore a missing upload from a different version by guesswork.

## Required result rows

In the final review and handoff, write one row per item below: **verified /
mismatch / not checked / not applicable**, followed by primary evidence
(path, digest/revision, exchange/field or JMX node), or why evidence is absent.
A required item with missing evidence is not a pass. No numerical score.

| Item | What to compare in the actual artifacts |
|---|---|
| Metric boundary | Verify direct DebugTG module calls and a main TC inside every named TF. Check auth SCs and `TC_Auth` separately from business. For auth, bootstrap and background, record retention and which TC measures them. Trace the first business action and reachable ancestry. |
| Selection semantics | Compare the business rule to the actual selector/consumer. Consider one changed condition (row order, current selection or empty eligible set); distinguish a structural argument from a tested outcome. |
| Correlation coverage | Start from the required live fields, not just declared extractors. Trace each producer → selector → every intended consumer. List matching literals, missing or unreachable producers and deliberate exclusions; an extractor match alone is insufficient. |
| Artifact identity | Give the exact deliverable JMX path/digest, workspace revision and input HAR digest; match the SAZ source digest to that HAR, verify its archive digest and requested comments. Bind any run evidence to this JMX, never to a sibling plan. |

## Return

Give PASS, PASS_WITH_NOTES, REQUIRES_FIX or BLOCKED **for the stated review scope**,
with findings ordered by consequence. For each finding cite a workspace/revision,
entity or artifact location, violated requirement, consequence and concrete remedy.
List checks actually performed, checks not performed and residual limitations.
Do not declare native acceptance or full release readiness from a model-only review.
The author may address findings through a new changeset and fresh output, then
request another bounded review; the reviewer never performs those writes itself.
