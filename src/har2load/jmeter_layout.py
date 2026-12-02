"""Strict, offline validation of a single authored UC; never infer or reorder steps."""

import re
from collections.abc import Sequence
from typing import cast

from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue

LAYOUT_SCHEMA = "1.6"
SET_LAYOUT = "set_jmeter_layout"
MAX_NODES = 1024  # Steps and substeps combined, including empty UI actions.
MAX_EXCHANGES = 10_000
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


def _step(value: JSONValue, seen: set[str], remaining: int) -> list[str]:
    step = _node(value, _STEP_KEYS, seen)
    _require(step["controller"] in ("TC", "SC"), "Unsupported step controller.")
    ids = _references(step["exchange_ids"], remaining)
    substeps = _array(step["substeps"], MAX_NODES)
    offset = 0
    for substep in substeps:
        child = _node(substep, _SUBSTEP_KEYS, seen)
        child_ids = _references(child["exchange_ids"], len(ids) - offset)
        _require(ids[offset:offset + len(child_ids)] == child_ids,
                 "Substeps must partition the parent exchanges in order.")
        offset += len(child_ids)
    _require(not substeps or offset == len(ids), "Substeps must cover the entire parent step.")
    return ids


def _partition(value: JSONValue) -> list[str]:
    layout = _record(value, _LAYOUT_KEYS)
    uc_id = layout["uc_id"]
    _require(isinstance(uc_id, str) and len(uc_id) <= _MAX_UC_ID
             and _UC_ID.fullmatch(uc_id) is not None, "Expected UC followed by dotted digits.")
    _identifier(layout["name"])
    seen: set[str] = set()
    ordered = _references(layout["prerequisites"], MAX_EXCHANGES).copy()
    prefix_size = len(ordered)
    for step in _array(layout["steps"], MAX_NODES):
        ordered.extend(_step(step, seen, MAX_EXCHANGES - len(ordered)))
    _require(uc_id not in seen, "Layout node IDs must be distinct from the UC ID.")
    _require(len(ordered) > prefix_size, "At least one business step must contain an exchange.")
    _require(len(ordered) == len(set(ordered)), "Duplicate layout exchange assignment.")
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
