# Discovery notes — [UC / attempt]

Write `recon-notes.md` in the approved private discovery directory, **not** in
the clean recorder's new output directory. Replace brackets with actual evidence.
These notes help the next operator find a control; they do not prove a clean-run
observation, transfer a login or authorize an action.

- **Inputs:** [scenario path and SHA-256; linked evidence paths and pins, or
  unavailable and why; resolve relative paths from this note].
- **Scope and decisions:** [role, allowed discovery actions, mutation boundary;
  for each choice: owner, confirmed/rejected/pending, source and reason].
- **Checkpoint:** [last action actually taken → observed result; hypothesis
  separately; outstanding question or missing evidence; next safe action].

## Locator card — [action in scenario]

Make a card for each hard-to-find control. Another operator should be able to
recognize it in a fresh snapshot without repeating exploratory clicks.

| What to record | Evidence from this visit |
|---|---|
| Starting state | Page, UI mode/viewport, role and eligible object state; safe identifying text or labels. |
| Scope | From the page through named frame, dialog/panel and meaningful ancestors to the target. Note which frame, tab or row distinguishes it from similar controls. |
| Reveal and wait | What opens or expands it? What observable state must hold before it can be used (not a fixed sleep)? |
| Target | Stable role and accessible name. If absent or ambiguous, give an observed stable DOM attribute selector **within that scope**, not a page-wide guess. |
| Fresh match | Which visible, enabled match is intended and why? Record count in scope and a distinguishing property; never pick the first match. |
| Result and safety | Expected effect vs what was observed, including “not clicked”; prerequisite approval or stop before mutation. |

**Synthetic worked card.** Catalog, desktop **List** mode, editor role. Open the
“Edit item” dialog for the approved draft; inside the “Details” tab expand
“Publishing”. Wait until the “Publishing” region is visible and the draft
status reads “Ready”. Two buttons on the page say “Publish”; only one is
inside that dialog → tab → region. Primary target: button “Publish”; the
observed fallback inside that region is `[data-action="publish-draft"]`.
Fresh snapshot after reopening the panel: one visible enabled match in scope,
the other belongs to the page toolbar. Expected: publish this draft. Discovery
owner approved inspection only; **not clicked**, result unverified. Next safe
action: ask the engineer whether publication in the clean run is permitted.

At use time, verify the starting state, reveal only as permitted, then take a
fresh snapshot and recheck scope, count and eligibility **before acting**.
If the role/name is unavailable, confirm the scoped fallback against current DOM
and visible state. If zero or ambiguous matches remain, or the effect or approval
differs, stop and ask. Do not copy volatile snapshot refs, XPath, coordinates,
live IDs, absolute replay scripts, secrets or full DOM into the card.
