# Optional browser recorder smoke

`cli_contexts_pilot.mjs` exercises the **current** recorder CLI. Two overlapping
stock Playwright MCP connections use the same local registry and different
isolated `BrowserContext`s. The pilot obtains each `ctx_…` from its own blank
snapshot; it checks claims, interleaved steps, list recovery, close/finish,
and response bodies/labels from two distinct local fixtures. It does not
configure the user's MCP. For an explicitly authorized local macOS run:

```sh
HAR2LOAD_CLI_CONTEXTS_PILOT=1 node validation/record_browser/cli_contexts_pilot.mjs \
  /absolute/path/to/@playwright/mcp/cli.js /absolute/path/to/@modelcontextprotocol/sdk /absolute/path/to/chromium
```

Requires the installed browser, MCP and test SDK. The recorder is run with a
Node-only PATH. The pilot also checks `contexts` before and after the claims.
Chromium's
native sandbox stays on; the fixture's allowed origins are not an OS egress
sandbox. `legacy_adapter/` is historical validation material: it is **not**
shipped or required as a second recorder MCP. Its `record.mjs` and `session.mjs`
preserve the callback and session interfaces for the historical tests and pilots only.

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

`plain_har_probe.mjs` tests the ordinary Playwright MCP **without the recorder
adapter**. It starts a single-use loopback page, navigates to it over stdio,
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
is not a pass. It never changes the active OpenCode configuration.

`interactive_pilot.mjs` exercises the optional recorder MCP through its real
stdio protocol. It generates a loopback-only canvas target, finds the target
in a screenshot, uses a coordinate click and holds the response across a step
transition. Set `HAR2LOAD_INTERACTIVE_PILOT=1` and the four local paths
`HAR2LOAD_SDK_ROOT`, `HAR2LOAD_MCP_MODULE`, `HAR2LOAD_CLI`, `HAR2LOAD_CHROMIUM`.
Run `node validation/record_browser/interactive_pilot.mjs` on macOS with a
compatible Chromium and an environment that permits its native sandbox inside
the harness's outer sandbox. Do not disable browser or network confinement to
make the test pass. It creates a new ignored private attempt and writes
`proof.json` **only** on success; a failure log is not native capture evidence.

`interactive_contract.mjs` is a separate **browserless** MCP integration check.
It uses the actual SDK stdio transport, recorder lifecycle and installed
`har2load annotate` but injects a synthetic browser context/UI backend. Its
passing proof tests attribution and publication, not screenshot pixels,
native clicks or the ability of a model to navigate an unfamiliar page.

The older callback-based test below exercises a different interface.

`pilot.mjs` serves a **synthetic loopback-only** site. It tests a real Chromium
UI login, item selection, submission with a body, a pending poll, and terminal
UI confirmation. It leaves a full raw HAR, step map, credential-free route
ledger, annotated HAR and imported workspace in a new private directory. It is
not a load test and does not accept a stand URL or real credentials.

Prerequisites: local Node, an approved local Playwright ESM entry point and
compatible Chromium binary, a local `har2load` executable with `annotate`,
and an environment restricted to loopback. Nothing is installed by the pilot.
From the repository root, for example on macOS:

```sh
umask 077
parent=$(mktemp -d)
HAR2LOAD_BROWSER_PILOT=1 \
  sandbox-exec -p '(version 1) (allow default) (deny network*) (allow network* (local ip "localhost:*")) (allow network* (remote ip "localhost:*")) (allow network* (local unix-socket) (remote unix-socket))' \
  node validation/record_browser/pilot.mjs \
    /absolute/path/to/playwright/index.mjs "$PWD/.venv/bin/har2load" "$parent/run"
```

If the approved local Chromium is not Playwright's default binary, set
`HAR2LOAD_PILOT_CHROMIUM` to its absolute path. Never point the script at a
real environment. A fresh output directory is required even after a failed run.
The JSON printed on success contains the raw/annotated digests and assignment
counts. Compare with `manifest.json`, and review `route.txt` against the HAR;
the browser result does not verify Fiddler or the behavior of a general agent
on an unseen scenario. Mock-only tests: `node --test tests/record_helper.test.mjs`.
