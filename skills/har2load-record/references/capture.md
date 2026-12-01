# Real browser capture recipe

**Preflight.** Use already approved local browser tooling and output storage.
A Playwright MCP session is useful for UI discovery. `browser_network_requests`,
screenshots and traces are not finalized HARs. Do not claim that MCP exposes a
HAR-export command. If it can be configured with an isolated context and native
HAR recording, verify the actual file and its contents; otherwise use the bundled
`scripts/record.mjs` helper from a trusted local Node/Playwright route. It needs a
Playwright `Browser` created by the caller; it neither installs nor launches one.
If no supported recorder/context exists, ask for one instead of fabricating traffic.

Keep credentials inside the approved environment. Use the test credentials or
manual login agreed with the user. The private raw HAR is intentionally **not
redacted**: keep actual transmitted authentication data available to the browser
recorder. Never inject missing passwords, cookies or tokens into a HAR; MFA,
browser limitations, cache or omitted bodies can make data unavailable. Do not
promise a packet capture, non-browser traffic or WebSocket frame history.

**Local route pattern** (JavaScript; illustrative selectors/paths, not a universal
scenario). Import `recordUC` from the installed skill's `scripts/record.mjs` in
your trusted route module. Use an approved local Playwright installation, an unused
child of a private directory, and a test environment with the agreed egress scope.
The caller owns the browser. For a visible run, launch `chromium.launch({ headless:
false })` locally, then use `try { /* await the route below */ } finally { await
browser.close(); }`. Do not assume you can attach the helper to an MCP-controlled
page or prompt a person to act in a headless browser.

```js
await recordUC({ browser, directory: newPrivateDirectory, run: async ({ page, step }) => {
  await step('01 · Open catalog', async mark => {
    const response = await page.goto(approvedCatalogPage);
    if (!response || !response.ok()) throw new Error('Catalog navigation failed');
    mark(response.request());
    await page.getByRole('heading', { name: 'Catalog' }).waitFor();
  });
  await step('02 · View availability', async mark => {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === approvedAvailabilityURL &&
                                r.request().method() === 'GET'),
      page.getByRole('button', { name: 'Show availability' }).click(),
    ]);
    if (!response.ok()) throw new Error('Availability request failed');
    mark(response.request());
    await page.getByText('Availability loaded', { exact: true }).waitFor();
  });
}});
```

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

**Interpret the helper's files.** `journal.json` stores the numbered labels,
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
