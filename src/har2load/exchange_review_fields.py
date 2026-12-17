"""Compatibility checks for historical static bundles; no historical script runtime."""

import xml.etree.ElementTree as ET
from collections import defaultdict

from har2load import jmeter, jmeter_arguments
from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.exchange_review_xml import _native_headers, _obj, _objects, _one, _prop, _text
from har2load.generation_types import GENERATION_PROFILE, NativeRequest
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.runtime_planning import GenerationPlanner

type _Row = dict[str, JSONValue]
_ARGUMENTS = "HTTPsampler.Arguments"
_RAW = "HTTPSampler.postBodyRaw"
_PATH = "HTTPSampler.path"
_EARLY_FIELDS = ("0.20.0a4", "0.20.0a5")


def _check(valid: bool) -> None:
    if not valid:
        raise Har2LoadError("REVIEW_BOUND_FIELD_MISMATCH",
                            "Declared binding does not match the generated request fields.", 3)


def _locations(scenario: _Row) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for row in _objects(_obj(scenario.get("parameters", {})).get("bindings", [])):
        result[_text(row["exchange_id"])].append(_text(_obj(row["location"])["area"]))
    return result


def _same(actual: ET.Element, expected: ET.Element) -> bool:
    if (actual.tag != expected.tag or actual.attrib != expected.attrib
            or len(actual) != len(expected) or (actual.tail or "").strip()):
        return False
    if not len(actual):
        return (actual.text or "") == (expected.text or "")
    return not (actual.text or "").strip() and all(
        _same(a, b) for a, b in zip(actual, expected, strict=True))


def _compare_fields(node: ET.Element, request: NativeRequest, areas: list[str], mode: str,
                    representation: str) -> None:
    expected = ET.Element(node.tag)
    jmeter._address(expected, request)
    jmeter._body(expected, request.body)
    budget = jmeter_arguments.NodeBudget(-1) if representation == "raw_node_limit" else None
    _check(jmeter_arguments.apply_arguments(expected, request, mode=mode,
                                            budget=budget) == representation)
    if "request_path" in areas or "request_query" in areas:
        _check(_same(_one(node, _PATH, "stringProp"), _one(expected, _PATH, "stringProp")))
    if {"request_form", "request_json", "request_text"}.intersection(areas) or (
            request.method == "GET" and "request_query" in areas):
        for name, tag in ((_ARGUMENTS, "elementProp"), (_RAW, "boolProp")):
            _check(_same(_one(node, name, tag), _one(expected, name, tag)))


def _compare_headers(branch: ET.Element, request: NativeRequest, count: int) -> None:
    managers = branch.findall("HeaderManager")
    _check(len(managers) == 1 and managers[0].get("enabled") == "true")
    native = [(n, v) for n, v in _native_headers(branch) if n.lower() != "host"]
    _check(len(native) == len(request.headers) and count == len(request.bound_header_positions))
    for i in request.bound_header_positions:
        _check(native[i] == request.headers[i])


def _mode(report: _Row, locations: dict[str, list[str]]) -> str:
    target = _obj(_obj(report["targets"])["jmeter"])
    _check(target["profile"] == _obj(report["generation"])["profile"] == GENERATION_PROFILE)
    if report["producer_version"] in _EARLY_FIELDS and any(
            "request_json" in fields for fields in locations.values()):
        raise Har2LoadError("REVIEW_FIELD_POLICY_UNSUPPORTED",
                            "Review of JSON bindings requires the token-preserving producer.", 3)
    mode = _text(target["jmeter_argument_mode"])
    _check(mode in ("auto", "editable", "raw"))
    return mode


def verify_fields(capture: Capture, grouping: Grouping, scenario: _Row, report: _Row,
                  root: ET.Element) -> None:
    plan = GenerationPlanner().build(capture, grouping, scenario)
    _check(plan.runtime is None and not any(d.severity == "error" for d in plan.diagnostics))
    extensions = _obj(scenario.get("target_extensions", {}))
    _check(not any(_objects(extensions.get("blocks", []))))
    _check(not any(_objects(extensions.get("helpers", []))))
    _check(not any(n.tag.startswith("JSR223") or n.tag in (
        "JSONPostProcessor", "RegexExtractor", "BoundaryExtractor", "JMESPathExtractor",
        "LoopController", "CounterConfig") for n in root.iter()))
    locations = _locations(scenario)
    mode = _mode(report, locations)
    pairs = {_prop(node, EXCHANGE_PROPERTY): (node, branch)
             for tree in root.iter("hashTree")
             for node, branch in zip(tree[::2], tree[1::2], strict=True)
             if node.tag == "HTTPSamplerProxy"}
    reps = {_text(r["entity_id"]): _text(r["argument_representation"])
            for r in _objects(report["source_map"])
            if r["target"] == "jmeter" and r["kind"] == "request"}
    for request in plan.requests:
        if areas := locations.get(request.id):
            node, branch = pairs[request.id]
            if count := areas.count("request_header"):
                _compare_headers(branch, request, count)
            if count != len(areas):
                _compare_fields(node, request, areas, mode, reps[request.id])
