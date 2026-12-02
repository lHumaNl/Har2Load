"""Pure endpoint_v1 display labels, independent of sampler execution properties."""

import json
import re
from collections.abc import Iterator
from hashlib import sha256
from urllib.parse import quote, unquote_plus

from har2load.generation_types import NativeRequest
from har2load.parameters import MAX_BINDINGS
from har2load.runtime_types import RuntimeRequest, RuntimeSlot
from har2load.values import MAX_TEXT_BYTES

FOLDED_BINDINGS = "Har2Load.label_path_bindings"
FOLDED_QUERY_BINDINGS = "Har2Load.label_query_bindings"
type _Bindings = tuple[tuple[int, str], ...]
type _Parts = tuple[str | RuntimeSlot, ...]
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_AUTHORITY = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/]*")
_ENDPOINT_END = re.compile(r"[?#]")
_LABEL_LIMIT = 256
_DIGEST_LENGTH = 12
_INVALID_PLAN = "JMETER_RUNTIME_PLAN_INVALID"
_QUERY_ENCODING = "JMETER_LABEL_QUERY_ENCODING_UNSUPPORTED"
_INVALID_ESCAPE = re.compile(r"%(?![a-fA-F0-9]{2})")


class LabelRejected(ValueError):
    """Fixed diagnostic when a plan cannot supply a valid endpoint label."""


def _checked_bindings(value: object) -> _Bindings:
    if not isinstance(value, (tuple, list)) or len(value) > MAX_BINDINGS:
        raise LabelRejected(_INVALID_PLAN)
    pairs: list[tuple[int, str]] = []
    previous = -1
    for pair in value:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise LabelRejected(_INVALID_PLAN)
        index, name = pair
        if (type(index) is not int or index <= previous or not isinstance(name, str)
                or not _NAME.fullmatch(name)):
            raise LabelRejected(_INVALID_PLAN)
        pairs.append((index, name))
        previous = index
    return tuple(pairs)


def encode_bindings(bindings: _Bindings) -> str:
    """Serialize only ordered location indexes and exported identifiers, never labels."""
    checked = _checked_bindings(bindings)
    try:
        text = json.dumps(checked, separators=(",", ":"))
    except ValueError:
        raise LabelRejected(_INVALID_PLAN) from None
    if len(text) > MAX_TEXT_BYTES:
        raise LabelRejected(_INVALID_PLAN)
    return text


def decode_bindings(text: str) -> _Bindings:
    """Read bounded folded-binding provenance from a generated static sampler."""
    if not isinstance(text, str) or len(text) > MAX_TEXT_BYTES or not text.isascii():
        raise LabelRejected(_INVALID_PLAN)
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise LabelRejected(_INVALID_PLAN) from None
    return _checked_bindings(value)


def _before_query(parts: tuple[str | RuntimeSlot, ...]) -> Iterator[str | RuntimeSlot]:
    for part in parts:
        if isinstance(part, str) and (end := _ENDPOINT_END.search(part)):
            yield part[:end.start()]
            return
        yield part


def _path_parts(parts: tuple[str | RuntimeSlot, ...]) -> Iterator[str | RuntimeSlot]:
    endpoint = list(_before_query(parts))
    # Each slot occupies one opaque character for offset calculation only. We yield
    # original typed parts by position; no sentinel or captured value is matched.
    shape = "".join(part if isinstance(part, str) else "_" for part in endpoint)
    authority = _AUTHORITY.match(shape)
    if authority is None:
        raise LabelRejected(_INVALID_PLAN)
    skip = authority.end()
    for part in endpoint:
        size = len(part) if isinstance(part, str) else 1
        if skip < size:
            yield part[skip:] if isinstance(part, str) else part
        skip = max(0, skip - size)


def _display(part: str | RuntimeSlot, names: dict[str, str], encoding: str) -> str:
    if isinstance(part, str):
        return part
    name = names.get(part.variable_id)
    if part.encoding != encoding or not isinstance(name, str) or not _NAME.fullmatch(name):
        raise LabelRejected(_INVALID_PLAN)
    return f"_{name}_"


def _folded_path(path: str, bindings: _Bindings) -> str:
    pairs = _checked_bindings(bindings)
    if not pairs:
        return path
    # The leading slash precedes segment zero; interior and trailing empty
    # segments remain addressable. Escaped slashes are data, not separators.
    segments = path.split("/")
    if pairs[-1][0] >= len(segments) - 1:
        raise LabelRejected(_INVALID_PLAN)
    for index, name in pairs:
        segments[index + 1] = f"_{name}_"
    return "/".join(segments)


def _query_parts(parts: _Parts) -> Iterator[str | RuntimeSlot]:
    """Include the literal '?' if present, and stop before the first fragment."""
    started = False
    for part in parts:
        if not started:
            if not isinstance(part, str) or (match := _ENDPOINT_END.search(part)) is None:
                continue
            part = part[match.start():]
            started = True
        if isinstance(part, str) and "#" in part:
            yield part.partition("#")[0]
            return
        yield part


def _decoded(component: str) -> str:
    if _INVALID_ESCAPE.search(component):
        raise LabelRejected(_QUERY_ENCODING)
    try:
        value = unquote_plus(component, errors="strict")
        if not value.isprintable():
            value = "".join(c if c.isprintable() else quote(c, safe="") for c in value)
    except UnicodeError:
        raise LabelRejected(_QUERY_ENCODING) from None
    return value.replace("${", "%24{")


def _query_suffix(parts: _Parts, names: dict[str, str], bindings: _Bindings) -> str:
    query = "".join(_display(part, names, "form") for part in _query_parts(parts))
    folded = dict(_checked_bindings(bindings))
    fields = query[1:].split("&")
    index = 0
    for position, field in enumerate(fields):
        if not field:
            continue  # As in materialization._encoded: empty fragments have no index.
        key, equals, value = field.partition("=")
        display = _decoded(value)
        if index in folded:
            equals, display = "=", f"_{folded.pop(index)}_"
        fields[position] = _decoded(key) + equals + display
        index += 1
    if folded:
        raise LabelRejected(_INVALID_PLAN)
    return query[:1] + "&".join(fields)


def sampler_label(
    request: NativeRequest, runtime_request: RuntimeRequest | None, variable_names: dict[str, str],
    *, include_query: bool = False,
) -> str:
    """Label the URL without looking up runtime values; optional query text is private."""
    parts = runtime_request.url.parts if runtime_request is not None else (request.url,)
    path = "".join(_display(part, variable_names, "path") for part in _path_parts(parts))
    if runtime_request is None:
        path = _folded_path(path, request.label_path_bindings)
    elif request.label_path_bindings:
        raise LabelRejected(_INVALID_PLAN)
    label = path.lstrip("/").replace("${", "%24{") or "/"
    if include_query:
        if runtime_request is not None and request.label_query_bindings:
            raise LabelRejected(_INVALID_PLAN)
        label += _query_suffix(parts, variable_names, request.label_query_bindings)
    if request.method != "GET":
        label = f"{request.method} {label}"
    if len(label) <= _LABEL_LIMIT:
        return label
    suffix = "~" + sha256(label.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]
    return label[:_LABEL_LIMIT - len(suffix)] + suffix
