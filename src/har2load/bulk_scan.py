"""Bounded request-only evidence for proposals; never substitute or generate requests."""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from har2load import jmeter
from har2load import jmeter_arguments as arguments
from har2load.binding_locations import BindingLocations, SourceViews, _form, _pairs
from har2load.domain import Har2LoadError, JSONValue
from har2load.generation_types import NativeRequest
from har2load.jmeter_native_fields import _META
from har2load.jmeter_native_runtime import path_token
from har2load.materialization import MAX_FIELDS, MAX_HEADERS, _query_pairs, _Request
from har2load.parameters import MAX_BINDINGS, MAX_LOCATION_LENGTH
from har2load.runtime_types import MAX_RUNTIME_FIELD_BYTES, MAX_RUNTIME_VALUE_BYTES
from har2load.values import MAX_TEXT_BYTES, SCALAR_TYPES, check_text, matches_type, parse_json_text

type _Row = dict[str, JSONValue]
type _Result = tuple[_Row, str]
_ELIGIBLE = "eligible"
_LAYOUT = "unsupported_layout"
_NATIVE = "unsupported_native_field"
_GAP = "unscanned_limit"
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_NATIVE_TYPES = {"string", "integer", "number"}
_FORM_MEDIA = "application/x-www-form-urlencoded"
_JSON_STRUCTURE = re.compile(r'[,:\[{"]')
_JSON_TOKEN = re.compile(r'"|[^][{},:\s"]+')
_STRINGS = json.JSONDecoder()
_UNSAFE = re.compile(f"(?=({_META.pattern}|{jmeter.XML_INVALID.pattern}))")


class _Limit(Exception):
    """A fixed stop signal; retain bounded evidence and flag the unknown remainder."""


@dataclass
class _Scan:
    literal: str
    kind: str
    target: JSONValue
    rows: list[_Result] = field(default_factory=list)
    remaining: int = MAX_FIELDS
    pointer_gap: bool = False

    def visit(self) -> None:
        if self.remaining == 0:
            raise _Limit
        self.remaining -= 1

    def add(self, area: str, reason: str, **address: JSONValue) -> None:
        if len(self.rows) >= MAX_BINDINGS:
            raise _Limit
        self.rows.append(({"area": area, **address}, reason))

    def strings(self, value: str, exact: str, partial: str = "partial_value") -> str | None:
        if value == self.literal:
            return exact
        return partial if self.literal in value else None

    def field(self, layout: bool) -> str:
        if self.kind not in _NATIVE_TYPES:
            return "incompatible_type"
        return _ELIGIBLE if layout else _LAYOUT

    def section(self, area: str, operation: Callable[[], None]) -> None:
        try:
            operation()
        except Har2LoadError as error:
            reason = ("unscanned_conflict" if "CONFLICT" in error.code else
                      _GAP if "LIMIT" in error.code else "unscanned_invalid")
            self.add(area, reason)
        except (ValueError, OverflowError):
            self.add(area, "unscanned_invalid")


def _bounded_count(rows: JSONValue, limit: int) -> None:
    if isinstance(rows, list) and len(rows) > limit:
        raise _Limit


def _headers(state: _Scan, raw: _Row) -> None:
    rows = raw.get("headers", [])
    _bounded_count(rows, MAX_HEADERS)
    for index, (name, value) in enumerate(_pairs(rows)):
        state.visit()
        if name.lower() != "host" and state.literal in value:
            state.add("request_header", "unsupported_header", index=index)


def _path(state: _Scan, request: _Request) -> None:
    path = urlsplit(_url(request.request)).path
    if path.count("/") > MAX_FIELDS:
        raise _Limit
    status = state.field(path_token(state.literal))
    try:
        relative = request.url().split("://", 1)[1].partition("/")[2]
        upper = 1 + len(relative) + 3 * MAX_RUNTIME_VALUE_BYTES
    except Har2LoadError:
        upper = MAX_RUNTIME_FIELD_BYTES + len(path) + 1
    for index, part in enumerate(path.split("/")[1:]):
        state.visit()
        if _BAD_ESCAPE.search(part):
            raise ValueError
        exact = status if upper - len(part) <= MAX_RUNTIME_FIELD_BYTES else _NATIVE
        if reason := state.strings(unquote(part, errors="strict"), exact):
            state.add("request_path", reason, index=index)


def _url(raw: _Row) -> str:
    value = raw.get("url")
    if isinstance(value, str) and len(value) > MAX_TEXT_BYTES:
        raise _Limit
    return BindingLocations._url(raw)


def _editable(source: str) -> bool:
    """Ordinary auto mode needs an exact native Parameters-table round trip."""
    if len(source) > arguments._MAX_BYTES or not source.isascii():
        return False
    try:
        pairs = arguments._pairs(source.encode("ascii"))
    except arguments._KeepRaw:
        return False
    return source == "&".join(f"{arguments._encode(k)}={arguments._encode(v)}" for k, v in pairs)


def _parameters(state: _Scan, source: str, area: str, prefix_size: int | None) -> None:
    if source.count("&") >= MAX_FIELDS:
        raise _Limit
    status = state.field(prefix_size is not None)
    if status == _ELIGIBLE and prefix_size is not None:
        # All eligible values have the same encoded size in a canonical table.
        upper = prefix_size + len(source) + 3 * MAX_RUNTIME_VALUE_BYTES
        if not _editable(source) or (upper > MAX_RUNTIME_FIELD_BYTES
                and upper - len(arguments._encode(state.literal)) > MAX_RUNTIME_FIELD_BYTES):
            status = _NATIVE
    for index, (_, value) in enumerate(_form(source)):
        state.visit()
        if reason := state.strings(value, status):
            state.add(area, reason, index=index)


def _framing_gap(raw: _Row) -> str | None:
    """Without recorded content, contradictory/positive framing is not an empty body."""
    size = raw.get("bodySize")
    if "bodySize" in raw and (type(size) is not int or size < -1):
        return "unscanned_invalid"
    headers = _pairs(raw.get("headers", []))
    lengths = [v.strip(" \t") for k, v in headers if k.lower() == "content-length"]
    transfer = [v.strip(" \t") for k, v in headers if k.lower() == "transfer-encoding"]
    if (len(lengths) > 1 or lengths and transfer or "" in transfer or
            any(not v.isascii() or not v.isdecimal() for v in lengths)):
        return "unscanned_invalid"
    if transfer or any(v.strip("0") for v in lengths) or type(size) is int and size > 0:
        return "unscanned_unavailable"
    return None


def _body_presence(request: _Request) -> str:
    raw = request.request
    data = raw.get("postData")
    empty_text = isinstance(data, dict) and data.get("text") == "" and not data.get("params")
    if "postData" not in raw or empty_text:
        if gap := _framing_gap(raw):
            return gap
    if "postData" in raw:
        if raw.get("method") == "GET" and request.empty_get_placeholder("GET"):
            return "absent"
        return "present"
    if raw.get("bodySize") != 0 and raw.get("method") in ("POST", "PUT", "PATCH"):
        return "unscanned_unavailable"
    return "absent"


def _query(state: _Scan, request: _Request) -> None:
    raw = request.request
    choice = request.views.selection(request.exchange.id, "/request/queryString")
    if choice and choice["representation"] == "queryString":
        rows = raw.get("queryString")
        _bounded_count(rows, MAX_FIELDS)
        source = _query_pairs(rows)
    else:
        source = urlsplit(_url(raw)).query
    if source and raw.get("method") == "POST":
        _post_query(state, request, source)
    else:
        _parameters(state, source, "request_query", _get_prefix(request, source))


def _post_query(state: _Scan, request: _Request, source: str) -> None:
    # A POST keeps the query in Path even when its body uses Parameters.
    if source.count("&") >= MAX_FIELDS:
        raise _Limit
    path_size = len(urlsplit(request.url()).path)
    upper = path_size + 1 + len(source) + 3 * MAX_RUNTIME_VALUE_BYTES
    fields = [piece for piece in source.split("&") if piece]
    for index, (piece, (key, value)) in enumerate(zip(fields, _form(source), strict=True)):
        state.visit()
        ok = bool(key) and upper - len(piece.partition("=")[2]) <= MAX_RUNTIME_FIELD_BYTES
        if reason := state.strings(value, state.field(ok)):
            state.add("request_query", reason, index=index)


def _get_prefix(request: _Request, source: str) -> int | None:
    if not source or request.request.get("method") != "GET":
        return None
    # Native GET parameters share the field budget with the path. Do not lose
    # evidence from an explicitly selected query array if the URL is malformed.
    try:
        if _body_presence(request) != "absent":
            return None
        path = urlsplit(request.url()).path
    except (Har2LoadError, ValueError):
        return None
    return len(path) + 1


class _BodyField:
    """Prove single-slot eligibility on surviving literal segments, not the captured slot."""

    def __init__(self, state: _Scan, text: str, method: JSONValue, *, json: bool) -> None:
        self.text = text
        self.status = state.field(isinstance(method, str) and method in jmeter.BODY_METHODS)
        self.expanded = len(text.encode("utf-8")) + MAX_RUNTIME_VALUE_BYTES + (2 if json else 0)
        self.first_end, self.last_start = len(text) + 1, -1
        # Include overlapping escape sequences: removing a prefix can expose a new pair.
        for match in _UNSAFE.finditer(text):
            self.first_end = min(self.first_end, match.end(1))
            self.last_start = match.start(1)

    def reason(self, start: int, end: int, captured_bytes: int) -> str:
        if self.status != _ELIGIBLE:
            return self.status
        if (self.expanded - captured_bytes > MAX_RUNTIME_FIELD_BYTES
                or self.first_end <= start or self.last_start >= end
                or start > 0 and self.text[start - 1] == "\\"):
            return _NATIVE
        return _ELIGIBLE


def _json_match(state: _Scan, value: JSONValue, field: _BodyField, start: int, end: int
                ) -> str | None:
    if isinstance(value, str):
        result = state.strings(value, _ELIGIBLE if state.kind == "string" else "incompatible_type")
    elif matches_type(value, state.kind) and value == state.target:
        result = _ELIGIBLE
    else:
        result = "incompatible_type" if field.text[start:end] == state.literal else None
    if result == _ELIGIBLE:
        return field.reason(start, end, len(field.text[start:end].encode("utf-8")))
    return result


def _pointer(state: _Scan, parent: str | None, key: str) -> str | None:
    if parent is not None and len(key) <= MAX_LOCATION_LENGTH:
        result = parent + "/" + key.replace("~", "~0").replace("/", "~1")
        if len(result) <= MAX_LOCATION_LENGTH:
            return result
    if not state.pointer_gap:
        state.pointer_gap = True
        state.add("request_body", _GAP)
    return None


def _walk(state: _Scan, value: JSONValue, pointer: str | None, field: _BodyField,
          tokens: Iterator[tuple[int, int]]) -> None:
    state.visit()
    if isinstance(value, (list, dict)):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, child in items:
            if isinstance(value, dict):
                next(tokens)  # Object key: never match it as a value.
            _walk(state, child, _pointer(state, pointer, str(key)), field, tokens)
    else:
        start, end = next(tokens)
        if pointer is not None and (reason := _json_match(state, value, field, start, end)):
            state.add("request_json", reason, pointer=pointer)


def _guard_structure(text: str, remaining: int) -> None:
    # Cap parser allocation *before* building the strict tree. Ignore delimiters
    # inside strings. A flat array, flat object or chain of containers all spend budget.
    position = count = 0
    while match := _JSON_STRUCTURE.search(text, position):
        position = match.end()
        if match[0] == '"':
            _, position = _STRINGS.raw_decode(text, match.start())
        else:
            count += 1
            if count > 2 * remaining:
                raise _Limit


def _tokens(text: str) -> Iterator[tuple[int, int]]:
    """Offsets in an already strictly validated document, including object keys."""
    position = 0
    while match := _JSON_TOKEN.search(text, position):
        position = match.end()
        if text[match.start()] == '"':
            _, position = _STRINGS.raw_decode(text, match.start())
        yield match.start(), position


def _prefixes(pattern: str) -> list[int]:
    """KMP prefix lengths; do not rescan a long literal at every overlapping hit."""
    table = [0] * len(pattern)
    matched = 0
    for i in range(1, len(pattern)):
        while matched and pattern[matched] != pattern[i]:
            matched = table[matched - 1]
        matched += pattern[matched] == pattern[i]
        table[i] = matched
    return table


def _occurrences(text: str, pattern: str) -> Iterator[int]:
    if len(pattern) > len(text):
        return
    table, matched = _prefixes(pattern), 0
    for index, character in enumerate(text):
        while matched and pattern[matched] != character:
            matched = table[matched - 1]
        matched += pattern[matched] == character
        if matched == len(pattern):
            yield index + 1 - matched
            matched = table[matched - 1]


def _text_body(state: _Scan, field: _BodyField) -> None:
    size = len(state.literal.encode("utf-8"))
    for start in _occurrences(field.text, state.literal):
        state.visit()
        end = start + len(state.literal)
        state.add("request_text", field.reason(start, end, size), start=start, end=end)


def _form_layout(request: _Request, mime: str, text: str) -> bool:
    if request.request.get("method") != "POST":
        return False
    choice = request.views.selection(request.exchange.id, "/request/postData/mimeType")
    headers = [(key, val) for i, (key, val) in enumerate(_pairs(request.request.get("headers", [])))
               if key.lower() != "content-type" or not choice or choice.get("header_index") == i]
    if not any(k.lower() == "content-type" for k, _ in headers):
        headers.append(("Content-Type", mime))
    native = NativeRequest(request.exchange.id, "", "POST", "",
                           tuple(headers), text.encode("utf-8"))
    try:
        arguments._source(native)
    except arguments._KeepRaw:
        return False
    return True


def _available_body(state: _Scan, request: _Request, media: str, mime: str, text: str) -> None:
    check_text(text)
    if media == _FORM_MEDIA:
        _parameters(state, text, "request_form", 0 if _form_layout(request, mime, text) else None)
    elif media == "application/json" or media.endswith("+json"):
        _guard_structure(text, state.remaining)
        field = _BodyField(state, text, request.request.get("method"), json=True)
        _walk(state, parse_json_text(text), "", field, _tokens(text))
    elif media.startswith("text/"):
        _text_body(state, _BodyField(state, text, request.request.get("method"), json=False))
    else:
        state.add("request_body", "unscanned_opaque")


def _opaque(request: _Request) -> bool:
    raw = request.request.get("postData")
    if not isinstance(raw, dict):
        return False
    _bounded_count(raw.get("params"), MAX_FIELDS)
    headers = _pairs(request.request.get("headers", []))
    return raw.get("encoding") is not None or any(
        k.lower() in {"content-encoding", "content-transfer-encoding"}
        and v.strip().lower() != "identity" for k, v in headers)


def _selected_body(state: _Scan, request: _Request) -> None:
    views, entity = request.views, request.exchange.id
    body = views.body(entity, "request")
    if body.view_status != "available" or body.text is None:
        reasons = {"invalid": "unscanned_invalid", "unavailable": "unscanned_unavailable",
                   "limit_exceeded": _GAP}
        state.add("request_body", reasons.get(body.view_status, "unscanned_opaque"))
        return
    if not body.text and (gap := _framing_gap(request.request)):
        state.add("request_body", gap)
        return
    media = views.media(entity)
    _available_body(state, request, media, body.mime_type or media, body.text)


def _body(state: _Scan, request: _Request) -> None:
    presence = _body_presence(request)
    if presence == "absent":
        return
    if presence != "present":
        state.add("request_body", presence)
    elif _opaque(request):
        state.add("request_body", "unscanned_opaque")
    else:
        _selected_body(state, request)


def _state(literal: str, value_type: str) -> _Scan:
    if (not isinstance(literal, str) or not literal or not isinstance(value_type, str)
            or value_type not in SCALAR_TYPES):
        raise Har2LoadError("BULK_SCAN_INPUT_INVALID", "Expected a nonempty scalar literal.")
    check_text(literal, MAX_RUNTIME_VALUE_BYTES)
    target = literal if value_type == "string" else parse_json_text(literal)
    if not matches_type(target, value_type):
        raise Har2LoadError("BULK_SCAN_INPUT_INVALID", "Literal does not match the declared type.")
    return _Scan(literal, value_type, target)


def scan_exchange(views: SourceViews, exchange_id: str, literal: str, value_type: str
                  ) -> list[tuple[dict[str, JSONValue], str]]:
    """Return private model addresses and fixed reasons, not proof of native plan readiness."""
    state = _state(literal, value_type)
    exchange = views.exchange(exchange_id)
    try:
        request = _Request(views, exchange, [], {}, [])
    except Har2LoadError:
        return [({"area": "request"}, "unscanned_invalid")]
    try:
        state.section("request_header", lambda: _headers(state, request.request))
        state.section("request_path", lambda: _path(state, request))
        state.section("request_query", lambda: _query(state, request))
        state.section("request_body", lambda: _body(state, request))
    except _Limit:
        state.rows.append(({"area": "request"}, _GAP))
    return state.rows
