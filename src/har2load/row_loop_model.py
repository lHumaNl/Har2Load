"""Explicit row loops: validate final HAR coordinates and complete, positional JSON evidence."""

import re
from collections.abc import Sequence
from copy import deepcopy
from typing import cast

from har2load.binding_locations import SourceViews
from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.extraction import MAX_MATCHES, MAX_PATH_TOKENS, MAX_SELECTOR_LENGTH
from har2load.jmeter_native_runtime import safe_name
from har2load.values import parse_json_text

type _Row = dict[str, JSONValue]
_COMMON = {"name", "path"}
_TEMPLATE = {"fields", "constants"}
_COORDINATES = {"producer", "start", "end"}
_PERSISTED = {"producer_id", "exchange_ids"}
MAX_REQUESTS_PER_ROW = 8
_FIELD = {"name", "source", "target"}
_MIN_ROWS = 2
_MAX_FIELDS = 8
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,47}")
_SIBLING = re.compile(r"_(?:matchNr|N|[0-9]+|ALL|g[0-9]*)\Z")
# JSON string slots allow literal slashes; this is not the URL token contract.
_ID = re.compile(r"[A-Za-z0-9./_~-]{1,256}")


def _invalid(index: int, reason: str) -> Har2LoadError:
    return Har2LoadError("ROW_LOOP_INVALID", reason, 3, location=f"/row_loops/{index}")


def _evidence(index: int, reason: str, slot: int | None = None) -> Har2LoadError:
    location = f"/row_loops/{index}"
    if slot is not None:
        location += f"/exchange_ids/{slot}"
    return Har2LoadError("ROW_LOOP_EVIDENCE", reason, 3, location=location)


def _array(value: JSONValue) -> list[JSONValue]:
    if not isinstance(value, list):
        raise _invalid(0, "Expected an array of row loops.")
    return value


def _keys(loop: _Row, coordinates: set[str]) -> bool:
    return loop.keys() - {"counter"} == (
        _COMMON | coordinates | ({"requests"} if "requests" in loop else _TEMPLATE))


def counter_name(loop: _Row) -> str:
    return cast(str, loop.get("counter", str(loop["name"]) + "Count"))


def templates(loop: _Row) -> list[_Row]:
    """Request slots in execution order; single-request plans keep their 0.28 form."""
    return cast(list[_Row], loop["requests"]) if "requests" in loop else [loop]


def body_name(loop: _Row, slot: int) -> str:
    name = cast(str, loop["name"])
    return f"{name}Body{slot + 1}" if "requests" in loop else name


def _expand_one(value: JSONValue, index: int, ids: list[str], cursor: int) -> tuple[_Row, int]:
    if not isinstance(value, dict) or not _keys(value, _COORDINATES):
        raise _invalid(index, "Unexpected or missing compact row loop fields.")
    if not all(type(value[key]) is int for key in _COORDINATES):
        raise _invalid(index, "Expected integer HAR coordinates.")
    producer, start, end = (cast(int, value[key]) for key in ("producer", "start", "end"))
    if not (cursor <= producer and producer + 1 == start and start <= end < len(ids)
            and _MIN_ROWS <= end - start + 1 <= MAX_MATCHES):
        raise _invalid(index, "Expected ordered, disjoint producer and adjacent request spans.")
    return {**{k: v for k, v in value.items() if k not in _COORDINATES},
            "producer_id": ids[producer], "exchange_ids": list(ids[start:end + 1])}, end + 1


def expand(value: JSONValue, capture: Capture) -> list[JSONValue]:
    """Resolve zero-based, inclusive final HAR spans without reading unselected bodies."""
    ids = [exchange.id for exchange in capture.exchanges]
    result: list[JSONValue] = []
    cursor = 0
    for index, item in enumerate(_array(value)):
        loop, cursor = _expand_one(item, index, ids, cursor)
        result.append(loop)
    validate(result, ids)
    return deepcopy(result)


def _identifier(value: JSONValue, index: int) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise _invalid(index, "Expected an ASCII identifier starting with a letter, length 1–48.")
    return value


def _claim(value: JSONValue, index: int, names: set[str]) -> None:
    name = _identifier(value, index)
    if not safe_name(name) or _SIBLING.search(name) or name in names:
        raise _invalid(index, "Duplicate or reserved loop or field name.")
    names.add(name)


def _check_path(value: JSONValue, index: int) -> None:
    if not isinstance(value, str) or len(value) > MAX_SELECTOR_LENGTH or not value.startswith("$."):
        raise _invalid(index, "Expected a bounded dot path to an array.")
    parts = value[2:].split(".")
    if len(parts) > MAX_PATH_TOKENS or not all(_IDENTIFIER.fullmatch(part) for part in parts):
        raise _invalid(index, "Expected only simple dot path identifiers.")


def _constants(value: JSONValue, index: int) -> set[str]:
    if not isinstance(value, dict) or not all(type(v) is bool for v in value.values()):
        raise _invalid(index, "Expected an explicit object of boolean constants.")
    return {_identifier(key, index) for key in value}


def _mapping(field: JSONValue, index: int, names: set[str],
             reused: dict[str, str]) -> tuple[str, str, bool]:
    if not isinstance(field, dict) or not _FIELD <= field.keys() <= _FIELD | {"optional"}:
        raise _invalid(index, "Unexpected or missing row field properties.")
    name, source = _identifier(field["name"], index), _identifier(field["source"], index)
    if reused.get(name) != source:
        _claim(name, index, names)
        reused[name] = source
    optional = field.get("optional", False)
    if not isinstance(optional, bool):
        raise _invalid(index, "Expected a boolean optional flag.")
    return source, _identifier(field["target"], index), optional


def _check_fields(loop: _Row, index: int, names: set[str], reused: dict[str, str]) -> None:
    fields = loop["fields"]
    if not isinstance(fields, list) or not 1 <= len(fields) <= _MAX_FIELDS:
        raise _invalid(index, "Expected one to eight field mappings.")
    sources: set[str] = set()
    targets = _constants(loop["constants"], index)
    optional = 0
    for field in fields:
        source, target, is_optional = _mapping(field, index, names, reused)
        if source in sources or target in targets:
            raise _invalid(index, "Duplicate row source or request target.")
        sources.add(source)
        targets.add(target)
        optional += is_optional
    if optional > 1 or optional == len(fields):
        raise _invalid(index, "Expected at least one required and at most one optional field.")


def _check_templates(loop: _Row, index: int, names: set[str]) -> None:
    if "counter" in loop:
        _claim(loop["counter"], index, names)
    if "requests" in loop:
        items = loop["requests"]
        if not isinstance(items, list) or not 2 <= len(items) <= MAX_REQUESTS_PER_ROW or any(
                not isinstance(item, dict) or item.keys() != _TEMPLATE for item in items):
            raise _invalid(index, "Provide two to eight ordered request templates.")
    slots = templates(loop)
    count = len(cast(list[str], loop["exchange_ids"]))
    if count % len(slots) or count // len(slots) < _MIN_ROWS:
        raise _invalid(index, "Incomplete request group or fewer than two rows.")
    reused: dict[str, str] = {}
    for template in slots:
        _check_fields(template, index, names, reused)


def _span(loop: _Row, index: int, positions: dict[str, int], cursor: int) -> int:
    producer, ids = loop["producer_id"], loop["exchange_ids"]
    if not isinstance(producer, str) or positions.get(producer, -1) < cursor:
        raise _invalid(index, "Expected a known producer after all previous spans.")
    if not isinstance(ids, list) or not _MIN_ROWS <= len(ids) <= MAX_MATCHES:
        raise _invalid(index, "Expected 2–1000 consumer exchanges.")
    start = positions[producer] + 1
    for position, key in enumerate(ids, start):
        if not isinstance(key, str) or positions.get(key) != position:
            raise _invalid(index, "Requests must immediately follow the producer in HAR order.")
    return start + len(ids)


def validate(value: JSONValue, ordered_ids: Sequence[str]) -> None:
    """Check persisted schema and full spans, including the producer in each disjoint range."""
    loops = _array(value)
    positions = {key: i for i, key in enumerate(ordered_ids)}
    if len(positions) != len(ordered_ids) or "" in positions:
        raise _invalid(0, "Expected unique, nonempty HAR exchange IDs.")
    names: set[str] = set()
    cursor = 0
    for index, loop in enumerate(loops):
        if not isinstance(loop, dict) or not _keys(loop, _PERSISTED):
            raise _invalid(index, "Unexpected or missing persisted row loop fields.")
        cursor = _span(loop, index, positions, cursor)
        _claim(loop["name"], index, names)
        _check_path(loop["path"], index)
        _check_templates(loop, index, names)


def _model_constraints(scenario: _Row) -> tuple[set[str], set[str]]:
    parameters = cast(_Row, scenario.get("parameters", {}))
    extensions = cast(_Row, scenario.get("target_extensions", {}))
    occupied = {cast(str, item["exchange_id"]) for key in ("extractors", "bindings")
                for item in cast(list[_Row], parameters.get(key, []))}
    for block in cast(list[_Row], extensions.get("blocks", [])):
        occupied.add(cast(str, cast(_Row, block["placement"])["exchange_id"]))
    names: set[str] = set()
    for variable in cast(list[_Row], parameters.get("variables", [])):
        initializer = cast(_Row, variable["initialize"])
        if "exchange_id" in initializer:
            occupied.add(cast(str, initializer["exchange_id"]))
        source = cast(_Row, variable["source"])
        names.add(cast(str, variable["name"]))
        if source["kind"] == "external":
            names.add(cast(str, source["key"]))
    # A concat export can hide a native base which is itself a numbered sibling.
    bases = names | {name.removesuffix("_ALL") for name in names}
    return occupied, bases | {_SIBLING.sub("", name) for name in bases}


def _document(views: SourceViews, key: str, index: int, slot: int | None = None) -> JSONValue:
    side = "response" if slot is None else "request"
    try:
        body = views.body(key, side)
        if body.view_status != "available" or body.text is None:
            raise ValueError
        if slot is not None:
            media = views.media(key)
            if media != "application/json" and not media.endswith("+json"):
                raise ValueError
        return parse_json_text(body.text)
    except (Har2LoadError, ValueError, KeyError, TypeError):
        raise _evidence(index, "Expected an available, unambiguous JSON body.", slot) from None


def _rows(views: SourceViews, loop: _Row, index: int, count: int) -> list[JSONValue]:
    current = _document(views, cast(str, loop["producer_id"]), index)
    for segment in cast(str, loop["path"])[2:].split("."):
        if not isinstance(current, dict) or segment not in current:
            raise _evidence(index, "Producer path does not resolve to one array.")
        current = current[segment]
    if not isinstance(current, list) or len(current) != count:
        raise _evidence(index, "Producer array must have exactly one row per request.")
    return current


def _check_pair(row: JSONValue, request: JSONValue, loop: _Row, index: int, slot: int) -> None:
    if not isinstance(row, dict) or not isinstance(request, dict):
        raise _evidence(index, "Expected one row object and one request object.", slot)
    constants = cast(_Row, loop["constants"])
    # Identity matters here: JSON numbers 0 and 1 compare equal to False and True.
    if any(request.get(key) is not value for key, value in constants.items()):
        raise _evidence(index, "Missing or mismatched boolean constant.", slot)
    expected = set(constants)
    for field in cast(list[_Row], loop["fields"]):
        source, target = cast(str, field["source"]), cast(str, field["target"])
        if source not in row and field.get("optional"):
            continue
        token = row.get(source)
        if not isinstance(token, str) or not _ID.fullmatch(token) or request.get(target) != token:
            raise _evidence(index, "Expected equal string IDs (1–256 unreserved ASCII or /).", slot)
        expected.add(target)
    if request.keys() != expected:
        raise _evidence(index, "Request contains undeclared or unexpectedly present keys.", slot)


def _check_loop(views: SourceViews, index: int, loop: _Row,
                occupied: set[str], names: set[str]) -> None:
    slots = templates(loop)
    declared = {loop["name"], loop.get("counter")}
    declared.update(f["name"] for spec in slots for f in cast(list[_Row], spec["fields"]))
    if not names.isdisjoint(declared):
        raise _evidence(index, "Row loop names conflict with existing variables or input keys.")
    ids = cast(list[str], loop["exchange_ids"])
    rows = _rows(views, loop, index, len(ids) // len(slots))
    for slot, key in enumerate(ids):
        if key in occupied:
            raise _evidence(index, "Consumer has a binding, producer, extractor or code.", slot)
        raw = views.exchange(key).raw
        request = raw.get("request") if isinstance(raw, dict) else None
        if not isinstance(request, dict) or request.get("method") != "POST":
            raise _evidence(index, "Expected a POST consumer.", slot)
        row, position = divmod(slot, len(slots))
        _check_pair(rows[row], _document(views, key, index, slot), slots[position], index, slot)


def check_evidence(value: JSONValue, capture: Capture, scenario: dict[str, JSONValue]) -> None:
    """Check selected bodies against the final validated scenario, never independent columns."""
    validate(value, [exchange.id for exchange in capture.exchanges])
    if not value:
        return
    selections = cast(list[JSONValue], scenario.get("representation_selections", []))
    try:
        views = SourceViews(capture, selections)
        occupied, names = _model_constraints(scenario)
    except (Har2LoadError, KeyError, TypeError, AttributeError):
        raise _evidence(0, "Invalid final scenario for row loop evidence.") from None
    for index, loop in enumerate(cast(list[_Row], value)):
        _check_loop(views, index, loop, occupied, names)
