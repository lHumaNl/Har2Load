"""Render typed request segments into native environment sampler properties, offline."""

import re
import xml.etree.ElementTree as ET
from itertools import groupby
from typing import cast

from har2load import jmeter
from har2load import jmeter_arguments as arguments
from har2load.domain import JSONValue
from har2load.generation_types import NativeRequest
from har2load.jmeter_environment_services import EnvironmentRejected, ref
from har2load.jmeter_native_runtime import field_name
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_sources import MAX_GENERATED_INTEGER, MIN_GENERATED_INTEGER
from har2load.runtime_types import (
    MAX_RUNTIME_FIELD_BYTES,
    MAX_RUNTIME_VALUE_BYTES,
    RuntimePlan,
    RuntimeRequest,
    RuntimeSlot,
    RuntimeTemplate,
)

_INVALID = "JMETER_ENVIRONMENT_PLAN_INVALID"
_LIMIT = "JMETER_RUNTIME_VALUE_LIMIT"
_UUID_BYTES = len("00000000-0000-0000-0000-000000000000")
# JMeter 5.5 FunctionParser removes escapes before $, comma and backslash. A
# trailing backslash can also swallow a generated reference at a segment boundary.
_META = re.compile(r"\$\{|\\(?:[$,\\]|\Z)")
type _Part = str | RuntimeSlot


def variable(name: str, encoding: str) -> str:
    """Return the producer's bare key; never compile a function as a plain variable reference."""
    if encoding == "text" and name.startswith("__"):
        raise EnvironmentRejected("JMETER_NATIVE_NAME_RESERVED")
    try:
        return field_name(name, encoding)
    except RuntimeRejected:
        raise EnvironmentRejected(_INVALID) from None


def _reference(slot: RuntimeSlot, names: dict[str, str], encoding: str) -> str:
    return ref(variable(names.get(slot.variable_id, ""), encoding))


def _literal(text: str, *, mixed: bool) -> str:
    if jmeter.XML_INVALID.search(text):
        raise EnvironmentRejected("JMETER_XML_CHARACTER_UNSUPPORTED")
    # ReplaceStringWithFunctions retains the original StringProperty when
    # there is no expression. Only mixed properties compile escape sequences.
    if "${" in text or (mixed and _META.search(text)):
        raise EnvironmentRejected("JMETER_METASYNTAX_UNSUPPORTED")
    return text


def _normalized(value: RuntimeTemplate) -> tuple[_Part, ...]:
    # Validate adjacent literal pieces together; no compiler token may straddle them.
    parts: list[_Part] = []
    mixed = any(isinstance(p, RuntimeSlot) for p in value.parts)
    for literals, group in groupby(value.parts, lambda p: isinstance(p, str)):
        if literals:
            parts.append(_literal("".join(cast(str, p) for p in group), mixed=mixed))
        else:
            parts.extend(group)
    return tuple(parts)


def _generated_size(source: dict[str, JSONValue]) -> int:
    if source.get("generator") == "uuid":
        return _UUID_BYTES
    if source.get("generator") == "integer":
        low, high = source.get("minimum"), source.get("maximum")
        if (type(low) is int and type(high) is int
                and MIN_GENERATED_INTEGER <= low <= high <= MAX_GENERATED_INTEGER):
            return max(len(str(low)), len(str(high)))
    if source.get("generator") == "string":
        alphabet, length = source.get("alphabet"), source.get("length")
        if isinstance(alphabet, str) and alphabet.isascii() and type(length) is int and length >= 0:
            return min(length, MAX_RUNTIME_VALUE_BYTES)
    return MAX_RUNTIME_VALUE_BYTES


def _scalar_size(declaration: dict[str, JSONValue]) -> int:
    if declaration.get("value_type") == "boolean":
        return len("false")
    if declaration.get("value_type") == "null":
        return len("null")
    source = declaration.get("source")
    if isinstance(source, dict) and source.get("kind") == "generated":
        return _generated_size(source)
    if isinstance(source, dict) and source.get("kind") == "literal":
        literal = source.get("value")
        if isinstance(literal, str) and declaration.get("value_type") == "string":
            try:
                return min(len(literal.encode("utf-8")), MAX_RUNTIME_VALUE_BYTES)
            except UnicodeEncodeError:
                raise EnvironmentRejected("JMETER_RUNTIME_ENCODING_UNSUPPORTED") from None
    # A recorded example or editable external initial_value is never a runtime maximum.
    return MAX_RUNTIME_VALUE_BYTES


class FieldBounds:
    """Conservative size proof for one validated plan, shared across its native rendering passes."""

    def __init__(self, plan: RuntimePlan | None = None) -> None:
        self._limits: dict[str, int] = {}
        for declaration in plan.variables if plan is not None else ():
            identifier, name = declaration.get("id"), declaration.get("name")
            if not isinstance(identifier, str) or not isinstance(name, str) or not name.isascii():
                raise EnvironmentRejected(_INVALID)
            self._limits[identifier] = max(len("ERROR_" + name), _scalar_size(declaration))

    def size(self, part: _Part) -> int:
        if isinstance(part, str):
            return len(part.encode("utf-8"))
        raw = self._limits.get(part.variable_id, MAX_RUNTIME_VALUE_BYTES)
        if part.encoding == "json":
            # Includes quoted failure markers, even for numeric/boolean/null declarations.
            return 6 * raw + 2
        if part.encoding in {"path", "form"}:
            return 3 * raw  # One %HH per UTF-8 byte under either form codec.
        return raw


_UNKNOWN = FieldBounds()


def template(value: RuntimeTemplate, names: dict[str, str], *,
             bounds: FieldBounds = _UNKNOWN, direct_json: dict[str, str] | None = None) -> str:
    """Serialize a single field (including a header); never substitute model values."""
    parts = _normalized(value)
    if sum(map(bounds.size, parts)) > MAX_RUNTIME_FIELD_BYTES:
        raise EnvironmentRejected(_LIMIT)
    def field(part: _Part) -> str:
        if isinstance(part, str):
            return part
        if part.encoding == "json" and direct_json and part.variable_id in direct_json:
            expression = _reference(part, names, "text")
            return f'"{expression}"' if direct_json[part.variable_id] == "string" else expression
        return _reference(part, names, part.encoding)

    return "".join(map(field, parts))


def _query(value: RuntimeTemplate) -> RuntimeTemplate | None:
    for i, part in enumerate(value.parts):
        if isinstance(part, str) and "?" in part:
            return RuntimeTemplate((part.partition("?")[2], *value.parts[i + 1:]))
    return None


def _fields(value: RuntimeTemplate) -> list[list[_Part]]:
    fields: list[list[_Part]] = [[]]
    for part in _normalized(value):
        if not isinstance(part, str):
            fields[-1].append(part)
            continue
        if len(fields) + part.count("&") > arguments._MAX_FIELDS:
            raise arguments._KeepRaw("raw_limit")
        for i, piece in enumerate(part.split("&")):
            if i:
                fields.append([])
            if piece:
                fields[-1].append(piece)
    return fields


def _row(parts: list[_Part], source: str, pair: tuple[str, str],
         names: dict[str, str]) -> ET.Element:
    if parts == [source]:
        return arguments._row(*pair)
    key = source.partition("=")[0]
    if not (len(parts) == 2 and parts[0] == key + "=" and isinstance(slot := parts[1], RuntimeSlot)
            and slot.encoding == "form"):
        raise arguments._KeepRaw("raw_runtime_template")
    # Native Parameters owns encoding once, including its '*'/'~' convention.
    # Raw fields, in contrast, interpolate the producer's pre-encoded form key.
    return arguments._row(pair[0], _reference(slot, names, "text"))


def _wire_size(parts: list[_Part], pair: tuple[str, str], bounds: FieldBounds) -> int:
    # Explicit editable mode can expand even a literal, e.g. '~' becomes '%7E'.
    last = parts[-1]
    size = bounds.size(last) if isinstance(last, RuntimeSlot) else len(arguments._encode(pair[1]))
    return len(arguments._encode(pair[0])) + 1 + size


def _rows_within_limit(fields: list[list[_Part]], source: bytes, pairs: list[tuple[str, str]],
                       names: dict[str, str], budget: int, bounds: FieldBounds) -> list[ET.Element]:
    size = len(fields) - 1  # Separating ampersands.
    rows = []
    for parts, raw, pair in zip(fields, source.decode("ascii").split("&"), pairs, strict=True):
        rows.append(_row(parts, raw, pair, names))
        size += _wire_size(parts, pair, bounds)
    if size > budget:
        raise arguments._KeepRaw("raw_limit")
    return rows


def _table(request: NativeRequest, relative: RuntimeRequest, names: dict[str, str],
           mode: str, bounds: FieldBounds) -> list[ET.Element]:
    _, source = arguments._source(request)
    pairs = arguments._pairs(source)
    value = _query(relative.url) if request.method == "GET" else relative.body
    if value is None:
        raise EnvironmentRejected(_INVALID)
    fields = _fields(value)
    if len(fields) != len(pairs):
        raise arguments._KeepRaw("raw_runtime_template")
    encoded = "&".join(f"{arguments._encode(k)}={arguments._encode(v)}" for k, v in pairs)
    if mode == "auto" and encoded.encode("ascii") != source:
        raise arguments._KeepRaw("raw_noncanonical")
    budget = MAX_RUNTIME_FIELD_BYTES
    if request.method == "GET":
        budget -= sum(map(bounds.size, relative.url.parts)) - sum(map(bounds.size, value.parts))
    return _rows_within_limit(fields, source, pairs, names, budget, bounds)


def _install_table(prepared: ET.Element, rows: list[ET.Element],
                   budget: arguments.NodeBudget | None) -> None:
    args = arguments._required(prepared, arguments._ARGUMENTS)
    collection = arguments._required(args, arguments._ROWS)
    if budget is not None:
        delta = (sum(1 for row in rows for _ in row.iter())
                 - sum(1 for row in collection for _ in row.iter()))
        if delta > budget.remaining:
            raise arguments._KeepRaw("raw_node_limit")
        budget.remaining -= delta
    collection[:] = rows
    args.set("guiclass", "HTTPArgumentsPanel")
    arguments._required(prepared, arguments._RAW).text = "false"


def _representation(prepared: ET.Element, request: NativeRequest, relative: RuntimeRequest,
                    names: dict[str, str], mode: str, budget: arguments.NodeBudget | None,
                    bounds: FieldBounds) -> str:
    if mode == "raw":
        return "raw_requested"
    try:
        _install_table(prepared, _table(request, relative, names, mode, bounds), budget)
        return "editable"
    except arguments._KeepRaw as reason:
        return str(reason)


def _replace(sampler: ET.Element, prepared: ET.Element, path: str) -> None:
    jmeter._property(prepared, "HTTPSampler.path", path)
    replaced = {prop.get("name") for prop in prepared}
    sampler[:] = [prop for prop in sampler if prop.get("name") not in replaced]
    sampler.extend(prepared)


def render(sampler: ET.Element, request: NativeRequest, relative: RuntimeRequest,
           names: dict[str, str], mode: str, *, budget: arguments.NodeBudget | None = None,
           bounds: FieldBounds = _UNKNOWN, direct_json: dict[str, str] | None = None) -> str:
    """Install path/body/table only. Optional node budget is headroom above the full raw layout."""
    if mode not in {"auto", "editable", "raw"}:
        raise EnvironmentRejected("JMETER_ARGUMENT_MODE_INVALID")
    path = template(relative.url, names, bounds=bounds)
    if request.id != relative.id or not path.startswith("/"):
        raise EnvironmentRejected(_INVALID)
    body = (template(relative.body, names, bounds=bounds, direct_json=direct_json)
            if relative.body is not None else None)
    if (request.body is None) != (body is None):
        raise EnvironmentRejected(_INVALID)
    prepared = ET.Element("HTTPSamplerProxy")
    jmeter._body(prepared, None if body is None else body.encode("utf-8"))
    representation = _representation(prepared, request, relative, names, mode, budget, bounds)
    if representation == "editable" and request.method == "GET":
        path = path.partition("?")[0]
    _replace(sampler, prepared, path)
    return representation
