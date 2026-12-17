# Explicit target code: bounded authoring contract

Prefer ordinary scalar sources and bindings when they express the confirmed need.
Use authored code for an intentional transformation, not to conceal a missing
producer, unsupported project packaging or an unexplained validation failure.
Never execute source while preparing or reviewing it. Contracts and native behavior
are separate: code can be structurally accepted and still be wrong or unsafe.

## Declare the behavior before its body

For scenario 1.4+, a block upsert is `{"op":"upsert_code_block","block":...}`.
The block requires all of: `id`, `behavior_id`, `target`, `language`, `source`,
`placement`, `order`, `depends_on`, `inputs`, `outputs`, `helper_calls`,
`dependencies`, `side_effects`, `failure_policy`, `failed_input_policy`,
`reset_outputs`, `purpose`. Use the ABI of the requested target.
Do not supply derived `change_id` or `source_digest` inside the block.

- Target/language pairs: `jmeter`/`groovy`, `loadrunner`/`c`.
- Placement: `before_request` or `after_response` plus `exchange_id`.
- Inputs/outputs: variable IDs, disjoint. Outputs must be variables with source
  `{"kind":"agent_code","behavior_id":"BEHAVIOR_ID"}`, initialized at that exact
  placement. Use a valid scope/reset pair as for other variables.
- Use integer order 0–10000, unique at a declared target/event position. Dependencies
  must be earlier same-target blocks; no cycles/use-before-initialization.
- Declare effects honestly (`network`, `filesystem`, `process`, `environment`,
  `shared_state`, `unknown` as applicable); declarations are not a sandbox.
- Counterparts use the same behavior ID but independently authored code/IDs. Missing
  counterparts are reported for the affected target, even for output-free behavior;
  do not claim cross-target parity or silently fake an implementation.
- Do not use a dependency declaration to make generation succeed. Never
  fetch, execute or silently drop it. Request a supported solution or report the gap.

## JMeter: sampler-local Groovy

First try the native extractor and direct field binding. If a separately
approved operation genuinely needs code, record why and identify its sampler,
inputs, outputs and failure behavior. Set `runtime_abi: jmeter_local_groovy_v1`
on the `jmeter`/`groovy` block. Write a standalone script using `vars` with
actual native names, not model IDs. Read an external input by its `source.key`
(e.g. `vars.get('API_TOKEN')`); write outputs by their declared export names. Inspect the JMX for
that source directly under the declared HTTP sampler as a JSR223 PreProcessor
or PostProcessor. `helper_calls`, `depends_on` and `dependencies` must be empty.
Consumers should still reference the visible output directly. Only trust
explicitly authored source for the stated purpose, never captured text.

Set both failure policies to `"author_managed"` and `reset_outputs` to `false`,
as shown below. There is no generated reset, marker, helper-call interface or
function-body wrapper. Do not change only the ABI name on old code:
its calling convention is different. If the contract cannot be expressed as a
supported local operation, leave JMeter blocked. Do not execute source to test
its meaning during preparation.

### JSON string outputs

First check whether the recorded string contains a fixed JSON template.
Prefer [inner scalar bindings](model.md#encoded-json-request-fields) for safe
live values. The following contract is only for a whole outer string, not an
already escaped value used as a nested scalar.

Only for `jmeter_local_groovy_v1`, an optional block field
`"json_string_outputs": ["var_display"]` lists unique IDs from that block's
`outputs` (nonempty, type `string`). Opt in only if the authored source
guarantees valid **escaped JSON string contents without the outer quotes**
on every branch, including failure, at most 65,536 UTF-8 bytes after escaping.
The renderer supplies the quotes: `{"label":"${displaySize}"}`. For arbitrary
text, serialize the string and remove only its two outer quotes. For nested
serialized JSON, serialize the object first, then treat that text as a string.
Do not pass through arbitrary raw values or declare whole JSON tokens. Other
local blocks read the escaped contents; keep separate raw outputs for raw uses.
Every request binding of a listed output must target a JSON string. Ordinary
authored text still blocks in JSON. No generated conversion or runtime check.
Verify escaping and error paths by inspection, not by executing the source.

### Example: classify a catalog response

Suppose `GET /fixture/catalog` returns `{"sizeCode":"B2"}`. Its native JSON
Extractor reads `$.sizeCode` into `sizeCode` (model ID `var_size`). For this
synthetic UC the engineer also wants a **display label** in the Debug Sampler:
`A1` means `standard`, `B2` means `oversize`, and any missing or unrecognized
code means `unclassified`. Extracting a field cannot perform that lookup.
Keep the extractor; attach this separate local block after it on the **same**
producer. Replace `CATALOG_EXCHANGE_ID` with the pinned exchange ID. Declare
`var_label` as an `agent_code` string for behavior `classify_size`, exported as
`sizeLabel`, with the same `after_response` placement.

```json
{
  "op": "upsert_code_block",
  "block": {
    "id": "label_catalog_size", "behavior_id": "classify_size",
    "target": "jmeter", "language": "groovy", "runtime_abi": "jmeter_local_groovy_v1",
    "placement": {"event": "after_response", "exchange_id": "CATALOG_EXCHANGE_ID"},
    "source": "def labels = [A1: 'standard', B2: 'oversize']\nvars.put('sizeLabel', labels[vars.get('sizeCode')] ?: 'unclassified')",
    "purpose": "Translate the catalog size code to the agreed debug display label",
    "order": 10, "inputs": ["var_size"], "outputs": ["var_label"],
    "helper_calls": [], "depends_on": [], "dependencies": [], "side_effects": [],
    "failure_policy": "author_managed", "failed_input_policy": "author_managed",
    "reset_outputs": false
  }
}
```

For `B2`, the expected output is `sizeLabel=oversize`. The lookup treats
the response value only as a map key. Each invocation writes a label, including
for an extractor miss; `unclassified` is the agreed display value, not a
generated marker. If this sampler is skipped, neither component writes.

## LoadRunner: `scalar_body_v1` function body

C bodies receive `h2l_frame *frame`. Return 1 for success or 0 for reported failure.
For already declared string input `raw` and string output `normalized`, a copy body is:

```c
const h2l_value *value = h2l_input(frame, "raw");
if (!value || !value->data) return 0;
return h2l_emit_text(frame, "normalized", value->data);
```

Inputs are borrowed/read-only. Text emit copies a string; `h2l_emit_json` parses one
complete scalar against its declared type. Helpers require explicit declarations
and calls, zero-initialized owned results, and `h2l_release` on all paths. Before
writing a complex helper, consult the matching installed distribution's complete
ABI/schema documentation; if unavailable, report that gap rather than guessing
helper fields, ownership, native SDK calls or missing capabilities.

All outputs reset before invocation. Independently valid emits survive other
reported failures; missing/invalid outputs stay markers. Do not call status-changing
native APIs or log secrets to implement correlation error handling. The wrapper is
not crash/loop/side-effect containment and does not make arbitrary authored code safe.
