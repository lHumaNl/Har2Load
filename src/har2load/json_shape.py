"""Private, value-free projections of one revision's selected JSON body."""

from collections.abc import Iterable
from itertools import islice
from pathlib import Path
from typing import cast

from har2load.application import Application
from har2load.binding_locations import SourceViews
from har2load.domain import Body, Har2LoadError, JSONValue
from har2load.full_view import MAX_VIEW_BYTES, check_file_args, publish_view
from har2load.parameters import MAX_LOCATION_LENGTH
from har2load.presentation import envelope, find_exchange, resolve_pointer, validate_range
from har2load.serialization import canonical_bytes
from har2load.values import parse_json_text
from har2load.workspace import PRIVACY_WARNING, WorkspaceSnapshot

type _Row = dict[str, JSONValue]
_MAX_CHILDREN = 50
# Reserve room under the CLI cap for both pointers in the data and continuation.
_ROW_BUDGET = 48 * 1024


def _validate(revision: int, side: str, pointer: str, decode_string: bool) -> None:
    if type(revision) is not int or revision < 1:
        raise Har2LoadError("REVISION_NOT_FOUND", "Specify a positive revision.")
    if side not in ("request", "response") or type(decode_string) is not bool:
        raise Har2LoadError("VIEW_ARGUMENT_CONFLICT", "Invalid JSON side or decode mode.")
    if not isinstance(pointer, str):
        raise Har2LoadError("LOCATION_INVALID", "Expected an RFC 6901 JSON pointer.")
    if len(pointer) > MAX_LOCATION_LENGTH:
        raise Har2LoadError("LOCATION_TOO_LONG",
                            f"Pointer exceeds {MAX_LOCATION_LENGTH} characters.")


def _load_body(app: Application, workspace: Path, revision: int, exchange_id: str,
               side: str) -> tuple[WorkspaceSnapshot, Body]:
    snapshot, capture, _ = app._load(workspace, revision)
    exchange = find_exchange(capture, exchange_id)
    selections = cast(list[JSONValue], snapshot.scenario.get("representation_selections", []))
    return snapshot, SourceViews(capture, selections).body(exchange.id, side)


def _select(body: Body, pointer: str, decode_string: bool) -> JSONValue:
    if body.view_status != "available" or body.text is None:
        raise Har2LoadError(f"JSON_BODY_{body.view_status.upper()}",
                            "Selected body has no available text view.", 3)
    if not body.text:
        raise Har2LoadError("JSON_BODY_EMPTY", "Selected body is empty.", 3)
    selected = resolve_pointer(parse_json_text(body.text), pointer)
    if not decode_string:
        return selected
    if not isinstance(selected, str):
        raise Har2LoadError("JSON_STRING_REQUIRED", "Select a string to decode.")
    try:
        return parse_json_text(selected)
    except Har2LoadError as error:
        if error.code == "JSON_LIMIT_EXCEEDED":
            raise Har2LoadError(error.code, "Embedded JSON exceeds the resource limit.") from None
        raise Har2LoadError("JSON_STRING_INVALID", "Selected string is not strict JSON.") from None


def _shape(value: JSONValue) -> _Row:
    if isinstance(value, dict):
        return {"type": "object", "cardinality": len(value)}
    if isinstance(value, list):
        return {"type": "array", "cardinality": len(value)}
    if isinstance(value, str):
        kind = "string"
    elif isinstance(value, bool):
        kind = "boolean"
    else:
        kind = "null" if value is None else "number"
    return {"type": kind, "cardinality": None}


def _child(key: str | int, value: JSONValue, parent: str, inner: bool) -> _Row:
    # Never present a shortened key or a path into decoded text as a body pointer.
    row = _shape(value)
    token = str(key)
    bounded = len(token) <= MAX_LOCATION_LENGTH
    row["key" if isinstance(key, str) else "index"] = key if bounded else None
    field = "inner_pointer" if inner else "pointer"
    if bounded:
        path = parent + "/" + token.replace("~", "~0").replace("/", "~1")
        if len(path) <= MAX_LOCATION_LENGTH:
            row[field] = path
            return row
    row[field] = None
    row["pointer_error"] = "LOCATION_TOO_LONG"
    return row


def _items(value: JSONValue, start: int, stop: int) -> Iterable[tuple[str | int, JSONValue]]:
    if isinstance(value, dict):
        return islice(value.items(), start, stop)
    if isinstance(value, list):
        return enumerate(value[start:stop], start)
    return ()


def _page(value: JSONValue, parent: str, inner: bool, offset: int, limit: int, *,
          budget: int = _ROW_BUDGET
          ) -> tuple[_Row, int | None]:
    total = len(value) if isinstance(value, (list, dict)) else 0
    start = min(offset, total)
    rows: list[JSONValue] = []
    remaining = budget
    for key, child in _items(value, start, start + limit):
        row = _child(key, child, parent, inner)
        remaining -= len(canonical_bytes(row)) + 1
        if remaining < 0:
            break
        rows.append(row)
    end = start + len(rows)
    page: _Row = {**_shape(value), "offset": start, "children": rows,
                  "inner_pointer": parent if inner else None}
    return page, end if end < total else None


def inspect_json(
    app: Application, workspace: Path, revision: int, exchange_id: str, *,
    side: str, pointer: str, decode_string: bool, offset: int, limit: int, inner_pointer: str = "",
    output: Path | None = None,
) -> dict[str, JSONValue]:
    """Page immediate children in document order; only --decode-string crosses a string."""
    validate_range(offset, limit, _MAX_CHILDREN)
    check_file_args(output, revision, offset)
    _validate(revision, side, pointer, decode_string)
    if inner_pointer:
        if not decode_string:
            raise Har2LoadError("VIEW_ARGUMENT_CONFLICT", "Use --decode-string for inner pointers.")
        _validate(revision, side, inner_pointer, decode_string)
    snapshot, body = _load_body(app, workspace, revision, exchange_id, side)
    value = _select(body, pointer, decode_string)
    if decode_string:
        value = resolve_pointer(value, inner_pointer)
    if output is not None:
        limit = len(value) if isinstance(value, (list, dict)) else 0
    page, next_offset = _page(value, inner_pointer if decode_string else pointer,
                              decode_string, offset, limit,
                              budget=MAX_VIEW_BYTES if output is not None else _ROW_BUDGET)
    args: _Row = {"exchange_id": exchange_id, "side": side, "pointer": pointer,
                  "decode_string": decode_string, "limit": limit}
    if inner_pointer:
        args["inner_pointer"] = inner_pointer
    continuation = None
    if next_offset is not None:
        continuation = {**args, "revision": revision, "offset": next_offset}
    data: _Row = {**args, **page, "capture_sha256": snapshot.capture_sha256,
                  "contains_sensitive_data": True, "redaction": "off",
                  "privacy_warning": PRIVACY_WARNING}
    if output is not None:
        if next_offset is not None:
            raise Har2LoadError("VIEW_OUTPUT_LIMIT", "Narrow the selected structure.", 3)
        return publish_view("inspect-json", workspace, snapshot, output, data,
                            {"type": page["type"], "cardinality": page["cardinality"]})
    return envelope("inspect-json", data, workspace_id=snapshot.workspace_id,
                    scenario_revision=snapshot.scenario_revision, continuation=continuation)
