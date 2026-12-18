# Optional browser recorder smoke

`step_pages/` is a synthetic two-page loopback fixture for checking **all**
request comments, including a catalog request that completes after the details
step begins. Start `node validation/record_browser/step_pages/server.mjs NEW_URL_FILE`
in an approved local run directory (use an absolute script path if needed).
Start a full embedded HAR on a fresh isolated blank context, mark **Open catalog**
before navigating to the URL in that file. Wait for “Catalog ready; availability
pending”, mark **Open details**, then click the button. Once “Selection ready”
appears, check the selection, price and late availability bodies **before**
following “Continue to details” in the same step. Wait for “Item 1 ready /
Can view” and check the network inventory before stopping/flushing the HAR.
For a recorder run, follow the [capture recipe](../../skills/har2load-record/references/capture.md):
use the installed bootstrap by filename, `start --output-dir` with a **new**
recording folder, and the CLI's exact `mcp_action.code` for start and stop.
Require `recording` and `local_receipt: true` in the matching MCP start result,
navigate directly, and use `finish` after the stop result.
If `RECEIPT_REQUIRED`, preserve the result and retry with `--receipt RECEIPT`
separately; this verifies fallback, not automatic transfer.
Between them, run `step "Open details"` once and check the new label before clicking.
Use `--id` if there is another unfinished recording in the project.
After `finish`, verify all eight rows (three catalog, five details), their
comments and their embedded bodies without writing anything:

```sh
node validation/record_browser/step_pages/verify.mjs --published RECORDING_DIR URL_FILE
```

For a standalone fixture HAR with no recorder journal, keep `raw.har` and
`url.txt` together. Pass their directory and the observed first-step, second-step
and stop epoch milliseconds, in order, to `node validation/record_browser/step_pages/verify.mjs`.
This verifies the same intervals and writes new fixture outputs, not a recorder publication.

To check the **same CLI** without a browser, run the following from the
repository root on Windows, macOS or Linux:

```sh
node --test tests/record_mcp_cli.test.mjs tests/record_mcp_roundtrip.test.mjs tests/record_finish_cli.test.mjs tests/record_mcp_store.test.mjs tests/record_windows_project.test.mjs tests/record_fragments.test.mjs
```

The round-trip test uses two mocked contexts, separate output folders and a
new CLI process for each command. It checks matching receipts, the late body's
step label, repeat `finish` and rejection of a swapped HAR. It never uses live
MCP. On Node versions with `--permission`, the CLI test also forbids child
processes and exercises `step` with automatic, short and full IDs. The full
suite creates hard links to simulate tampering and interrupted older commits.
They are not needed for recording. To test publication with link creation
disabled, run `node --test --test-name-pattern "without hard links" tests/record_finish_cli.test.mjs tests/record_annotation.test.mjs`.
Passing on one OS does not attest to the others.

When distributing the skill in an archive rather than from Git, retain the
adjacent `scripts/` (including `windows-path.mjs`) and store
`bin/har2load-record` with Unix mode `0755` and LF bytes. A ZIP created by a
generic Windows archiver may lose the executable bit. On a POSIX release
runner, unpack it and invoke `bin/har2load-record bootstrap-path` **directly**,
not through `node`, to verify the launcher.

`cli_contexts_pilot.mjs` is the opt-in macOS check for two overlapping recordings.
Each connection needs its own isolated blank context, ID from the installed
bootstrap, and fresh project output folder. Verify interleaved steps and
receipts, terminal response bodies, stop receipt pins, and the two independent
publications. For an explicitly authorized local macOS run:

```sh
HAR2LOAD_CLI_CONTEXTS_PILOT=1 node validation/record_browser/cli_contexts_pilot.mjs \
  /absolute/path/to/@playwright/mcp/cli.js /absolute/path/to/@modelcontextprotocol/sdk /absolute/path/to/chromium
```

Requires the installed browser, MCP and test SDK. Keep Chromium's native
sandbox on; the fixture's allowed origins are not an OS egress sandbox.

`plain_finish_probe.mjs` exercises the **last response**, not just the first
navigation. With the synthetic UI already reporting success, the local HTTP
server exposes a second `/poll` as HTTP 200 but deliberately withholds the
last bytes. The client inventories all rows, reads the exact second response
through stock MCP, checks the inventory again, then closes and verifies all
four saved response bodies byte-for-byte. The timer belongs to the test
server; waiting a fixed time is not the recorder's finish condition.

On an authorized local macOS setup, set `HAR2LOAD_FINISH_PROBE=1` and run
`node validation/record_browser/plain_finish_probe.mjs` with the same three
absolute paths shown below. This pilot uses installed dependencies, the repo
`.venv/bin/har2load`, a loopback fixture, a fresh context and Chromium's native
sandbox; unlike `plain_har_probe`, **it does not impose an outer OS egress
sandbox**. It does not configure OpenCode or contact a user-supplied target.

`plain_har_probe.mjs` tests ordinary Playwright MCP **without the recorder CLI**.
It starts a single-use loopback page, navigates to it over stdio,
closes the browser, then verifies that its HTTP 200 response in `raw.har`
contains exactly the bytes served, including a fresh random marker. Supply
trusted local installations; no dependency is downloaded:

```sh
HAR2LOAD_PLAIN_PROBE=1 node validation/record_browser/plain_har_probe.mjs \
  /absolute/path/to/@playwright/mcp/cli.js /absolute/path/to/@modelcontextprotocol/sdk /absolute/path/to/chromium
```

The probe uses a process sandbox on macOS, or requires an already isolated
Linux environment with loopback as its only network interface. `proof.json`
attests to the fixture body, not the completeness of an arbitrary recording.
A crashed renderer, an empty HAR, or a request observed by the fixture alone
is not a pass. It never changes the active OpenCode configuration. Neither
plain probe validates recorder action receipts or `finish` publication.
