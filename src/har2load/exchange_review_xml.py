"""Strict, value-free checks for sampler identities, properties and native locators."""

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from har2load import jmeter
from har2load.domain import Har2LoadError, JSONValue
from har2load.jmeter_presentation import EXCHANGE_PROPERTY, PLAN_NAME
from har2load.jmeter_udv_groups import BASE, TARGET

type _Row = dict[str, JSONValue]
_SAMPLER = "HTTPSamplerProxy"
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_ARGUMENTS = frozenset({
    "editable", "raw_requested", "raw_not_applicable", "raw_no_parameters", "raw_limit",
    "raw_encoding", "raw_syntax", "raw_unsafe", "raw_node_limit", "raw_noncanonical",
    "raw_media_type", "raw_runtime_template",
})


def _invalid() -> Har2LoadError:
    return Har2LoadError("REVIEW_EXCHANGE_MISMATCH",
                         "Capture, declarations, request maps and samplers do not agree.", 3)


def _require(valid: bool) -> None:
    if not valid:
        raise _invalid()


def _obj(value: JSONValue) -> _Row:
    _require(isinstance(value, dict))
    return cast(_Row, value)


def _texts(value: JSONValue) -> list[str]:
    _require(isinstance(value, list) and all(isinstance(item, str) for item in value))
    return cast(list[str], value)


def _objects(value: JSONValue) -> Iterator[_Row]:
    _require(isinstance(value, list))
    yield from map(_obj, cast(list[JSONValue], value))


def _text(value: JSONValue) -> str:
    _require(isinstance(value, str))
    return cast(str, value)


def _id(value: JSONValue) -> str:
    text = _text(value)
    _require(_ID.fullmatch(text) is not None)
    return text


def _one(node: ET.Element, name: str, tag: str) -> ET.Element:
    matches = node.findall(f"*[@name='{name}']")
    _require(len(matches) == 1 and matches[0].tag == tag)
    return matches[0]


def _prop(node: ET.Element, name: str, tag: str = "stringProp") -> str:
    child = _one(node, name, tag)
    _require(not len(child))
    return child.text or ""


@dataclass(frozen=True)
class _Sampler:
    element: ET.Element
    children: ET.Element
    path: tuple[str, ...]


def _walk(tree: ET.Element, path: tuple[str, ...]) -> Iterator[_Sampler]:
    _require(tree.tag == "hashTree" and len(tree) % 2 == 0)
    for i in range(0, len(tree), 2):
        element, children = tree[i], tree[i + 1]
        name = element.get("testname")
        _require(isinstance(name, str) and element.get("testclass") == element.tag)
        current = (*path, cast(str, name))
        if element.tag == _SAMPLER:
            _require(element.get("enabled") == "true")
            yield _Sampler(element, children, current)
        yield from _walk(children, current)


def _samplers(root: ET.Element) -> list[_Sampler]:
    _require(root.tag == "jmeterTestPlan" and len(root) == 1 and len(root[0]) == 2)
    _require(root[0][0].tag == "TestPlan" and root[0][0].get("testname") == PLAN_NAME)
    branch = root[0][1]
    for label in (BASE, TARGET):
        _require(len(branch.findall(f"Arguments[@testname='UDV {label}']")) == 1)
    _require(len(branch.findall("CacheManager")) == 1)
    result = list(_walk(root[0], ()))
    # A sampler smuggled inside a property or an identity attached to a non-sampler
    # is not a second representation of the same exchange.
    _require(len(result) == sum(1 for _ in root.iter(_SAMPLER)))
    markers = sum(n.get("name") == EXCHANGE_PROPERTY for n in root.iter("stringProp"))
    _require(len(result) == markers)
    return result


def _request_maps(report: _Row) -> list[_Row]:
    target = _obj(_obj(report.get("targets")).get("jmeter"))
    _require(target.get("status") == "generated" and target.get("host_layout") == "grouped_udv"
             and target.get("sampler_field_policy") == "native_editable_v1")
    generation = _obj(report.get("generation"))
    digest = _text(_obj(generation.get("native_artifact_digests")).get(jmeter.ARTIFACT))
    _require(re.fullmatch(r"[a-f0-9]{64}", digest) is not None)
    maps = [m for m in _objects(report.get("source_map"))
            if m.get("kind") == "request" and m.get("target") == "jmeter"]
    _require(all(m.get("artifact") == jmeter.ARTIFACT and m.get("artifact_sha256") == digest
                 and m.get("status") == "generated" for m in maps))
    return maps


def _representation(identifier: str, sampler: _Sampler, mapping: _Row) -> str:
    loc = _obj(mapping.get("locator"))
    _require(mapping.get("entity_id") == loc.get("request_exchange_id") == identifier)
    _require(loc.get("element_type") == _SAMPLER
             and loc.get("component_path") == list(sampler.path))
    loop = loc.get("row_loop", loc.get("polling_loop"))
    template = _text(_obj(loop)["template_exchange_id"]) if loop is not None else identifier
    _require(_prop(sampler.element, EXCHANGE_PROPERTY) == template)
    representation = _text(mapping.get("argument_representation"))
    _require(representation in _ARGUMENTS)
    return representation


def _native_headers(children: ET.Element) -> list[tuple[str, str]]:
    managers = children.findall("HeaderManager")
    if not managers:
        return []
    _require(len(managers) == 1)
    collection = _one(managers[0], "HeaderManager.headers", "collectionProp")
    _require(all(n.tag == "elementProp" and n.get("elementType") == "Header" for n in collection))
    return [(_prop(n, "Header.name"), _prop(n, "Header.value")) for n in collection]


def _emitted_body(sampler: ET.Element, method: str, representation: str) -> str:
    raw = _prop(sampler, "HTTPSampler.postBodyRaw", "boolProp")
    args = _one(sampler, "HTTPsampler.Arguments", "elementProp")
    items = _one(args, "Arguments.arguments", "collectionProp")
    _require(all(n.tag == "elementProp" and n.get("elementType") == "HTTPArgument" for n in items))
    for item in items:
        _require(item.get("name") == _prop(item, "Argument.name"))
        _prop(item, "Argument.value")
    if representation == "editable":
        _require(raw == "false" and len(items) > 0 and method in ("GET", "POST"))
        _require(all(n.get("name") for n in items))
        _require(method != "GET" or "?" not in _prop(sampler, "HTTPSampler.path"))
        return "form_arguments" if method == "POST" else "none"
    if raw == "true":
        _require(len(items) == 1 and items[0].get("name") == "" and method in jmeter.BODY_METHODS)
        return "raw"
    _require(raw == "false" and not len(items))
    return "none"
