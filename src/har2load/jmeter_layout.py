"""Strict, offline validation of a single authored UC; never infer or reorder steps."""

import re
from collections.abc import Sequence
from typing import cast

from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue

LAYOUT_SCHEMA = "1.6"
SET_LAYOUT = "set_jmeter_layout"
MAX_NODES = 1024  # Steps and substeps combined, including empty UI actions.
MAX_EXCHANGES = 10_000
MAX_FRAGMENTS = 64
_FRAGMENT_NAME = re.compile(r"TF_[A-Za-z][A-Za-z0-9_.-]{0,59}")
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_UC_ID = re.compile(r"UC[0-9]+(?:\.[0-9]+)*")
_MAX_UC_ID = 32
_MAX_EXCHANGE_ID = 128
_LAYOUT_KEYS = {"uc_id", "name", "prerequisites", "steps"}
_SUBSTEP_KEYS = {"id", "name", "exchange_ids"}
_STEP_KEYS = _SUBSTEP_KEYS | {"controller", "substeps"}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise Har2LoadError("JMETER_LAYOUT_INVALID", message, 3)


def _record(value: JSONValue, keys: set[str]) -> dict[str, JSONValue]:
    _require(isinstance(value, dict) and value.keys() == keys,
             "Unexpected or missing UC layout fields.")
    return cast(dict[str, JSONValue], value)


def _array(value: JSONValue, remaining: int) -> list[JSONValue]:
    _require(isinstance(value, list) and len(value) <= remaining,
             "Expected a bounded UC layout array.")
    return cast(list[JSONValue], value)


def _identifier(value: JSONValue) -> str:
    _require(isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None,
             "Expected a bounded ASCII identifier for the layout ID or name.")
    return cast(str, value)


def _references(value: JSONValue, remaining: int) -> list[str]:
    items = _array(value, remaining)
    _require(all(isinstance(item, str) and 0 < len(item) <= _MAX_EXCHANGE_ID for item in items),
             "Expected bounded exchange IDs.")
    return cast(list[str], items)


def _node(value: JSONValue, fields: set[str], seen: set[str]) -> dict[str, JSONValue]:
    record = _record(value, fields)
    identifier = _identifier(record["id"])
    _require(identifier not in seen and len(seen) < MAX_NODES,
             "Layout node IDs must be unique and within the node limit.")
    seen.add(identifier)
    _identifier(record["name"])
    return record


def _children(value: JSONValue, ids: list[str], seen: set[str], *, optional: bool = False) -> None:
    """An explicit subdivision covers its parent, including any UI-only actions."""
    children = _array(value, MAX_NODES - len(seen))
    if optional and not children:
        return
    offset = 0
    for substep in children:
        child = _node(substep, _SUBSTEP_KEYS, seen)
        child_ids = _references(child["exchange_ids"], len(ids) - offset)
        _require(ids[offset:offset + len(child_ids)] == child_ids,
                 "Child steps must partition the parent exchanges in order.")
        offset += len(child_ids)
    _require(offset == len(ids), "Child steps must cover the entire parent.")


def _step(value: JSONValue, seen: set[str], remaining: int) -> list[str]:
    step = _node(value, _STEP_KEYS, seen)
    _require(step["controller"] in ("TC", "SC"), "Unsupported step controller.")
    ids = _references(step["exchange_ids"], remaining)
    _children(step["substeps"], ids, seen, optional=True)
    return ids


def _fragment(value: JSONValue, names: set[str]) -> dict[str, JSONValue]:
    keys = {"name", "steps"}
    if isinstance(value, dict) and "prerequisites" in value:
        keys = {"name", "prerequisites"}
        if "prerequisite_steps" in value:
            keys.add("prerequisite_steps")
    record = _record(value, keys)
    name = record["name"]
    _require(valid_fragment_name(name), "Expected a bounded TF_ fragment name.")
    key = cast(str, name).casefold()
    _require(key not in names, "Fragment names must be distinct ignoring case.")
    names.add(key)
    return record


def valid_fragment_name(name: JSONValue) -> bool:
    return isinstance(name, str) and _FRAGMENT_NAME.fullmatch(name) is not None


def _consume(value: JSONValue, expected: list[str], start: int) -> int:
    members = _references(value, len(expected) - start)
    end = start + len(members)
    _require(bool(members) and members == expected[start:end],
             "Fragments must partition the declared members exactly in order.")
    return end


def _validate_fragments(layout: dict[str, JSONValue], seen: set[str]) -> None:
    prerequisites = cast(list[str], layout["prerequisites"])
    steps = cast(list[dict[str, JSONValue]], layout["steps"])
    step_ids = [cast(str, step["id"]) for step in steps]
    names: set[str] = set()
    prefix = business = 0
    for entry in _array(layout["fragments"], MAX_FRAGMENTS):
        spec = _fragment(entry, names)
        if "prerequisites" in spec:
            prefix = _consume(spec["prerequisites"], prerequisites, prefix)
            if "prerequisite_steps" in spec:
                _children(spec["prerequisite_steps"], cast(list[str], spec["prerequisites"]), seen)
        else:
            _require(prefix == len(prerequisites), "Prerequisite fragments must precede business.")
            end = _consume(spec["steps"], step_ids, business)
            _require(any(step["exchange_ids"] for step in steps[business:end]),
                     "Group UI-only steps with a step containing an exchange.")
            business = end
    _require(prefix == len(prerequisites) and business == len(steps),
             "Fragments must cover all prerequisites and business steps.")


def _partition(value: JSONValue) -> list[str]:
    named = isinstance(value, dict) and "fragments" in value
    keys = _LAYOUT_KEYS | {"fragments"} if named else _LAYOUT_KEYS
    loops = isinstance(value, dict) and "row_loops" in value
    if isinstance(value, dict) and "polling_loops" in value:
        keys = keys | {"polling_loops"}
    layout = _record(value, keys | {"row_loops"} if loops else keys)
    uc_id = layout["uc_id"]
    _require(isinstance(uc_id, str) and len(uc_id) <= _MAX_UC_ID
             and _UC_ID.fullmatch(uc_id) is not None, "Expected UC followed by dotted digits.")
    _identifier(layout["name"])
    seen: set[str] = set()
    ordered = _references(layout["prerequisites"], MAX_EXCHANGES).copy()
    prefix_size = len(ordered)
    for step in _array(layout["steps"], MAX_NODES):
        ordered.extend(_step(step, seen, MAX_EXCHANGES - len(ordered)))
    _require(len(ordered) > prefix_size, "At least one business step must contain an exchange.")
    _require(len(ordered) == len(set(ordered)), "Duplicate layout exchange assignment.")
    if named:
        _validate_fragments(layout, seen)
    if loops:
        from har2load.row_loop_model import validate

        validate(layout["row_loops"], ordered)
    if "polling_loops" in layout:
        from har2load import polling

        polling.validate(layout, ordered)
    _require(uc_id not in seen, "Layout node IDs must be distinct from the UC ID.")
    return ordered


def validate_layout(value: JSONValue, ordered_ids: Sequence[str]) -> None:
    """Validate a declared (non-null) layout against immutable source order."""
    ids = _partition(value)
    _require(len(ids) == len(ordered_ids) and ids == list(ordered_ids),
             "Layout exchanges must exactly partition all HAR entries in order.")


def validate_captured_layout(value: JSONValue, capture: Capture, grouping: Grouping) -> None:
    """Legacy order stays auditable; it cannot silently become a new execution order."""
    if value is not None:
        _require(grouping.ordered_exchange_ids == tuple(ex.id for ex in capture.exchanges),
                 "Workspace order conflicts with HAR order; reimport before declaring a layout.")
        validate_layout(value, grouping.ordered_exchange_ids)


def validate_layout_operation(operation: dict[str, JSONValue]) -> None:
    _record(operation, {"op", "layout"})
    if operation["layout"] is not None:
        _partition(operation["layout"])


def set_layout(scenario: dict[str, JSONValue], value: JSONValue,
               capture: Capture, grouping: Grouping) -> None:
    if scenario["schema_version"] != LAYOUT_SCHEMA:
        raise Har2LoadError("SCENARIO_UPGRADE_REQUIRED",
                            "Explicit upgrade_jmeter_layout operation required.", 3)
    validate_captured_layout(value, capture, grouping)
    scenario["jmeter_layout"] = value
