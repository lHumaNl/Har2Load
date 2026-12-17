"""Synthetic structural checks; no JMeter execution or capture input."""

import xml.etree.ElementTree as ET

import pytest

from har2load import jmeter
from har2load import jmeter_native_fields as fields
from har2load.domain import JSONValue
from har2load.generation_types import NativeRequest
from har2load.jmeter_arguments import NodeBudget
from har2load.jmeter_environment_services import EnvironmentRejected
from har2load.runtime_types import (
    MAX_RUNTIME_FIELD_BYTES,
    MAX_RUNTIME_VALUE_BYTES,
    RuntimePlan,
    RuntimeRequest,
    RuntimeSlot,
)
from har2load.runtime_types import RuntimeTemplate as T

_FORM = (("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8"),)
_ORIGIN = "https://example.invalid"
_NAMES = {"v": "Token"}
_PATH = RuntimeSlot("b1", "v", "path")
_VALUE = RuntimeSlot("b2", "v", "form")
_TEXT = RuntimeSlot("b3", "v", "text")
_JSON = RuntimeSlot("b4", "v", "json")
_ENCODING_ERROR = "^JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED$"


def _render(request: NativeRequest, url: T, body: T | None, mode: str,
            budget: NodeBudget | None = None) -> tuple[ET.Element, str]:
    node = jmeter._sampler(ET.Element("hashTree"), request, "example")
    result = fields.render(node, request, RuntimeRequest(request.id, url, (), body), _NAMES, mode,
                           budget=budget)
    return ET.fromstring(jmeter._serialize(node)), result


def _prop(node: ET.Element, name: str) -> str:
    props = node.findall(f"*[@name='{name}']")
    assert len(props) == 1
    return props[0].text or ""


def _rows(node: ET.Element) -> list[tuple[str, str, str]]:
    entries = node.findall("elementProp[@name='HTTPsampler.Arguments']/collectionProp/elementProp")
    return [(_prop(e, "Argument.name"), _prop(e, "Argument.value"),
             _prop(e, "HTTPArgument.always_encode")) for e in entries]


@pytest.mark.parametrize("mode", ["auto", "editable"])
def test_get_tables_use_only_typed_slots_and_keep_duplicate_order(mode: str) -> None:
    # Native canonical '*%7E' is not the raw form codec's '%2A~'.
    query = "n%26=secret&n%26=*%7E&tail="
    req = NativeRequest("read", "g", "GET", _ORIGIN + "/api/old?" + query)
    url = T(("/api/old?n%26=", _VALUE, "&n%26=*%7E&tail="))
    node, result = _render(req, url, None, mode)
    assert result == "editable"
    assert _prop(node, "HTTPSampler.path") == "/api/old"
    assert _prop(node, "HTTPSampler.postBodyRaw") == "false"
    assert _rows(node) == [("n&", "${Token}", "true"), ("n&", "*~", "true"), ("tail", "", "true")]
    assert b"secret" not in ET.tostring(node)


@pytest.mark.parametrize("mode", ["auto", "editable"])
def test_post_keeps_query_in_path_and_does_not_double_encode_form(mode: str) -> None:
    req = NativeRequest("write", "g", "POST", _ORIGIN + "/a?k=old", _FORM, b"key=old&key=a+b")
    url = T(("/a?k=old",))
    body = T(("key=", _VALUE, "&key=a+b"))
    node, selected = _render(req, url, body, mode)
    assert selected == "editable"
    assert _prop(node, "HTTPSampler.path") == "/a?k=old"
    assert _rows(node) == [("key", "${Token}", "true"), ("key", "a b", "true")]
    assert _prop(node, "HTTPSampler.postBodyRaw") == "false"


@pytest.mark.parametrize("mode", ["auto", "editable", "raw"])
def test_native_post_url_and_path_slots_are_not_body_arguments(mode: str) -> None:
    req = NativeRequest("r", "g", "POST", _ORIGIN + "/api/id?a=1&a=old&b=%2F",
                        (("Content-Type", "text/plain"),), b"ok")
    node, _ = _render(req, T(("/api/", _PATH, "?a=1&a=", _VALUE, "&b=%2F")), T(("ok",)), mode)
    encoded = "${__urlencode(${Token})}"
    assert _prop(node, "HTTPSampler.path") == f"/api/{encoded}?a=1&a={encoded}&b=%2F"
    assert _rows(node) == [("", "ok", "false")]


@pytest.mark.parametrize("url", [
    T(("/pre", _PATH)), T(("/a/", _PATH, "suffix")), T(("/a?x=", _PATH)),
    T(("/a?x=prefix", _VALUE)), T(("/a?x=", _VALUE, "tail")),
    T(("/", _VALUE)), T(("/a?x=", _TEXT)),
])
def test_reject_misplaced_url_slots(url: T) -> None:
    req = NativeRequest("r", "g", "POST", _ORIGIN + "/a/b?x=1", _FORM, b"")
    with pytest.raises(EnvironmentRejected, match=_ENCODING_ERROR):
        _render(req, url, T(("",)), "auto")


@pytest.mark.parametrize("mode", ["raw", "auto", "editable"])
def test_noncanonical_bound_query_requires_native_parameter_encoding(mode: str) -> None:
    req = NativeRequest("r", "g", "GET", _ORIGIN + "/p?x=%20&x=old")
    if mode != "editable":
        with pytest.raises(EnvironmentRejected, match=_ENCODING_ERROR):
            _render(req, T(("/p?x=%20&x=", _VALUE)), None, mode)
        return
    node, selected = _render(req, T(("/p?x=%20&x=", _VALUE)), None, mode)
    assert selected == "editable"
    assert _rows(node) == [("x", " ", "true"), ("x", "${Token}", "true")]


def test_static_form_in_runtime_plan_gets_native_rows() -> None:
    req = NativeRequest("r", "g", "POST", _ORIGIN + "/?", _FORM, b"x=a+b&x=")
    node, result = _render(req, T(("/?",)), T(("x=a+b&x=",)), "auto")
    assert result == "editable"
    assert _prop(node, "HTTPSampler.path") == "/?"
    assert _rows(node) == [("x", "a b", "true"), ("x", "", "true")]


@pytest.mark.parametrize(("content_type", "body", "expected"), [
    ("text/plain", T(("one\r\n<&>", _TEXT, r"\n")), "one\r\n<&>${Token}\\n"),
    ("text/plain", T(("",)), ""),
])
def test_raw_body_kind_crlf_xml_roundtrip(content_type: str, body: T, expected: str) -> None:
    req = NativeRequest("r", "g", "POST", _ORIGIN + "/p", (("Content-Type", content_type),), b"x")
    node, result = _render(req, T(("/p",)), body, "auto")
    assert result == "raw_media_type"
    assert _rows(node) == [("", expected, "false")]
    assert _prop(node, "HTTPSampler.postBodyRaw") == "true"


def test_encoded_expression_is_not_decoded_into_an_executable_property() -> None:
    path = "/p?a=%24%7B__time%7D"
    req = NativeRequest("r", "g", "GET", _ORIGIN + path)
    node, result = _render(req, T((path,)), None, "editable")
    assert result == "raw_unsafe" and not _rows(node)
    assert _prop(node, "HTTPSampler.path") == path


@pytest.mark.parametrize("value", [
    T(("$", "{__time}")), T(("text\\", _TEXT)), T((r"\$", _TEXT)), T((_TEXT, r"\\")),
    T((_TEXT, r"\,")),
])
def test_captured_expression_and_escape_rejections_are_value_free(value: T) -> None:
    with pytest.raises(EnvironmentRejected, match="^JMETER_METASYNTAX_UNSUPPORTED$"):
        fields.template(value, _NAMES)


@pytest.mark.parametrize("text", ["\x00", "\ud800", "\ufffe"])
def test_invalid_xml_is_never_serialized(text: str) -> None:
    with pytest.raises(EnvironmentRejected, match="^JMETER_XML_CHARACTER_UNSUPPORTED$"):
        fields.template(T((text,)), _NAMES)


def test_partial_text_binding_in_form_remains_raw_not_a_replaced_whole_value() -> None:
    req = NativeRequest("r", "g", "POST", _ORIGIN + "/p", _FORM, b"x=first-last")
    node, result = _render(req, T(("/p",)), T(("x=first-", _TEXT)), "editable")
    assert result == "raw_runtime_template"
    assert _rows(node) == [("", "x=first-${Token}", "false")]


def test_direct_json_measures_raw_scalar_plus_quotes_at_the_exact_field_limit() -> None:
    req = NativeRequest("r", "g", "POST", _ORIGIN + "/p",
                        (("Content-Type", "application/json"),), b"[]")
    node = jmeter._sampler(ET.Element("hashTree"), req, "test")
    # Three unknown scalars are within budget without a fictional JSON escape expansion.
    prefix, suffix = '["', '",'
    punctuation = len(prefix + suffix + ",,]")
    padding = "a" * (MAX_RUNTIME_FIELD_BYTES - punctuation - 3 * (MAX_RUNTIME_VALUE_BYTES + 2))
    rest = (_JSON, ",", _JSON, ",", _JSON, "]")
    exact = RuntimeRequest("r", T(("/p",)), (), T((prefix + padding + suffix, *rest)))
    assert fields.render(node, req, exact, _NAMES, "raw", direct_json={"v": "string"}) == (
        "raw_requested")
    assert _rows(node) == [("", f'["{padding}","${{Token}}","${{Token}}","${{Token}}"]', "false")]
    before = ET.tostring(node)
    over = RuntimeRequest("r", T(("/p",)), (), T((prefix + padding + "b" + suffix, *rest)))
    with pytest.raises(EnvironmentRejected, match="^JMETER_RUNTIME_VALUE_LIMIT$"):
        fields.render(node, req, over, _NAMES, "raw", direct_json={"v": "string"})
    assert ET.tostring(node) == before
    with pytest.raises(EnvironmentRejected, match="^JMETER_RUNTIME_VALUE_LIMIT$"):
        fields.template(T(("é" * (MAX_RUNTIME_FIELD_BYTES // 2 + 1),)), {})


def test_normalization_cannot_expand_a_get_past_the_field_budget() -> None:
    query = "x=~"
    path = "/" * (MAX_RUNTIME_FIELD_BYTES - len("?" + query)) + "?" + query
    req = NativeRequest("r", "g", "GET", _ORIGIN + path)
    node, result = _render(req, T((path,)), None, "editable")
    assert result == "raw_limit"
    assert _prop(node, "HTTPSampler.path") == path
    assert not _rows(node)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_node_limit_blocks_unencodable_raw_fallback_and_accepts_exact_table(method: str) -> None:
    get = method == "GET"
    source = "a=old&a=end"
    value = T(("a=", _VALUE, "&a=end"))
    relative = T(("/p?a=", _VALUE, "&a=end")) if get else T(("/p?q=1",))
    req = NativeRequest("r", "g", method, _ORIGIN + ("/p?" + source if get else "/p?q=1"),
                        () if get else _FORM, None if get else source.encode())
    body = None if get else value
    table, _ = _render(req, relative, body, "auto")
    # Headroom is relative to the raw HTTP Arguments rows (zero for GET, one for POST).
    entries = table.findall(".//elementProp[@elementType='HTTPArgument']")
    delta = sum(len(list(e.iter())) for e in entries) - (0 if get else len(list(entries[0].iter())))
    short = NodeBudget(delta - 1)
    with pytest.raises(EnvironmentRejected, match="^JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED$"):
        _render(req, relative, body, "auto", short)
    assert short.remaining == delta - 1
    exact = NodeBudget(delta)
    complete, result = _render(req, relative, body, "auto", exact)
    assert result == "editable" and exact.remaining == 0
    assert ET.tostring(complete) == ET.tostring(table)


@pytest.mark.parametrize("encoding", ["json", "header", "path", "form"])
def test_raw_reference_cannot_fabricate_derived_values(encoding: str) -> None:
    with pytest.raises(EnvironmentRejected, match="^JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED$"):
        fields.template(T((RuntimeSlot("binding", "v", encoding),)), _NAMES)


@pytest.mark.parametrize(("name", "encoding", "code"), [
    ("x}secret", "text", "JMETER_ENVIRONMENT_PLAN_INVALID"),
    ("__time", "text", "JMETER_NATIVE_NAME_RESERVED"),
    ("Token", "secret", "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED"),
])
def test_reject_unsafe_reference_or_unknown_codec(name: str, encoding: str, code: str) -> None:
    with pytest.raises(EnvironmentRejected, match=f"^{code}$"):
        fields.variable(name, encoding)


def test_unknown_variable_and_absolute_url_do_not_publish() -> None:
    req = NativeRequest("r", "g", "GET", _ORIGIN + "/")
    with pytest.raises(EnvironmentRejected, match="^JMETER_ENVIRONMENT_PLAN_INVALID$"):
        _render(req, T((_ORIGIN + "/",)), None, "auto")
    with pytest.raises(EnvironmentRejected, match="^JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED$"):
        _render(req, T(("/", RuntimeSlot("b", "unknown", "path"))), None, "auto")


def _bounds(source: dict[str, JSONValue], value_type: str = "string",
            name: str = "Token") -> fields.FieldBounds:
    record: dict[str, JSONValue] = {"id": "v", "name": name, "value_type": value_type,
                                    "source": source}
    return fields.FieldBounds(RuntimePlan((record,), (), ()))


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("mode", ["auto", "editable"])
def test_short_literal_fits_but_editable_initial_value_proves_no_bound(
    method: str, mode: str,
) -> None:
    count = 8
    data = "&".join(["v=old"] * count)
    req = NativeRequest("r", "g", method, _ORIGIN + ("/?" + data if method == "GET" else "/"),
                        _FORM, data.encode() if method == "POST" else None)
    pieces = tuple(p for i in range(count) for p in
                   (("&" if i else "") + "v=", RuntimeSlot(str(i), "v", "form")))
    url = T(("/?", *pieces)) if method == "GET" else T(("/",))
    relative = RuntimeRequest("r", url, (), T(pieces) if method == "POST" else None)
    sampler = jmeter._sampler(ET.Element("hashTree"), req, "test")
    small = _bounds({"kind": "literal", "value": "visible"})
    assert fields.render(sampler, req, relative, _NAMES, mode, bounds=small) == "editable"
    assert _rows(sampler) == [("v", "${Token}", "true")] * count
    external = _bounds({"kind": "external", "key": "input", "initial_value": "x"})
    reason = _ENCODING_ERROR if method == "GET" else "^JMETER_RUNTIME_VALUE_LIMIT$"
    before = ET.tostring(sampler)
    with pytest.raises(EnvironmentRejected, match=reason):
        fields.render(sampler, req, relative, _NAMES, mode, bounds=external)
    assert ET.tostring(sampler) == before


@pytest.mark.parametrize(("source", "kind", "raw"), [
    ({"kind": "literal", "value": "🌍" * 10 + "\n"}, "string", 41),
    ({"kind": "external", "key": "input"}, "boolean", len("ERROR_Token")),
    ({"kind": "extracted"}, "null", len("ERROR_Token")),
    ({"kind": "literal", "value": "a"}, "string", len("ERROR_Token")),
])
def test_proven_scalar_bounds_cover_markers_direct_json_quotes_and_percent_expansion(
    source: dict[str, JSONValue], kind: str, raw: int,
) -> None:
    bounds = _bounds(source, kind)
    assert bounds.size(_TEXT) == raw
    assert bounds.size(_JSON) == raw + 2
    assert bounds.size(_VALUE) == bounds.size(_PATH) == 3 * raw
