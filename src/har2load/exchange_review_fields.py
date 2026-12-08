"""Verify pinned bindings against native request fields. Never build or run a target artifact."""

import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, replace

from har2load import (
    jmeter,
    jmeter_arguments,
    jmeter_extensions,
    jmeter_native_fields,
    jmeter_native_runtime,
)
from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.exchange_review_rows import _native_headers, _obj, _objects, _one, _prop, _text
from har2load.generation_types import GENERATION_PROFILE, NativeRequest, RequestPlan
from har2load.jmeter_environment_runtime import relative_path
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.jmeter_runtime import RuntimeRejected, templates
from har2load.runtime_planning import GenerationPlanner
from har2load.runtime_types import (
    EXTENSION_RUNTIME_PROFILE,
    RUNTIME_PROFILE,
    RuntimeRequest,
    RuntimeSlot,
)

type _Row = dict[str, JSONValue]
type _Locations = dict[str, str]  # binding ID -> pinned area
_ARGUMENTS = "HTTPsampler.Arguments"
_RAW = "HTTPSampler.postBodyRaw"
_PATH = "HTTPSampler.path"
_EARLY_FIELDS = ("0.20.0a4", "0.20.0a5")


def _invalid() -> Har2LoadError:
    return Har2LoadError("REVIEW_BOUND_FIELD_MISMATCH",
                         "Declared binding does not match the generated request fields.", 3)


def _check(valid: bool) -> None:
    if not valid:
        raise _invalid()


def _locations(scenario: _Row) -> dict[str, _Locations]:
    result: dict[str, _Locations] = defaultdict(dict)
    for row in _objects(_obj(scenario.get("parameters", {})).get("bindings", [])):
        eid, bid = _text(row.get("exchange_id")), _text(row.get("id"))
        result[eid][bid] = _text(_obj(row.get("location")).get("area"))
    return result


def _same(actual: ET.Element, expected: ET.Element) -> bool:
    # Parsing collapses empty text to None. Whitespace *inside* a leaf is data.
    if (actual.tag != expected.tag or actual.attrib != expected.attrib
            or len(actual) != len(expected)):
        return False
    if (actual.tail or "").strip():
        return False
    if not len(actual):
        return (actual.text or "") == (expected.text or "")
    return not (actual.text or "").strip() and all(
        _same(a, b) for a, b in zip(actual, expected, strict=True))


def _static(scratch: ET.Element, request: NativeRequest, mode: str,
            budget: jmeter_arguments.NodeBudget | None) -> str:
    jmeter._address(scratch, request)
    jmeter._body(scratch, request.body)
    return jmeter_arguments.apply_arguments(scratch, request, mode=mode, budget=budget)


def _profile(plan: RequestPlan) -> str:
    if plan.runtime is None:
        return GENERATION_PROFILE
    return EXTENSION_RUNTIME_PROFILE if jmeter_extensions.enabled(plan.runtime) else RUNTIME_PROFILE


@dataclass(frozen=True)
class _Projection:
    mode: str
    direct: dict[str, str]
    names: dict[str, str]
    bounds: jmeter_native_fields.FieldBounds
    runtime: dict[str, RuntimeRequest]

    @classmethod
    def build(cls, report: _Row, plan: RequestPlan) -> "_Projection":
        _check(not any(d.severity == "error" for d in plan.diagnostics))
        target = _obj(_obj(report.get("targets")).get("jmeter"))
        _check(target.get("profile") == _profile(plan))
        global_profile = _obj(report.get("generation")).get("profile")
        _check((global_profile == GENERATION_PROFILE) == (plan.runtime is None))
        mode = _text(target.get("jmeter_argument_mode"))
        _check(mode in ("auto", "editable", "raw"))
        model = plan.runtime
        bounds = jmeter_native_fields.FieldBounds(model)
        if model is None:
            return cls(mode, {}, {}, bounds, {})
        names = {_text(v["id"]): _text(v["name"]) for v in model.variables}
        return cls(mode, jmeter_native_runtime.json_exports(model), names, bounds,
                   {r.id: r for r in model.requests})

    def expected(self, request: NativeRequest, representation: str) -> ET.Element:
        scratch = ET.Element("HTTPSamplerProxy")
        # Node headroom is a whole-document decision, not a local field policy. Use
        # the joined fallback claim only for this limit; all other reasons must reproduce.
        budget = jmeter_arguments.NodeBudget(-1) if representation == "raw_node_limit" else None
        if runtime := self.runtime.get(request.id):
            relative = replace(runtime, url=relative_path(runtime.url))
            rep = jmeter_native_fields.render(scratch, request, relative, self.names, self.mode,
                                              budget=budget, bounds=self.bounds,
                                              direct_json=self.direct)
        else:
            rep = _static(scratch, request, self.mode, budget)
        _check(rep == representation)
        return scratch

    def bound_headers(self, request: NativeRequest) -> dict[int, str]:
        if runtime := self.runtime.get(request.id):
            return {i: jmeter_native_fields.template(t, self.names, bounds=self.bounds)
                    for i, (_, t) in enumerate(runtime.headers)
                    if any(isinstance(p, RuntimeSlot) for p in t.parts)}
        return {i: request.headers[i][1] for i in request.bound_header_positions}


def _compare_fields(actual: ET.Element, expected: ET.Element, areas: set[str], method: str) -> None:
    if areas.intersection(("request_path", "request_query")):
        _check(_same(_one(actual, _PATH, "stringProp"), _one(expected, _PATH, "stringProp")))
    if areas.intersection(("request_form", "request_json", "request_text")) or (
            method == "GET" and "request_query" in areas):
        for name, tag in ((_ARGUMENTS, "elementProp"), (_RAW, "boolProp")):
            _check(_same(_one(actual, name, tag), _one(expected, name, tag)))


def _compare_headers(branch: ET.Element, request: NativeRequest, expected: dict[int, str]) -> None:
    # Environment lowering reintroduces eligible Host rows, never binding-owned. Other
    # omissions and selected Content-Type rows are already reflected in the materialized plan.
    managers = branch.findall("HeaderManager")
    _check(len(managers) == 1 and managers[0].get("enabled") == "true")
    native = [(n, v) for n, v in _native_headers(branch) if n.lower() != "host"]
    _check(len(native) == len(request.headers))
    for i, value in expected.items():
        _check(native[i] == (request.headers[i][0], value))


def _verify(request: NativeRequest, pair: tuple[ET.Element, ET.Element], locations: _Locations,
            rep: str, projection: _Projection) -> None:
    sampler, branch = pair
    if runtime := projection.runtime.get(request.id):
        slots = [p.binding_id for t in templates(runtime) for p in t.parts
                 if isinstance(p, RuntimeSlot)]
        _check(len(slots) == len(locations) and set(slots) == locations.keys())
    areas = set(locations.values())
    if "request_header" in areas:
        expected = projection.bound_headers(request)
        _check(len(expected) == sum(area == "request_header" for area in locations.values()))
        _compare_headers(branch, request, expected)
    if areas - {"request_header"}:
        _compare_fields(sampler, projection.expected(request, rep), areas, request.method)


def _verify_plan(plan: RequestPlan, report: _Row, root: ET.Element,
                 locations: dict[str, _Locations]) -> None:
    projection = _Projection.build(report, plan)
    pairs = {_prop(node, EXCHANGE_PROPERTY): (node, branch)
             for tree in root.iter("hashTree")
             for node, branch in zip(tree[::2], tree[1::2], strict=True)
             if node.tag == "HTTPSamplerProxy"}
    reps = {_text(row.get("entity_id")): _text(row.get("argument_representation"))
            for row in _objects(report.get("source_map"))
            if row.get("kind") == "request" and row.get("target") == "jmeter"}
    requests = {r.id: r for r in plan.requests}
    for eid, bindings in locations.items():
        _verify(requests[eid], pairs[eid], bindings, reps[eid], projection)


def verify_fields(capture: Capture, grouping: Grouping, scenario: _Row, report: _Row,
                  root: ET.Element) -> None:
    """After the structural join, verify all bound destinations regardless of pagination."""
    locations = _locations(scenario)
    params = _obj(scenario.get("parameters", {}))
    concat = any(e.get("cardinality") == "all_concat"
                 for e in _objects(params.get("extractors", [])))
    if not locations and not concat:
        return
    if report.get("producer_version") in _EARLY_FIELDS and any(
            "request_json" in fields.values() for fields in locations.values()):
        raise Har2LoadError("REVIEW_FIELD_POLICY_UNSUPPORTED",
                            "Review of JSON bindings requires the token-preserving producer.", 3)
    try:
        # The same bounded offline planner as runtime-plan inspection: delegates static
        # folding and selected HAR views to RequestMaterializer. No target generator runs.
        plan = GenerationPlanner().build(capture, grouping, scenario)
        if concat:
            # Reproduce lowering eligibility from pinned declarations, bindings and
            # the already rechecked recorded evidence, not from claimed locator tags.
            from har2load.generation import _strict_export_ids
            from har2load.jmeter_json_extractor import split

            if plan.runtime is None:
                raise _invalid()
            names = frozenset(_text(v["name"]) for v in _objects(params["variables"]))
            _, selected = split(plan.runtime, reserved_names=names,
                                strict_ids=_strict_export_ids(report["extraction_checks"]))
            mapped = {_text(r["entity_id"]) for r in _objects(report["source_map"])
                      if r.get("target") == "jmeter" and r.get("kind") == "extractor"
                      and r.get("status") == "generated"
                      and _obj(r["locator"]).get("element_type") == "JSONPostProcessor"}
            _check(mapped == {c.extractor_id for c in selected})
        if locations:
            _verify_plan(plan, report, root, locations)
    except (KeyError, ValueError, IndexError, RuntimeRejected):
        raise _invalid() from None
