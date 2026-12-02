"""Synthetic structural tests. No JMeter, HTTP, or captured traffic."""

import base64
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load.generation_types import NativeRequest
from har2load.jmeter_arguments import apply_arguments, recover_arguments

_ORIGIN = "https://example.invalid"
_BASE = _ORIGIN + "/a%2Fb"
_FORM = "application/x-www-form-urlencoded"
_ROWS = "./elementProp/collectionProp/elementProp"
_ORIGINAL = "Har2Load.original_query_b64_v1"


def _get(query: str) -> NativeRequest:
    return NativeRequest("r1", "g1", "GET", _BASE + "?" + query)


def _post(body: bytes, media_type: str = _FORM) -> NativeRequest:
    return NativeRequest("r1", "g1", "POST", _BASE + "?url=x%20y&url=",
                         (("content-type", media_type),), body)


def _raw(request: NativeRequest) -> ET.Element:
    sampler = ET.Element("HTTPSamplerProxy")
    jmeter._body(sampler, request.body)
    jmeter._address(sampler, request)
    return sampler


def _property(node: ET.Element, name: str) -> str:
    value = node.find(f"*[@name='{name}']")
    assert value is not None
    return value.text or ""


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_auto_encodes_utf8_once_and_keeps_order_and_empty_values(method: str) -> None:
    source = "a=one+two&a=&n%26=%3D%2B%2F&caf%C3%A9=%F0%9F%8C%8D&sign=*.%7E-_"
    request = _get(source) if method == "GET" else _post(source.encode())
    node = _raw(request)
    assert apply_arguments(node, request, mode="auto") == "editable"
    parsed = ET.fromstring(ET.tostring(node))
    rows = parsed.findall(_ROWS)
    assert [(_property(r, "Argument.name"), _property(r, "Argument.value")) for r in rows] == [
        ("a", "one two"), ("a", ""), ("n&", "=+/"), ("café", "🌍"), ("sign", "*.~-_")]
    assert all(r.attrib == {"name": _property(r, "Argument.name"), "elementType": "HTTPArgument"}
               and _property(r, "HTTPArgument.always_encode") == "true"
               and _property(r, "HTTPArgument.use_equals") == "true"
               and _property(r, "Argument.metadata") == "=" for r in rows)
    assert _property(parsed, "HTTPSampler.postBodyRaw") == "false"
    assert _property(parsed, "HTTPSampler.path") == (
        "/a%2Fb" if method == "GET" else "/a%2Fb?url=x%20y&url=")
    assert recover_arguments(parsed) == ((source, None) if method == "GET" else
                                         (None, source.encode()))


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_noncanonical_mode_selection_and_reversible_private_data(method: str) -> None:
    source = "signature=a%20b&signature=%7e&letter=%41&v=%2f"
    request = _get(source) if method == "GET" else _post(source.encode())
    node = _raw(request)
    before = ET.tostring(node)
    assert apply_arguments(node, request, mode="auto") == "raw_noncanonical"
    assert ET.tostring(node) == before
    assert apply_arguments(node, request, mode="editable") == "editable"
    assert [_property(row, "Argument.value") for row in node.findall(_ROWS)] == [
        "a b", "~", "A", "/"]
    query, body = recover_arguments(node)
    url = _ORIGIN + _property(node, "HTTPSampler.path")
    recovered = replace(request, url=url if query is None else url + "?" + query, body=body)
    assert recovered == request
    regenerated = _raw(recovered)
    assert apply_arguments(regenerated, recovered, mode="editable") == "editable"
    assert ET.tostring(regenerated) == ET.tostring(node)


@pytest.mark.parametrize("mode", ["auto", "editable"])
@pytest.mark.parametrize("query", [
    "", "flag", "=x", "a=1&", "&a=b", "a=1&&b=c", "a=b;c=x", "a=b=c", "+=blank",
    "x=%", "x=%0", "x=%GG", "x=%FF", "x=%C0%AF", "x=%ED%A0%80", "x=%EF%BF%BE",
    "x=%00", "x=%0A", "x=%7F", "x=%C2%85", "x=%24%7Bfoo%7D", "%24%7Bfoo%7D=x",
    "x=%5C%5C", "x=%2520", "x=${literal}", "x=raw space", "x=é", "x=%E2%80%AE",
])
def test_ambiguous_malformed_or_unsafe_query_never_modifies_tree(query: str, mode: str) -> None:
    request = _get(query)
    node = _raw(request)
    before = ET.tostring(node)
    assert apply_arguments(node, request, mode=mode).startswith("raw_")
    assert ET.tostring(node) == before
    assert recover_arguments(node) == (None, None)


@pytest.mark.parametrize("request_data", [
    replace(_get("a=b"), body=b"raw"), replace(_get("a=b"), body=b""),
    replace(_get("a=b"), method="HEAD"), replace(_get("a=b"), url=_BASE),
    replace(_post(b"a=b"), body=None), _post(b""), _post(b'{"a":"b"}', "application/json"),
    _post(b"a=b", "multipart/form-data; boundary=a"), _post(b"a=b", _FORM + "; charset=latin-1"),
    _post(b"a=b", _FORM + "; charset=UTF-8; charset=UTF-8"), _post(b"x=%FF"),
    replace(_post(b"a=b"), method="PUT"), _post("x=é".encode()),
    replace(_post(b"a=b"), headers=(("Content-Type", _FORM), ("content-type", _FORM))),
    replace(_post(b"a=b"), headers=(("Content-Type", _FORM), ("Content-Encoding", "gzip, br"))),
])
def test_not_an_ordinary_utf8_form_or_bodyless_get(request_data: NativeRequest) -> None:
    node = _raw(request_data)
    before = ET.tostring(node)
    assert apply_arguments(node, request_data, mode="editable").startswith("raw_")
    assert ET.tostring(node) == before
    assert recover_arguments(node) == (None, request_data.body)


def test_explicit_utf8_media_type_and_explicit_raw_mode() -> None:
    request = _post(b"a=1", 'Application/X-WWW-Form-Urlencoded ; Charset = "UTF-8"')
    node = _raw(request)
    before = ET.tostring(node)
    assert apply_arguments(node, request, mode="raw") == "raw_requested"
    assert ET.tostring(node) == before
    assert recover_arguments(node) == (None, b"a=1")
    assert apply_arguments(node, request, mode="auto") == "editable"
    assert recover_arguments(node) == (None, b"a=1")


@pytest.mark.parametrize(("source", "expected"), [
    ("x=" + "a" * 65534, "editable"), ("x=" + "a" * 65535, "raw_limit"),
    ("&".join(["x="] * 128), "editable"), ("&".join(["x="] * 129), "raw_limit"),
], ids=["byte-boundary", "byte-overflow", "field-boundary", "field-overflow"])
def test_input_limits(source: str, expected: str) -> None:
    request = _get(source)
    node = _raw(request)
    assert apply_arguments(node, request, mode="auto") == expected


@pytest.mark.parametrize("marker_text", [
    "${not_data}", "!!!!", "////", "wyg=", "eD0= ", "eD1=", base64.b64encode(b"x=%FF").decode(),
    base64.b64encode(b"x=%24%7Bcode%7D").decode(), "A" * 90000,
], ids=["expression", "alphabet", "binary", "utf8", "trailing", "padding-bits", "bad-field",
        "unsafe-field", "limit"])
def test_inverse_rejects_malformed_metadata(marker_text: str) -> None:
    request = _get("x=")
    node = _raw(request)
    assert apply_arguments(node, request, mode="auto") == "editable"
    marker = node.find(f"*[@name='{_ORIGINAL}']")
    assert marker is not None
    marker.text = marker_text
    with pytest.raises(ValueError, match="^JMETER_ARGUMENTS_INVALID$"):
        recover_arguments(node)


@pytest.mark.parametrize("mutation", ["duplicate", "absent", "path", "method", "raw", "nested"])
def test_inverse_rejects_ambiguous_sources(mutation: str) -> None:
    request = _get("x=")
    node = _raw(request)
    apply_arguments(node, request, mode="auto")
    marker = node.find(f"*[@name='{_ORIGINAL}']")
    assert marker is not None
    if mutation == "duplicate":
        node.append(deepcopy(marker))
    elif mutation == "absent":
        node.remove(marker)
    elif mutation == "nested":
        ET.SubElement(marker, "stringProp")
    else:
        key, value = {"path": ("path", "/a?b"), "method": ("method", "POST"),
                      "raw": ("postBodyRaw", "true")}[mutation]
        prop = node.find(f"*[@name='HTTPSampler.{key}']")
        assert prop is not None
        prop.text = value
    with pytest.raises(ValueError, match="^JMETER_ARGUMENTS_INVALID$"):
        recover_arguments(node)


def test_invalid_mode_is_not_a_silent_fallback() -> None:
    request = _get("x=")
    node = _raw(request)
    before = ET.tostring(node)
    with pytest.raises(ValueError, match="^JMETER_ARGUMENT_MODE_INVALID$"):
        apply_arguments(node, request, mode="unknown")
    assert ET.tostring(node) == before
