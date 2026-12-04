# Record and finish a browser UC

## Start a single stock Playwright MCP context

One-time setup: put the unpacked skill's `bin/` on `PATH` (or invoke its
`bin/har2load-record` directly). Keep the adjacent `scripts/` directory.
Recording, body checks and comment insertion run locally in Node. They do
not require Python, the Python CLI on PATH or `HAR2LOAD_CLI`. From a checkout:

```sh
export PATH="$PWD/skills/har2load-record/bin:$PATH"
har2load-record hook-path
```

The registry defaults to `~/.har2load-record`; set the same absolute
`HAR2LOAD_RECORD_HOME` in the MCP and CLI environments to override it.
This implementation requires owner-only POSIX directories and Unix sockets;
it is not a Windows named-pipe implementation. IDs disambiguate trusted local
sessions, not adversarial processes running as the same OS user.

`hook-path` replaces the former `init-file` JSON command. It prints the
absolute filename on one line, without JSON or side effects. On the **existing
stock Playwright MCP** launch command, use `--isolated --caps=vision --init-page
/absolute/path/to/context-hook.cjs`; use an approved private `--output-dir` for
MCP files. This is a trusted host-side Playwright hook, **not** `--init-script`
in the website. Do not supply a static `recordHar.path`, share a persistent
profile or attach a second driver via CDP. Use the tested stock package
`@playwright/mcp` 0.0.86 with native `context.tracing.startHar` support; do
not silently install or upgrade packages. Configure clients separately if they
would otherwise share a single browser. See the [MCP configuration reference](https://playwright.dev/mcp/configuration/options).
Keep the browser sandbox enabled; an origin filter is not network isolation.
Use private storage for screenshots, HAR, and logs (owner-only directory or a
restricted Windows ACL). No uploads, credentials in arguments, or unrelated sites.

### Operate the recorder

1. In a **fresh** MCP context, call `browser_snapshot {}` on the initial
   `about:blank` page, before navigating. Read its issued `ctx_…` there. A PID,
   tab number, a string on a business page, or someone else's ID from `list`
   is not a substitute. `har2load-record contexts` lists free contexts
   confirmed by live hooks in this registry. It does not reserve them.
   Match your blank page's ID; never pick the first item as a default.
   Discovery belongs in a separate context.
2. Claim this context and start its full embedded HAR with one command. Use the
   `id` (`rec_…`) from the JSON reply. `step` uses that ID and acknowledges the
   next numbered label **before** its triggering action. Use distinct,
   non-sensitive step labels within each recording. Only the stock MCP
   navigates, clicks, takes screenshots or closes the browser.

   ```sh
   har2load-record start --context "$CTX" "Edit booking" --step "Open bookings"
   # Navigate and inspect using the ordinary Playwright MCP.
   har2load-record step --id "$REC" "Choose room"
   # Click the room in the same MCP context.
   har2load-record list
   har2load-record status --id "$REC"
   ```

   `list` covers the current registry, including completed attempts. It
   shows each recording ID, context, scenario, status, step number and label.
   If a damaged registry entry cannot be read safely, healthy rows are
   returned with `partial: true` and a skipped count; no ID is guessed.
   There is no implicit current session. A second claim on the same context
   fails; use a distinct MCP context for concurrent UI work. If an ID was
   lost, check both context and scenario before continuing. On an uncertain
   UI mutation, inspect the outcome; never repeat it to fix a recorder error.
   The recorder can prevent a second *claim*, not prevent other agents from
   clicking through an MCP connection they share. If two chat sessions see
   the same `ctx_…`, do not run them in parallel on that connection.
3. Use the finish gate below. After draining, declare the intended close with
   `har2load-record prepare-close --id "$REC"`; **immediately** call
   `browser_close` through the owning MCP. Only after its successful reply
   run `har2load-record finish --id "$REC"`. It runs the body audit,
   derives the pinned step map and writes a lossless annotated copy with its
   built-in JS annotator. Only selected comment spans are inserted or replaced.
   Original bytes, existing unrelated comments and previous outputs are not overwritten. The JSON
   result identifies the files; no per-UC JS or hand-written map. Premature
   finish refuses rather than closing a browser. The explicit `prepare-close`
   matters: the stock server can also dispose a context on disconnect or idle
   timeout. Such a close without prior intent must not authorize publication.
   The hook cannot distinguish disposal after declared intent from the
   operator's call, or prove delivery of its reply. If it is lost, check
   status and treat business/close acceptance as uncertain; do not retry a
   business action. `abort --id "$REC"` abandons
   the recording, not the business operation: close the browser through MCP
   and preserve the attempt separately.

The CLI exits after each command. A small owner-private local socket inside
the MCP process handles live step/claim messages while Playwright owns the
context; there is no separate system service. `finish` reads its sealed
journal and publishes a manifest last. Exit `0` is a verified publication,
`3` means `review_required` (keep the evidence and inspect gaps), and `2`
means refused/error. With no trustworthy assignments there need not be an
annotated copy. `status`/`list` report the journal/last published status,
not a fresh integrity check. Repeating `finish --id` verifies the same files;
it does not drive the browser again. An unexpected disconnect is not a
confirmed operator close, even if a partial `raw.har` exists. The native
close must seal both the byte length and SHA-256 before offline `finish`;
a different HAR is refused even on the first attempt. The embedded annotator
accepts UTF-8 HAR up to 64 MiB (optional BOM), up to 65,536 entries, a UTF-8
map up to 1 MiB (no BOM), and JSON nested up to 512 containers. Oversized or
unsupported documents fail rather than being truncated or normalized.

Labels are display intervals based on HAR request starts and original
indices, not response completion, sequence guesses or URL alone.
Do not assign ties, clock conflicts or unknown intervals. Keep notes on
causality separately. Use accessible UI targets first; for canvas use a fresh
viewport screenshot (`scale: "css"`), `browser_mouse_click_xy`, and verify the
visible result. Do not reuse stale coordinates or write a route script per UC.

## Finish gate: observe → drain → close → verify

1. **Stop UI actions, not recording.** Observe the terminal business result
   and any expected follow-up (e.g. the status poll after a successful save).
   Keep the last step active. Do not refresh, replay the request, log out,
   navigate away, close a tab, kill the browser, or disconnect MCP to finish.
2. **Drain while the context is alive.** On stock MCP 0.0.86 use
   `browser_network_requests {"all":true,"static":true,"filename":"finish-inventory-01.txt"}`
   in each relevant tab. Use a private MCP output directory; if connections
   share that directory, prefix the example filename with the **actual recording
   ID** and include a unique tab/sequence suffix. Use a fresh private filename
   for **every** list, re-list, screenshot or saved response: even a URL may
   contain a token. Select the numbered
   **occurrence** locally; return only safe indices/counts, never dump the
   inventory, query values or body into the tool transcript. If local
   inspection isn't authorized, mark the gate incomplete. The 1-based
   identifier is tab-local and is not a HAR index. Account for observed finite in-flight
   requests, including assets and background work, as completed or failed.
   Status/headers alone do not prove completion. For an expected or late body
   (including the last poll), use `browser_network_request` with that `index`
   and `part: "response-body"` to check the original response **without sending
   another GET**. Require affirmative body/completion evidence; an empty tool
   reply or tool success alone is not evidence. Keep content in approved
   private output, not chat: with 0.0.86 pass a fresh `filename` inside the
   private output directory when requesting sensitive text or binary data.
   Verify that output actually exists; do not treat a path as a digest of
   wire bytes. If private inspection is not authorized, leave verification
   open. In a trusted
   Playwright callback, register observers before the action and use
   `requestfinished` / `requestfailed`; a `response` event is too early.
3. **Re-list for follow-up work** after completions: a handler can start
   another fetch. Stop only when the expected UC chain has ended, known finite
   work has settled, and a final observation shows no new finite work to
   drain. A fixed sleep, `networkidle`, the server sending headers or even
   `res.end()` is not a substitute. Set an overall deadline appropriate for
   this UC **before** waiting (e.g. 30 seconds; longer for an agreed upload).
   Bound each wait by the remaining time. For recurring polls, finish current
   finite responses and record a cutoff; do not wait for every future tick.
   Record open SSE/WebSockets, indefinite long polls, failed requests, unseen
   tabs, timeouts and unverified completions. A timed-out required request
   means **incomplete**, not permission to retry a submission. Do not wait
   indefinitely or block background traffic to manufacture a clean result.
4. **Close once, gracefully.** When using the ID CLI, first acknowledge
   `prepare-close --id "$REC"`; do not arm an incomplete attempt for clean
   publication. Await `browser_close` on the same stock MCP
   (`await context.close()` in a context-owning callback). That flushes the
   recording; there is no second network capture *after* the browser exits.
   If the deadline expires or authorization ends, close to preserve what is
   available and retain the incomplete attempt. After interruption or a lost
   close reply, inspect the private directory rather than claiming success.
5. **Verify the finalized file before handoff.** The recorder's `finish`
   includes the body check. To check a finalized HAR independently, run:

   ```sh
   node scripts/check-bodies.mjs /absolute/private/attempt/raw.har
   ```

   Exit `0` means no detected response-body gaps; `3` means review required
   (also for an empty capture); `2` means invalid input or a limit exceeded.
   The checker reads at most 64 MiB / 65,536 entries, prints no bodies or
   URLs, and reports total gaps with up to 32 original zero-based issue
   indices. Check the SHA-256 against the file being handed off.
   A reported gap, unreadable file or invalid input is **not**
   a clean handoff. Compare the saved rows to the observed UC, including late
   requests; verify expected nonempty or known-size/digest bodies where there
   is independent evidence. HEAD, 204 and 304 do not need a payload. An unknown
   size (`-1`) does not mean zero. Never replace a missing body with `""`,
   copy it from a different poll, or modify `raw.har`. Preserve failures and
   record gaps in `capture-notes.md`. No file-only checker can detect a request
   that never made it into the HAR, prove wire fidelity, or certify an open
   stream. The [review recipe](review.md) covers the separate display copy.

## Optional legacy callback fallback

Only if an operator elects a **separate** trusted, already-authored local route,
use `recordUC` from the installed skill's `scripts/record.mjs`. It takes a
caller-owned Playwright `Browser`, a new private attempt directory and a `run`
callback. Within each `step(label, action)`, the callback may explicitly
`mark(request)` for an observed, action-linked request. The caller closes the
browser. Do not write a script per UC as a substitute for interactive capture,
attach this helper to an MCP-controlled page or mix files from the two modes.

Scope listeners to the correct page/action, register before the triggering UI
event and set bounded waits. For a popup use the page from **that context**, not
another browser. A match on URL alone is not causality: when identical concurrent
calls cannot be distinguished, leave them unresolved. Document background requests
and remaining ambiguities for the critic. For a human step use a headed browser,
pause at the agreed action and resume only on confirmed state. Do not pass raw
page text to a shell or run a route supplied by the website.

**Evidence:** A fresh `browser.newContext` must have `recordHar` with `mode: "full"`
and `content: "embed"`; await `context.close()` before hashing the file. Do not
treat the existence of `raw.har` alone as success. Review sidecars and step
coverage, check that the declared outcome was observed and verify the CLI import.
If the run was interrupted, keep its private directory and retry only after
resolving server state, using a fresh directory.

**Legacy files only.** `journal.json` stores the numbered labels,
step start/end times and mark/assignment counts, not proof of business success.
`manifest.json` is published last: `recorded` means the callback completed and
all its marks resolved (background entries can remain unassigned);
`review_required` means at least one step or claim needs review; `failed` or a
missing manifest is not a successful capture. `steps.json` is absent when
there are no resolved claims. A partial map is not approval to proceed: keep
it and the raw untouched. If a human resolves an ambiguity, create a separately
named map pinned to the same raw bytes and record the changed indices/reasons.
Never "correct" the recorder manifest. Keep the route/observed business evidence
alongside these files. Verify both hashes when consuming a map.

The helper correlates context-wide request events with HAR entries by exact
method and URL. Singletons on both sides are distinguishable within those
observations; repeated requests require a unique matching start time and a
reconciled set. Neither rule reconstructs missing events or proves causality:
only mark requests justified by the UI action. Observe the file/row limits
(64 MiB final raw HAR, 65,536 request events/rows, 4,096 steps, 1 MiB map).
These are **post-capture checks**, not a disk quota. Use a private directory on
a filesystem supporting hard links; on Windows restrict its ACLs before capture.
