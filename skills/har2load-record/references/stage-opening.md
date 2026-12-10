# Opening block for the next chat

Put this block **first in the generated prompt**, in the engineer's language.
Fill every applicable bracket; do not make the reader infer paths from chat
history. Project paths are relative to the prompt, reference paths to the
named installed skill. Give the engineer the actual prompt path.

> Before the first action and after every compact, load `[stage skill]` and
> read `[reference paths and exact section headings for this stage]`,
> `[scenario path]`, and `[latest note/checkpoint path]`. Verify
> `[required input path + SHA-256 and/or workspace path + pinned revision]`.
> If a required path is unavailable or a pin differs, stop and ask the engineer.
> This chat performs only `[stage]`. Deliver `[artifact, destination, acceptance
> criterion]`; stop at `[boundary]`. Required independent review before
> `[decision/action]`: `[scope and status, or none]`.

Use the brief as the first input if there is no prior stage. Do not invent a
checkpoint or workspace. In no-write mode embed the note and prompt inline,
state their origin and verify the actual input pins; do not cite fictitious files.
