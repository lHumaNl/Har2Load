# Optional browser recorder smoke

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
