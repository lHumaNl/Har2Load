# Capture notes — [UC / attempt]

- **Run:** [date, actual attempt directory, stock MCP version, finish/abort
  status; scenario and `recon-notes.md` paths and SHA-256 if supplied. Discovery
  is a lead only: record what the clean context actually showed. No session handles.]
- **Checkpoint:** [last action → verified result or uncertain; observed vs
  hypothesis; outstanding question, decision owner/status, next safe action].
- **Evidence:** [actual `raw.har` path] — SHA-256 `[hash of finalized file bytes,
  or pending/unavailable and why]`. All `entries[i]`
  below use the **zero-based** `log.entries` array in that exact file.
- **Derived input, if used:** [actual path, SHA-256, source→derived index map or
  exclusion diff; identify which file each non-raw reference points to].
- **Goal and completion:** [expected result; what actually appeared in the UI;
  what the traffic corroborates; what remains unverified].
- **Finish gate:** [last action; terminal UI and asynchronous results; finite
  requests drained, last required body verified, observation cutoff/deadline;
  streams, failures or pending work; graceful close confirmed? Offline raw
  body-check status, gap count and original indices. No payloads.]
- **Display assignments:** [map filename and digest, policy, assigned/unassigned
  counts; note prelude, ambiguous or conflicting rows using original indices.
  Interactive labels reflect the active step at request start, not a causal claim.]
- **SAZ ownership:** [final SAZ pending JMX stage and final HAR selection; if a
  separate full-capture preview was requested, give its source/path/digest,
  verified comments and gaps. Do not call that preview the load deliverable.]

## Route and choices

| Step | UI observed: trigger, options available for this object, actual choice | Expected → observed outcome | HAR verified: related entries or no distinct request observed |
|---|---|---|---|
| [number · action] | [describe meaningful choices and constraints; use safe aliases for private values] | [visible change or missing evidence] | [producer/consumer indices; distinguish a user click from auto-polling] |

For a discovered hidden control, cite the locator card, the scope and number
of eligible matches in the clean run's fresh snapshot, and the result of the
authorized action (or why you stopped). Do not copy replay coordinates.
If the result was not seen, say so. A screenshot from
discovery or a successful tool call is not a clean-run observation.

## Parameterization leads

| Parameter and scope | HAR verified: producer → consumer | Suggested strategy (hypothesis unless confirmed) | Engineer confirmed / open question |
|---|---|---|---|
| [field or group that must stay together] | [entry, request/response field location on each side; say “unknown” for a missing link] | [reuse a live scalar, choose one eligible row, generate independent input, or leave unchanged; explain why] | [which rule was actually approved, by whom/when; otherwise what needs checking] |

Example (synthetic): **UI observed** — choosing an image immediately showed an
upload indicator. **HAR verified** — `entries[4]` response `/fileId` is used in
`entries[7]` request `/room/mainPhoto` (pointers into the decoded JSON bodies).
**Hypothesis** — extract that scalar from the upload rather than generating a random
ID. This says nothing about which images are eligible for another room.

For a bounded choice, note what the limit applies to, which options were
available for this object, what was chosen, where it is sent and which later
fields must reuse it. For dates, distinguish a booking horizon from a maximum
duration. Record disabled days, server-provided slots, format or time zone only
when observed or confirmed; keep unresolved policy in the question column.

## Handoff

- **Business tree proposal:** [original major step → observed smaller actions →
  HAR indices, in source order]. Identify the prerequisite prefix separately.
  Keep the engineer's two choices independent: measured major steps (TC vs SC)
  and optional named SC substeps. Mark unanswered choices as pending.
  If named fragments are required, record the intended fragment name, role,
  steps and pinned entry indices, and whether the engineer confirmed the
  boundary. Reconcile opt-in `--tf` declarations from `steps --id` with the
  pinned entries. Distinguish auth, intervening bootstrap/background traffic,
  and the first business action. A declaration is not an approved layout.

- **Redirects, if any:** [source index/status → `Location` / `redirectURL`
  evidence → later candidate index or gap]. Do not paste token values, infer
  causality from adjacency, or move intervening requests to group related hops.

- **What could change at load-test time?** [If relevant: prerequisite observed
  during recording → different launch/iteration condition → affected list or
  action → recommended approach and why → decision requested from engineer
  (pending, or answer and source). Cite the list/filter request as well as the
  final write. Mark conditions not exercised as hypothetical.]
- **Background / exclusions:** [category, evidence, candidate vs approved, diff if any].
- **Gaps and questions:** [uncertain mappings, missing bodies, unobserved UI, business
  choices; never fill a gap with an inferred observation].
- **Review:** [pending, or critic's verdict with specific verified/disputed claims].

Use the operator's language. Replace the illustrative text with this run's evidence.
Do not paste credentials, cookies, tokens, full URLs with query values, bodies,
photos, or personal identifiers. Cite locations in the private HAR instead.
