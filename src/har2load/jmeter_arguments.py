"""Bounded Parameters-tab lowering for validated static JMeter HttpClient4 samplers."""

import base64
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import quote_plus, unquote_plus

from har2load.generation_types import NativeRequest

_QUERY = "Har2Load.original_query_b64_v1"
_FORM = "Har2Load.original_form_b64_v1"
_RAW = "boolProp[@name='HTTPSampler.postBodyRaw']"
_PATH = "stringProp[@name='HTTPSampler.path']"
_METHOD = "stringProp[@name='HTTPSampler.method']"
_ARGUMENTS = "elementProp[@name='HTTPsampler.Arguments']"
_ROWS = "collectionProp[@name='Arguments.arguments']"
_MEDIA = re.compile(r'application/x-www-form-urlencoded(?:[ \t]*;[ \t]*charset[ \t]*='
                    r'[ \t]*(?:"utf-8"|utf-8))?', re.I | re.ASCII)
_COMPONENT = re.compile(r"(?:[A-Za-z0-9._~*+-]|%[A-Fa-f0-9]{2})*")
_UNSAFE = re.compile(r"\$\{|\\|%[a-fA-F0-9]{2}")
_MAX_BYTES = 64 * 1024
_MAX_FIELDS = 128
_MAX_B64 = 4 * ((_MAX_BYTES + 2) // 3)
_INVALID = "JMETER_ARGUMENTS_INVALID"
type _Pairs = list[tuple[str, str]]


class _KeepRaw(ValueError):
    """Fixed, value-free reason; never leak captured text into status/diagnostics."""


def _component(text: str) -> str:
    if not _COMPONENT.fullmatch(text):
        raise _KeepRaw("raw_syntax")
    try:
        decoded = unquote_plus(text, errors="strict")
    except UnicodeDecodeError:
        raise _KeepRaw("raw_encoding") from None
    if not decoded.isprintable() or _UNSAFE.search(decoded):
        raise _KeepRaw("raw_unsafe")
    return decoded


def _pairs(source: bytes) -> _Pairs:
    if len(source) > _MAX_BYTES or source.count(b"&") >= _MAX_FIELDS:
        raise _KeepRaw("raw_limit")
    if not source.isascii():
        raise _KeepRaw("raw_encoding")
    pairs = []
    for field in source.decode("ascii").split("&"):
        key, equals, value = field.partition("=")
        name = _component(key)
        if not equals or not name or name.strip() != name:
            raise _KeepRaw("raw_syntax")
        pairs.append((name, _component(value)))
    return pairs


def _encode(text: str) -> str:
    # Java's UTF-8 form encoder leaves '*' literal but escapes '~' (unlike quote_plus).
    return quote_plus(text, safe="*").replace("~", "%7E")


def _source(request: NativeRequest) -> tuple[str, bytes]:
    if request.method == "GET" and request.body is None:
        _, sep, query = request.url.partition("?")
        if not sep or not query:
            raise _KeepRaw("raw_no_parameters")
        if len(query) > _MAX_BYTES:
            raise _KeepRaw("raw_limit")
        if not query.isascii():
            raise _KeepRaw("raw_encoding")
        return _QUERY, query.encode("ascii")
    if request.method != "POST" or request.body is None:
        raise _KeepRaw("raw_not_applicable")
    types = [v.strip(" \t") for k, v in request.headers if k.lower() == "content-type"]
    if len(types) != 1 or not _MEDIA.fullmatch(types[0]):
        raise _KeepRaw("raw_media_type")
    if any(k.lower() in {"content-encoding", "content-transfer-encoding", "transfer-encoding"}
           for k, _ in request.headers):
        raise _KeepRaw("raw_encoding")
    return _FORM, request.body


def _row(name: str, value: str) -> ET.Element:
    row = ET.Element("elementProp", name=name, elementType="HTTPArgument")
    for field in ("HTTPArgument.always_encode", "HTTPArgument.use_equals"):
        ET.SubElement(row, "boolProp", name=field).text = "true"
    for field, text in (("Argument.name", name), ("Argument.value", value),
                        ("Argument.metadata", "=")):
        ET.SubElement(row, "stringProp", name=field).text = text
    return row


def _required(parent: ET.Element, selector: str) -> ET.Element:
    matches = parent.findall(selector)
    if len(matches) != 1:
        raise ValueError(_INVALID)
    return matches[0]


@dataclass
class NodeBudget:
    remaining: int


def _install(node: ET.Element, marker: str, source: bytes, pairs: _Pairs,
             budget: NodeBudget | None) -> str:
    arguments = _required(node, _ARGUMENTS)
    rows = _required(arguments, _ROWS)
    raw = _required(node, _RAW)
    path = _required(node, _PATH)
    new_rows = [_row(key, value) for key, value in pairs]
    if budget is not None:
        # Replace existing children and add one source marker. Count the actual
        # XML so a change to the GUI row schema cannot silently bypass the cap.
        delta = (1 + sum(1 for row in new_rows for _ in row.iter())
                 - sum(1 for row in rows for _ in row.iter()))
        if delta > budget.remaining:
            return "raw_node_limit"
        budget.remaining -= delta
    if marker == _QUERY:
        prefix, sep, query = (path.text or "").partition("?")
        if not sep or query != source.decode("ascii"):
            raise ValueError(_INVALID)
        path.text = prefix
    rows[:] = new_rows
    arguments.set("guiclass", "HTTPArgumentsPanel")
    raw.text = "false"
    ET.SubElement(node, "stringProp", name=marker).text = base64.b64encode(source).decode("ascii")
    return "editable"


def apply_arguments(sampler: ET.Element, request: NativeRequest, *, mode: str,
                    budget: NodeBudget | None = None) -> str:
    """Apply once to the generated static raw sampler. All raw outcomes leave it untouched."""
    if mode == "raw":
        return "raw_requested"
    if mode not in {"auto", "editable"}:
        raise ValueError("JMETER_ARGUMENT_MODE_INVALID")
    try:
        marker, source = _source(request)
        pairs = _pairs(source)
    except _KeepRaw as reason:
        return str(reason)
    if mode == "auto":
        canonical = "&".join(f"{_encode(k)}={_encode(v)}" for k, v in pairs)
        if canonical.encode("ascii") != source:
            return "raw_noncanonical"
    return _install(sampler, marker, source, pairs, budget)


def _original(marker: ET.Element) -> bytes:
    text = marker.text or ""
    if marker.tag != "stringProp" or len(marker) or len(text) > _MAX_B64 or not text.isascii():
        raise ValueError(_INVALID)
    try:
        source = base64.b64decode(text, validate=True)
        _pairs(source)  # Apply the same bounded literal grammar before handing data to composition.
    except ValueError:
        raise ValueError(_INVALID) from None
    if base64.b64encode(source).decode("ascii") != text:
        raise ValueError(_INVALID)
    return source


def _legacy_body(rows: ET.Element, raw: str | None) -> bytes | None:
    if raw == "false" and not len(rows):
        return None
    if raw != "true" or len(rows) != 1 or rows[0].get("name") != "":
        raise ValueError(_INVALID)
    value = _required(rows[0], "stringProp[@name='Argument.value']")
    return (value.text or "").encode("utf-8")


def recover_arguments(node: ET.Element) -> tuple[str | None, bytes | None]:
    """Return (query to append, complete body), including unmarked legacy raw rows.
    Never append '?' for None or reread rows. Before accepting this data, callers must
    regenerate in the declared mode and match the full XML tree: markers are not authentication.
    """
    markers = [prop for prop in node if prop.get("name") in {_QUERY, _FORM}]
    raw = _required(node, _RAW).text
    rows = _required(_required(node, _ARGUMENTS), _ROWS)
    if not markers:
        return None, _legacy_body(rows, raw)
    if len(markers) != 1 or raw != "false" or not 1 <= len(rows) <= _MAX_FIELDS:
        raise ValueError(_INVALID)
    source = _original(markers[0])
    method = _required(node, _METHOD).text
    if markers[0].get("name") == _FORM and method == "POST":
        return None, source
    if method == "GET" and markers[0].get("name") == _QUERY:
        if "?" not in (_required(node, _PATH).text or ""):
            return source.decode("ascii"), None
    raise ValueError(_INVALID)
