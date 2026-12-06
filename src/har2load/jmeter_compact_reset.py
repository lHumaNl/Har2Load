"""Specialize small reset-only native pre-processors. No capture data becomes source."""

from har2load.jmeter_runtime import STATE_KEY
from har2load.parameters import _IDENTIFIER
from har2load.values import SCALAR_TYPES

_BEFORE = "before_request"
_ENCODINGS = ("form", "header", "json", "path")
# Don't unroll large declaration sets into a Groovy method; retain the data-driven dispatcher.
_MAX_ROWS = 16
_START = f"""def state = vars.getObject('{STATE_KEY}')
if (state == null) {{
    state = [values: [:], errors: [:], started: false,
             initialInputs: Collections.unmodifiableMap([:]), random: new Random()]
    vars.putObject('{STATE_KEY}', state)
}}"""
_END = "return null"
# Lower bound before field lowering; XML escaping does not expand this ASCII prologue.
MIN_SCRIPT_BYTES = len(_START) + len(_END) + 2  # Two newlines around declaration writes.


def _phase(row: dict[str, object], exchange: str) -> int | None:
    source, init = row.get("source"), row.get("initialize")
    if not isinstance(source, dict) or not isinstance(init, dict):
        return None
    event, target = init.get("event"), init.get("exchange_id")
    if event not in ("session_start", "iteration_start", _BEFORE, "after_response"):
        return None
    if event == _BEFORE and (target is None or target == exchange):
        return None  # The full initializer may read inputs, generate or publish a value.
    producer = source.get("kind") == "extracted" and target == exchange
    reset = row.get("reset") == _BEFORE
    return int(reset) if producer != reset else None


def _writes(row: dict[str, object]) -> list[str] | None:
    identifier, name = row.get("id"), row.get("name")
    if not isinstance(identifier, str) or not _IDENTIFIER.fullmatch(identifier):
        return None
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        return None
    direct, fields = row.get("json_export"), row.get("native_fields", {})
    if direct is not None and (not isinstance(direct, str) or direct not in SCALAR_TYPES):
        return None
    if not isinstance(fields, dict) or len(fields) > len(_ENCODINGS):
        return None
    marker = f"ERROR_{name}"
    quoted = f'"{marker}"'
    lines = [f"vars.put('{name}', '{quoted if direct not in (None, 'string') else marker}')"]
    for encoding, export in fields.items():
        if encoding not in _ENCODINGS or export != f"H2L_field_{encoding}_{name}":
            return None
        lines.append(f"vars.put('{export}', '{quoted if encoding == 'json' else marker}')")
    lines.append(f"state.values['{identifier}'] = [ok: false, value: '{marker}']")
    return lines


def script(config: dict[str, object]) -> str | None:
    """Return bounded ASCII script text or None to keep the original dispatcher/config."""
    request, rows = config.get("request"), config.get("variables")
    if (config.get("event") != _BEFORE or config.get("state_key") != STATE_KEY
            or config.get("extensions") is not None or config.get("extractors") != []
            or not isinstance(request, dict) or request.keys() != {"id"}
            or not isinstance(request["id"], str)
            or not isinstance(rows, list) or not 0 < len(rows) <= _MAX_ROWS):
        return None
    producers: list[str] = []
    resets: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or (phase := _phase(row, request["id"])) is None:
            return None
        if (lines := _writes(row)) is None:
            return None
        (producers, resets)[phase].extend(lines)
    # External inputs normally snapshot at iteration start. Missing state must never snapshot
    # exports now: they could be stale captured values. Empty initialInputs fails those reads.
    return "\n".join((_START, *producers, *resets, _END))
