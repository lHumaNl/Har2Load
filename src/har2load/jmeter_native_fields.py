"""Render typed request segments into native environment sampler properties, offline."""

import re
import xml.etree.ElementTree as ET
from itertools import groupby
from typing import cast
from urllib.parse import unquote, urlsplit

from har2load import jmeter
from har2load import jmeter_arguments as arguments
from har2load.domain import JSONValue
from har2load.generation_types import NativeRequest
from har2load.jmeter_environment_services import EnvironmentRejected, ref
from har2load.jmeter_native_runtime import ENCODING_UNSUPPORTED, field_name, path_token
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_sources import initial_values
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
# JMeter 5.5 FunctionParser removes escapes before $, comma and backslash. A
# trailing backslash can also swallow a generated reference at a segment boundary.
_META = re.compile(r"\$\{|\\(?:[$,\\]|\Z)")
type _Part = str | RuntimeSlot


class UnsupportedBinding(EnvironmentRejected):
    def __init__(self, slot: RuntimeSlot) -> None:
        super().__init__(ENCODING_UNSUPPORTED)
        self.entity_id = slot.binding_id


def variable(name: str, encoding: str) -> str:
    """Return the producer's bare key; never compile a function as a plain variable reference."""
    try:
        return field_name(name, encoding)
    except RuntimeRejected as error:
        raise EnvironmentRejected(str(error)) from None


def _reference(slot: RuntimeSlot, names: dict[str, str], encoding: str) -> str:
    if encoding != "text":
        raise UnsupportedBinding(slot)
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
    nested = any(isinstance(p, RuntimeSlot) and p.encoding == "inner_json" for p in value.parts)
    for literals, group in groupby(value.parts, lambda p: isinstance(p, str)):
        if literals:
            literal = _literal("".join(cast(str, p) for p in group), mixed=mixed and not nested)
            if nested:
                # Preserve the recorded slashes when FunctionParser compiles mixed properties.
                # A single backslash before a quote is already literal.
                literal = _META.sub(lambda m: m[0].replace("\\", "\\\\"), literal)
            parts.append(literal)
        else:
            parts.extend(group)
    return tuple(parts)


def _scalar_size(declaration: dict[str, JSONValue]) -> int:
    if declaration.get("value_type") == "boolean":
        return len("false")
    if declaration.get("value_type") == "null":
        return len("null")
    source = declaration.get("source")
    if isinstance(source, dict) and source.get("kind") == "literal":
        literal = source.get("value")
        if isinstance(literal, str) and declaration.get("value_type") == "string":
            try:
                return len(literal.encode("utf-8"))
            except UnicodeEncodeError:
                raise EnvironmentRejected("JMETER_RUNTIME_ENCODING_UNSUPPORTED") from None
    # A recorded example or editable external initial_value is never a runtime maximum.
    return MAX_RUNTIME_VALUE_BYTES


class FieldBounds:
    """Conservative size proof for one validated plan, shared across its native rendering passes."""

    def __init__(self, plan: RuntimePlan | None = None) -> None:
        self._limits: dict[str, int] = {}
        self.unsafe_path_ids: set[str] = set()
        if plan is None:
            return
        supplied = initial_values(plan)
        for declaration in plan.variables:
            identifier, name = declaration.get("id"), declaration.get("name")
            if not isinstance(identifier, str) or not isinstance(name, str) or not name.isascii():
                raise EnvironmentRejected(_INVALID)
            self._limits[identifier] = max(len("ERROR_" + name), _scalar_size(declaration))
            source = declaration.get("source")
            if isinstance(source, dict):
                initial = (supplied.get(cast(str, source["key"])) if source["kind"] == "external"
                           else source.get("value"))
                if isinstance(initial, str) and not path_token(initial):
                    self.unsafe_path_ids.add(identifier)

    def size(self, part: _Part) -> int:
        if isinstance(part, str):
            return len(part.encode("utf-8"))
        raw = self._limits.get(part.variable_id, MAX_RUNTIME_VALUE_BYTES)
        if part.encoding == "inner_json":
            return raw + 4
        if part.encoding == "json":
            # Native substitution does not JSON-escape. Strings use surrounding literal
            # quotes; for numbers the extractor's failure default includes those quotes.
            return raw + len('""')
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
        if (part.encoding in ("json", "inner_json") and direct_json
                and part.variable_id in direct_json):
            expression = _reference(part, names, "text")
            quote = r'\"' if part.encoding == "inner_json" else '"'
            return (quote + expression + quote if direct_json[part.variable_id] == "string"
                    else expression)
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
    # There is no raw fallback for a slot that needs this encoding.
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


def _encoded_slot(slot: RuntimeSlot, names: dict[str, str], before: str, after: str,
                  query: bool, method: str) -> str:
    if query:
        # A query value is not a body argument. Leave unbound query bytes intact.
        field = before.rsplit("&", 1)[-1]
        if (method != "POST" or slot.encoding != "form" or not field.endswith("=")
                or field.count("=") != 1 or len(field) == 1 or after and not after.startswith("&")):
            raise UnsupportedBinding(slot)
    elif (slot.encoding != "path" or not before.endswith("/")
          or after and not after.startswith(("/", "?"))):
        raise UnsupportedBinding(slot)
    if slot.variable_id not in names:
        raise UnsupportedBinding(slot)
    reference = _reference(slot, names, "text")
    return reference if slot.unreserved else "${__urlencode(" + reference + ")}"


def _sampler_path(request: NativeRequest, url: RuntimeTemplate, names: dict[str, str],
                  bounds: FieldBounds, *, omit_query: bool) -> str:
    parts = _normalized(url)
    emitted: list[str] = []
    query = False
    before = ""
    size = index = 0
    segments = urlsplit(request.url).path.split("/")
    for i, part in enumerate(parts):
        if isinstance(part, str):
            prefix, sep, suffix = part.partition("?") if not query else (part, "", "")
            if not query:
                index += prefix.count("/")
            if omit_query and sep:
                emitted.append(prefix)
                size += bounds.size(prefix)
                break
            query = query or bool(sep)
            before = suffix if sep else prefix
            emitted.append(part)
        else:
            after = parts[i + 1] if i + 1 < len(parts) else ""
            if not isinstance(after, str):
                raise UnsupportedBinding(part)
            if not query:
                try:
                    token = unquote(segments[index], errors="strict")
                except (IndexError, UnicodeError):
                    raise UnsupportedBinding(part) from None
                if not path_token(token) or part.variable_id in bounds.unsafe_path_ids:
                    raise UnsupportedBinding(part)
            emitted.append(_encoded_slot(part, names, before, after, query, request.method))
        size += bounds.size(part)
    if size > MAX_RUNTIME_FIELD_BYTES:
        raise EnvironmentRejected(_LIMIT)
    path = "".join(emitted)
    if not path.startswith("/"):
        raise EnvironmentRejected(_INVALID)
    return path


def render(sampler: ET.Element, request: NativeRequest, relative: RuntimeRequest,
           names: dict[str, str], mode: str, *, budget: arguments.NodeBudget | None = None,
           bounds: FieldBounds = _UNKNOWN, direct_json: dict[str, str] | None = None) -> str:
    """Install path/body/table only. Optional node budget is headroom above the full raw layout."""
    if mode not in {"auto", "editable", "raw"}:
        raise EnvironmentRejected("JMETER_ARGUMENT_MODE_INVALID")
    if request.id != relative.id or (request.body is None) != (relative.body is None):
        raise EnvironmentRejected(_INVALID)
    prepared = ET.Element("HTTPSamplerProxy")
    # Reserve the raw layout's exact node count, without rendering a raw form substitution.
    jmeter._body(prepared, None if relative.body is None else b"")
    representation = _representation(prepared, request, relative, names, mode, budget, bounds)
    editable = representation == "editable"
    path = _sampler_path(request, relative.url, names, bounds,
                         omit_query=editable and request.method == "GET")
    if not editable and relative.body is not None:
        body = template(relative.body, names, bounds=bounds, direct_json=direct_json)
        arguments._required(prepared, ".//stringProp[@name='Argument.value']").text = body
    _replace(sampler, prepared, path)
    return representation
