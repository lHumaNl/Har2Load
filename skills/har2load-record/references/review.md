# Annotate, review, hand off

1. **Identify the run.** Keep the unaltered full `raw.har`, route ledger, step
   mapping, tool version, completion evidence and hashes inside the approved
   project storage. Restrict access when the traffic is sensitive. Preserve distinct attempts. Do not include account values,
   bodies or session-bearing URLs in filenames, comments or status messages.
2. **Read the display map from the finish manifest.** `har2load-record finish
   --id "$REC"` identifies the raw, map and annotated paths. A `steps.json`
   assignment uses the zero-based index in the original `log.entries`, not
   the number in an MCP network list. Examine **every** eligible row: its
   `startedDateTime` must fall **strictly after** one step marker and **strictly
   before** the next (or the stop boundary for the last step). Check the
   manifest's `clock_policy`. In `mcp_start_stop_cli_steps_v1`, the owning
   MCP timestamps start and stop (before the flush); the local CLI timestamps
   subsequent steps on the shared machine clock. `mcp_observed_boundaries_v1`
   denotes legacy MCP timestamps for every marker. Acknowledgement time
   never sets a boundary. A request that
   finishes after the next click keeps its earlier label. Assets, redirects
   and heartbeats use the same rule as business requests. The raw HAR stays
   unchanged; the annotated HAR retains all entries in source order. Starts
   on a boundary, unknown or out-of-window starts,
   conflicting comments and clock conflicts need review, not guessed labels.
   This is an **interval mark**, not a causal mark. In `capture-notes.md`, cite
   the trigger and matching request/response field or downstream use for a
   **causal link**. Keep the display label on in-window background traffic
   without attributing it to the click. Never edit the step log or overwrite old files.
3. **Verify publication before handoff.** Verify the [finish
   gate](capture.md#finish-gate-observe--drain--close--verify), raw SHA-256,
   body audit and UC coverage. An absent expected transaction cannot be
   detected by a body-only audit. Repeat `finish` with the same ID to
   verify the published files against the pinned bytes. The CLI pins the byte
   length and SHA-256 of `raw.har` when it acknowledges the stop receipt after
   the native flush. This identifies the file; it does not prove body completeness. A
   `review_required` result with no assignments has neither `steps.json` nor
   `annotated.har`. A tagged recording still publishes `tf-map.json` and
   `tf_map_sha256`; verify and retain them. Empty entry lists are not exchange
   assignments. Leave attribution open. Check status and
   counts; `review_required` needs reconciliation and `recorded` is not business
   acceptance. Abort, missing manifest, or partial files: preserve the attempt
   as incomplete. Do not overwrite or finish it manually as if the recorder succeeded.

   The display map binds to the SHA-256 of the exact raw HAR bytes.
   Version `1.0` has `capture_sha256` and `steps` (each with one
   `label` and `entries`). Use the same label on all assigned records of one step;
   do not append confidence, colour or resource type to `entry.comment`. `annotate`
   in Har2Load 0.15+ preserves all entries, refuses stale pins/conflicting comments
   and does not filter. The recorder implements the same byte-preserving
   annotation locally; it does not call the Python command.

   For an optional independent check when Python Har2Load is installed, use
   `har2load annotate raw.har --steps steps.json --check` with the paths from the
   finish manifest to compare the preview digest with the **existing** `annotated.har`.
   Do not require this Python check for a normal recorder handoff.
   For **custom offline annotation** of an existing raw HAR, you may hand-author
   `display-steps.json` using the schema above and explicit assignments. Use a
   new output path (never replace the recorder's copy). For example:

   ```sh
   har2load annotate raw.har --steps display-steps.json --check
   har2load annotate raw.har --steps display-steps.json --output annotated.har
   har2load import annotated.har --workspace NEW_PRIVATE_WORKSPACE
   ```

   Verify published bytes against the returned output digest. Import is a separate
   check with its own limits, including a 64 MiB HAR ceiling; do not truncate large
   images or remove entries to force a pass. Import groups adjacent equal comments
   in scenario order; overlapping steps may yield multiple groups.
4. **Suggest exclusions by category, not by extension alone.** Count browser UI
   fetches of icons, images/SVG, JavaScript, CSS and fonts as ordinary static
   candidates for a load scenario. Do not require proof of nginx caching. Show
   Yandex/Google analytics or similar telemetry separately. **User uploads and
   business submissions are not static:** a photo sent to create/update an object
   stays, and an important download may also stay. A different host or a POST does
   not alone establish telemetry. List **idle heartbeat/keepalive** as a separate
   candidate category: look for the same calls recurring while idle, independently
   of the action, not just a path like `/ping`. Label the heartbeat for display,
   not as caused by the click. Keep business polling (e.g. upload status
   until `ready`) with its operation. If a keepalive might maintain the required
   session, flag the dependency before proposing removal.

   Report **background notification refreshes** (e.g. polling an inbox or an
   unread-count badge) as their own exclusion candidate, even on a first-party API.
   Check whether they recur across unrelated steps and whether the UC or any later
   request uses the result. A path containing `notification` is not enough. Keep
   calls that fetch a notification the user must open, supply a downstream ID,
   or confirm the operation finished. For example, ask: “The unread badge refreshed
   N times without affecting this UC. Exclude those requests from the load copy?”
   Keep their interval labels and colours in the full review capture.

   Check dependencies, show counts/reasons,
   exceptions and uncertain cases; ask which groups to exclude. No approval:
   retain everything. No built-in filtering CLI is assumed. If the engineer makes
   a derived `capture.load.har`, keep both full files, document the exact original
   indices/rules and digests, and verify the approved diff before downstream use.
5. **Independent critic:** Give them the actual brief, HAR and `capture-notes.md`.
   Check its SHA-256 pin against the HAR bytes before using indices. For disputed
   mappings, trace the cited response field to its request consumer and compare
   with the UI account. Mark unsupported claims as open; do not promote a suggested
   selection rule to an engineer decision. Verify order/meaning of steps, login/SSO coverage where
   relevant, required bodies, start times and usable timing intervals for critical
   requests (name missing/invalid timings and their impact; import alone is not
   timing validation). Retain recorded timings as evidence, not recorder think-time
   to copy into a load scenario. Check upload → consumer dependencies, terminal business
   evidence vs merely successful HTTP, importability, exclusions and ambiguity.
   For a field-setting UC, compare the selected input with the field in the
   final write and the same object's final field in a response/readback or UI.
   Cite the exact HAR digest, entry index and field path, or identify the UI
   observation separately. A queued job, successful save status or success
   banner alone does not prove that field persisted. If only submission was
   observed, hand off “sent; final field not confirmed”, not a passing field check.
   If authorized to visit the stand, use a separate new session; check the
   observed UI/result, don't repeat a mutation or cleanup on the strength of
   inspection permission. Return `ready for handoff`, `incomplete capture`, or
   `owner decision needed`, with the specific step and gap. This is capture
   acceptance, not proof of JMX/VuGen correctness or permission to run load.
6. **Optional additional full-capture preview:** Only when requested and
   compatible with the exporter, export the full annotated copy offline:

   ```sh
   har2load export saz annotated.har --check
   har2load export saz annotated.har --output review.saz
   ```

   Use `har2load` 0.16+; never overwrite. Compare the output SHA-256 with `--check`.
   Check body warnings and `har2load-review.json` before handing off; report the
   exact source indices of any missing business evidence. Open `review.saz`
   directly. For explicitly approved params-only URL-encoded POST reconstruction,
   add `--reconstruct-forms` to both invocations when supported; identify the
   affected sessions by Custom and the archive report, not by changing step labels.
   For an incomplete HTTP/1.x browser capture, if a qualified viewing copy is
   wanted and the CLI offers `--capture-review`, use it on both invocations.
   Preserve the HAR; do not strip cookies, rewrite sizes, or drop large sessions.
   Report missing responses separately from missing bodies and check the indexed
   qualifications in `har2load-review.json` before handoff.
   If only an older CLI is available, offer manual local HAR import.
   For a commented archive compare **every** final HAR `log.entries[i].comment`
   to `ui-comments` in `raw/<padded i+1>_m.xml` (check `Session` SID too).
   Require one nonblank, exactly equal label for each retained session; missing
   labels on both sides are not a match. Verify archive/source hashes, row count,
   session order, retained uploads and background traffic. If available, use
   `verify_saz_comments.py` from the installed `har2load` authoring skill for
   this offline gate. If any row differs or the check was not done, report
   incomplete, not ready. When passing a subset downstream, start selection
   from the verified annotated HAR with the approved language, not `raw.har`;
   preserve standard comments through any HTTP/1 conversion.
   For the coloured review use the six Classic colour marks in order:
   Red, Blue, Gold, Green, Orange, Purple, then Red again. Skip the separate
   strikeout mark; do not infer colour from the menu item's position or shortcut.
   The native marks use text colour (`ui-color`) and `ui-bold=user-marked`, not
   a background fill. Assign colours by business-step
   order, **not per request**: all requests of step 1 use the first colour, all
   of step 2 the second, and after the last palette colour start again at the
   first. In-window background traffic gets the same comment and colour as the
   rest of that interval, without advancing the cycle. Check the SAZ directly
   and confirm that consecutive steps differ, including at wraparound,
   and that comments remain readable. Classic documents `ui-comments`, `ui-backcolor` and
   `ui-color`; do not promise colours automatically survive HAR import. Textual
   step labels remain authoritative. No online converter, implicit cloud sharing,
   SAZ capture requirement or `har2saz` tool is needed.

   If a decoded SAZ is requested, keep the exact `raw.har` and produce a
   **separate viewing copy**. HTTPS capture by the browser does not guarantee
   that every body is present. Distinguish TLS, HTTP content/transfer coding and
   HAR's `content.encoding: base64`. Do not inflate already decoded text twice;
   restore binary bytes from base64. In the copy, match response headers and
   byte lengths to the actual emitted body. Missing or ambiguous required
   content is a gap, not a zero-length success. Where original fixture bytes are
   known, compare their SHA-256 with the HAR and SAZ bodies. Archive checks do
   not replace a Windows JSON/ImageView check without “Decode Selected Sessions”.

Handoff: identify which HAR to import (raw / complete annotated / separately
approved load subset), its SHA-256 and matching sidecars, counts of assigned and
unassigned records, any missing evidence, critique and next decision. Do not
silently proceed on a blocked or ambiguous business outcome.
