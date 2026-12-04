"""Splice only planned JSON tokens in an already strictly validated HAR."""

import json
import re
from collections.abc import Iterator

from har2load.annotation import _OFFSETS, _member, _skip
from har2load.domain import Har2LoadError
from har2load.http1_plan import HTTP11, Plan, SidePlan
from har2load.workspace import MAX_CAPTURE_BYTES

type Edit = tuple[int, int, str]
_STRUCTURE = re.compile(rb'["{}\[\],:]')
_IN_STRING = re.compile(rb'["\\]')
_TOKEN_LIMIT = 500_000
_DEPTH_LIMIT = 128


def _after_string(raw: bytes, pos: int) -> int:
    while m := _IN_STRING.search(raw, pos):
        if raw[m.start()] == ord('"'):
            return m.end()
        pos = m.end() + 1  # Skip the escaped byte, not a quote/delimiter token.
    raise Har2LoadError("HAR_INVALID_JSON", "Unterminated JSON string.", 3)


def check_json_budget(raw: bytes) -> None:
    """Bound JSON object allocations before strict decoding, never count string contents."""
    pos = depth = tokens = 0
    while m := _STRUCTURE.search(raw, pos):
        token = raw[m.start()]
        tokens += 1
        depth += int(token in b"{[") - int(token in b"]}")
        if depth > _DEPTH_LIMIT or tokens > _TOKEN_LIMIT:
            raise Har2LoadError("HTTP1_JSON_LIMIT", "Input JSON exceeds structural limits.", 3)
        if depth < 0:
            raise Har2LoadError("HAR_INVALID_JSON", "Unbalanced input JSON.", 3)
        pos = _after_string(raw, m.end()) if token == ord('"') else m.end()


def _items(text: str, array: int) -> Iterator[tuple[int, int, int]]:
    pos = _skip(text, array + 1)
    while text[pos] != "]":
        _, end = _OFFSETS.raw_decode(text, pos)
        sep = _skip(text, end)
        yield pos, end, sep
        if text[sep] == "]":
            break
        pos = _skip(text, sep + 1)


def _replace_string(text: str, obj: int, key: str, replacement: str) -> Edit:
    start = _member(text, obj, key)
    _, end = _OFFSETS.raw_decode(text, start)
    return start, end, json.dumps(replacement)


def _headers(text: str, array: int, plan: SidePlan) -> Iterator[Edit]:
    # Keep every untouched row, escape and whitespace token. Remove only the
    # object and its surplus comma; no reserialization of unrelated extension data.
    rows = list(_items(text, array))
    last_kept = next((i for i in reversed(range(len(rows))) if i not in plan.removed), -1)
    for i, (start, end, sep) in enumerate(rows):
        if i in plan.removed:
            yield start, end, ""
        if i == plan.rename_authority:
            yield _replace_string(text, start, "name", "Host")
        if text[sep] == "," and (i in plan.removed or i == last_kept):
            yield sep, sep + 1, ""
    if plan.append_host is not None:
        close = rows[-1][2] if rows else _skip(text, array + 1)
        row = json.dumps({"name": "Host", "value": plan.append_host}, separators=(",", ":"))
        yield close, close, ("," if last_kept >= 0 else "") + row


def _entry_edits(text: str, start: int, plan: Plan) -> list[Edit]:
    edits: list[Edit] = []
    for side, change in plan.items():
        if not (change.rewrite_version or change.removed or change.rename_authority is not None
                or change.append_host is not None):
            continue
        obj = _member(text, start, side)
        if change.rewrite_version:
            edits.append(_replace_string(text, obj, "httpVersion", HTTP11))
        if change.removed or change.rename_authority is not None or change.append_host is not None:
            edits.extend(_headers(text, _member(text, obj, "headers"), change))
    return sorted(edits)


def _splice(text: str, plans: dict[int, Plan]) -> bytes:
    root = _skip(text, int(text.startswith("\ufeff")))
    array = _member(text, _member(text, root, "log"), "entries")
    pieces: list[str] = []
    last = 0
    for i, (start, _, _) in enumerate(_items(text, array)):
        if i in plans:
            for left, right, replacement in _entry_edits(text, start, plans[i]):
                pieces.extend((text[last:left], replacement))
                last = right
    pieces.append(text[last:])
    return "".join(pieces).encode("utf-8")


def render(raw: bytes, plans: dict[int, Plan]) -> bytes:
    if not plans:
        return raw
    result = _splice(raw.decode("utf-8"), plans)
    if len(result) > MAX_CAPTURE_BYTES:
        raise Har2LoadError("HTTP1_OUTPUT_LIMIT", "Converted HAR exceeds the import limit.", 3)
    try:
        check_json_budget(result)
    except Har2LoadError as exc:
        if exc.code != "HTTP1_JSON_LIMIT":
            raise
        raise Har2LoadError("HTTP1_OUTPUT_LIMIT", "Converted HAR exceeds JSON limits.", 3) from None
    return result
