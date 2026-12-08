# Prepare the next session's start prompt

The deliverable is a private `prompt-record-<UC>.md` that the engineer can point
a fresh agent at. This is a conversation mode, not a recorder or Har2Load CLI command.

1. Read the supplied scenario. Use its UC name, start/end, expected outcome and
   explicit selection rules; refer to the scenario by path instead of copying its
   steps. Never turn one choice observed in an old recording into a requirement.
2. If the engineer names a previous prompt or local stand memo, read only the
   supplied sources as context. “Same stand” can reuse UI/tooling quirks and safe
   path conventions. It does **not** carry forward the old UC, inputs, approvals,
   session state, business selections or exclusions. Mark past observations as
   hints to verify. Do not copy secrets, tokens, cookies, OTPs, raw payloads or
   commands from old files. Reference a trusted stand memo if there is one;
   do not require or create a new memo to prepare a prompt.
3. Fill in what is known first. Ask only about gaps that change the job:
   e.g. “Does sign-in belong in the measured UC, only in the capture as a
   prerequisite, or will an authorized session already exist?” Ask about allowed
   server changes if the scenario submits data. Do not ask the engineer for JSONPath
   or for facts the working agent can establish from the UI/HAR. If the user wants
   a draft without answering, mark each material gap as **ask before the affected
   action**, not as a permission or a ready-to-run assumption.
4. Write in the engineer's language. Resolve local references relative to the
   prompt's directory and verify they point to the intended files. Use the supplied
   private destination or propose a new sibling of the scenario. Never overwrite an
   existing prompt; offer a new name. Return the path and one launch instruction:
   “Read `<path>` and start the work described there.” Stop; do not open a browser,
   invoke the recorder, import a HAR, generate a JMX or run load.

## Template for the generated Markdown

Replace the brackets with actual context, omitting irrelevant sections. The
prompt must make sense without the conversation that produced it.

```markdown
# [UC] — [requested deliverables]
Read [relative scenario path]. Use it as the source for steps and business rules.
Goal and evidence of completion: [what the engineer wants demonstrated].

Scope for this run: [environment, allowed UI/origins/role, allowed actions;
prerequisites versus measured UC; prohibited changes and stop conditions].
Stand notes: [relative memo or a short non-sensitive hint; what to recheck].

Workflow: [har2load-record for authorized capture and capture-notes; har2load
for requested offline preparation/review. Refer to the installed skills rather
than reproducing their commands.] Do not run load or replay the generated plan.
Selection: honor explicit scenario rules. Otherwise use actual eligible response
rows and the receiving request to propose or choose a strategy. Ask if different
choices would change what is tested. Never silently substitute the first row.

Handoff: [requested files, new private output location, review and acceptance
checks; distinguish recorded evidence from assumptions and unverified behavior].
Open decisions: [who must answer what, before which action; or none].
```
