"""Synthetic, offline placement; no JMeter process and no access to a donor filesystem."""

import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace
from typing import cast

import pytest

from har2load import jmeter, jmeter_presentation
from har2load.domain import Har2LoadError, JSONValue
from har2load.generation_types import RequestPlan
from har2load.jmx_placement import ModelDependencyError, place
from tests.test_jmeter_business import _plan
from tests.test_jmeter_business_runtime import _layout
from tests.test_jmeter_runtime import correlation, variable

type Row = dict[str, JSONValue]
type Pair = tuple[ET.Element, ET.Element]
_COMMENTS = "stringProp[@name='TestPlan.comments']"
_ROUTE = "collectionProp[@name='ModuleController.node_path']/stringProp"
_FRAGMENT = "TF_UC1-ProcessOrder"


def _base(candidate: RequestPlan, prefix: int) -> tuple[bytes, Row]:
    model = _layout(candidate, prefix)
    build = jmeter.JMeterGenerator().generate(model)
    assert build.status == "generated", build.diagnostics
    runtime = candidate.runtime
    params: Row = {"variables": list(runtime.variables) if runtime else [],
                   "extractors": list(runtime.extractors) if runtime else [], "bindings": []}
    return build.files[jmeter.ARTIFACT], {
        "schema_version": "1.6", "jmeter_layout": model.jmeter_layout,
        "parameters": params, "target_extensions": {"blocks": [], "helpers": []}}


def _donor(name: str = "TF_Login") -> Pair:
    branch = ET.Element("hashTree")
    root, tree = jmeter._component(branch, "TestFragmentController", "TestFragmentControllerGui",
                                   name)
    node, _ = jmeter._component(tree, "HTTPSamplerProxy", "HttpTestSampleGui", "Synthetic login")
    jmeter._property(node, "HTTPSampler.path", "/session")
    jmeter._property(node, "TestPlan.comments", "reference text <&\r\nä>")
    return root, tree


def _run(base: bytes, scenario: Row, pair: Pair, mode: str = "replace",
         ids: list[str] | None = None, before: str | None = None) -> bytes:
    return place(base, pair, scenario, mode=mode, exchange_ids=["r1"] if ids is None else ids,
                 before_exchange_id=before)


def _execution(root: ET.Element) -> list[str | None]:
    branch = root.find(".//ModuleController/..")
    assert branch is not None
    return [(n.findall(_ROUTE)[-1].text if n.tag == "ModuleController" else
             n.findtext(_COMMENTS) if n.tag == "HTTPSamplerProxy" else n.tag) for n in branch[::2]]


@pytest.mark.parametrize("mode,ids,before,expected", [
    ("replace", ["r2", "r3"], None, ["r1", "TF_Login"]),
    ("replace", ["r1", "r2", "r3"], None, ["TF_Login"]),
    ("add", [], "r1", ["TF_Login", "r1", "r2", "r3"]),
    ("add", [], "r2", ["r1", "TF_Login", "r2", "r3"]),
    ("add", [], None, ["r1", "r2", "r3", "TF_Login"]),
])
def test_verified_root_is_called_exactly_once_and_only_at_declared_position(
    mode: str, ids: list[str], before: str | None, expected: list[str],
) -> None:
    data, scenario = _base(_plan(), 3)
    pair, original = _donor(), deepcopy(scenario)
    snapshot = tuple(map(ET.tostring, pair))
    result = _run(data, scenario, pair, mode, ids, before)
    root = ET.fromstring(result)
    assert _execution(root) == [*expected, _FRAGMENT, "DebugSampler"]
    _assert_routes(root)
    assert [n.findtext(_COMMENTS) for n in root.iter("HTTPSamplerProxy")] == [
        *(rid for rid in ["r1", "r2", "r3", "r4"] if rid not in ids), "reference text <&\r\nä>"]
    assert tuple(map(ET.tostring, pair)) == snapshot and scenario == original
    assert _run(data, scenario, pair, mode, ids, before) == result


def _assert_routes(root: ET.Element) -> None:
    top = root[0][1]
    assert len(list(root.iter("ThreadGroup"))) == len(list(root.iter("CookieManager"))) == 1
    modules = list(root.iter("ModuleController"))
    assert len(modules) == 2
    for module, name in zip(modules, ("TF_Login", _FRAGMENT), strict=True):
        assert [p.text for p in module.findall(_ROUTE)] == ["Test Plan", "Har2Load", name]
        assert [n.tag for n in top[::2] if n.get("testname") == name] == ["TestFragmentController"]


def _presented() -> tuple[ET.Element, Row]:
    data, scenario = _base(_plan(), 3)
    root = ET.fromstring(data)
    jmeter_presentation.finalize(root, [])
    return root, scenario


def test_presented_target_uses_hidden_ids_and_preserves_donor_comment() -> None:
    base, scenario = _presented()
    root = ET.fromstring(_run(ET.tostring(base), scenario, _donor()))
    assert [n.findtext(_COMMENTS) for n in root.iter("HTTPSamplerProxy")] == [
        None, None, None, "reference text <&\r\nä>"]
    assert [p.text for p in root.iterfind(".//HTTPSamplerProxy/stringProp"
                                          "[@name='Har2Load.exchange_id']")] == ["r2", "r3", "r4"]
    for module, name in zip(root.iter("ModuleController"), ("TF_Login", _FRAGMENT), strict=True):
        assert [p.text for p in module.findall(_ROUTE)] == ["Test Plan", "Test Plan", name]


@pytest.mark.parametrize("bad", ["root", "module", "cache", "duplicate-marker"])
def test_presentation_does_not_relax_placement_checks(bad: str) -> None:
    root, scenario = _presented()
    if bad == "root":
        root[0][0].set("testname", "unexpected")
    elif bad == "module":
        next(root.iter("ModuleController")).findall(_ROUTE)[1].text = "Har2Load"
    elif bad == "cache":
        next(root.iter("CacheManager"))[0].text = "false"
    else:
        jmeter._property(next(root.iter("HTTPSamplerProxy")), "TestPlan.comments", "another")
    with pytest.raises(Har2LoadError) as error:
        _run(ET.tostring(root), scenario, _donor())
    assert error.value.code == "JMX_PLACEMENT_BASE_INVALID"


@pytest.mark.parametrize("mode,ids,before", [
    ("replace", [], None), ("replace", ["r1", "r3"], None), ("replace", ["r3", "r2"], None),
    ("replace", ["r1", "r1"], None), ("replace", ["r4"], None), ("replace", ["r1"], "r2"),
    ("add", ["r1"], None), ("add", [], "r4"), ("auto", [], None),
])
def test_never_infer_slice_or_sort_an_invalid_declaration(
    mode: str, ids: list[str], before: str | None,
) -> None:
    with pytest.raises(Har2LoadError) as error:
        _run(*_base(_plan(), 3), _donor(), mode, ids, before)
    assert error.value.code == "JMX_PLACEMENT_RANGE_INVALID"


@pytest.mark.parametrize("name", [
    _FRAGMENT, _FRAGMENT.lower(), "DebugTG", "Test Plan", "Har2Load", "MC_UC1-ProcessOrder",
    "HTTP Cookie Manager", "View Results Tree", "WorkBench", "", "  ", "TF_Login ",
    "${example}", "name\nbreak", "Login/other", "x" * 257,
])
def test_root_must_have_a_safe_nonconflicting_address_without_renaming(name: str) -> None:
    with pytest.raises(Har2LoadError) as error:
        _run(*_base(_plan(), 1), _donor(name))
    assert error.value.code == "JMX_PLACEMENT_NAME_CONFLICT"


def test_ambiguous_new_module_label_is_also_blocked() -> None:
    candidate = _plan()
    request = replace(candidate.requests[0], url="https://example.invalid/MC_Login")
    base = _base(replace(candidate, requests=(request, *candidate.requests[1:])), 1)
    with pytest.raises(Har2LoadError) as error:
        _run(*base, _donor(), "add", [], None)
    assert error.value.code == "JMX_PLACEMENT_NAME_CONFLICT"


def test_lost_response_producer_is_not_replaced_by_a_donor_with_the_same_label() -> None:
    data, scenario = _base(correlation(), 1)
    with pytest.raises(ModelDependencyError) as error:
        _run(data, scenario, _donor())
    assert error.value.code == "JMX_PLACEMENT_MODEL_DEPENDENCY"
    assert error.value.entity_id == "e1" and "parameters.extractors[0]" in str(error.value)


@pytest.mark.parametrize("key,entity", [
    ("bindings", {"id": "folded_header", "exchange_id": "r1", "variable_id": "folded_literal"}),
    ("extractors", {"id": "unconsumed", "exchange_id": "r1"}),
    ("variables", {**variable(), "initialize": {"event": "before_request", "exchange_id": "r1"}}),
    ("variables", {**variable(), "reset": "before_request", "scope": "request",
                   "initialize": {"event": "before_request", "exchange_id": "r4"}}),
])
def test_declarations_checked_even_if_no_action_is_visible_in_static_xml(
    key: str, entity: Row,
) -> None:
    data, scenario = _base(_plan(), 1)
    cast(Row, scenario["parameters"])[key] = [entity]
    with pytest.raises(ModelDependencyError) as error:
        _run(data, scenario, _donor())
    assert error.value.code == "JMX_PLACEMENT_MODEL_DEPENDENCY"
    assert error.value.entity_id == entity["id"]


@pytest.mark.parametrize("key", ["helpers", "blocks"])
@pytest.mark.parametrize("remove", [False, True])
def test_opaque_target_effects_are_not_inferred_from_declared_placement(
    key: str, remove: bool,
) -> None:
    data, scenario = _base(_plan(), 1)
    cast(Row, scenario["target_extensions"])[key] = [
        {"id": "authored", "target": "jmeter", "source": "opaque test string",
         "placement": {"event": "after_response", "exchange_id": "r4"}}]
    with pytest.raises(ModelDependencyError) as error:
        _run(data, scenario, _donor(), "replace" if remove else "add", ["r1"] if remove else [])
    assert error.value.code == "JMX_PLACEMENT_OPAQUE_TARGET" and error.value.entity_id == "authored"
    assert "opaque test string" not in str(error.value)


def test_safe_replacement_keeps_target_native_inputs_and_iteration_initialization_intact() -> None:
    candidate = correlation()
    assert candidate.runtime is not None
    seed = variable({"kind": "external", "key": "TOKEN", "allow_empty": False,
                     "initial_value": "private ${literal}"})
    model = replace(candidate.runtime, variables=(seed,), extractors=())
    data, scenario = _base(replace(candidate, runtime=model), 1)
    before = ET.fromstring(data)
    after = ET.fromstring(_run(data, scenario, _donor()))
    assert _execution(after) == ["TestAction", "TF_Login", _FRAGMENT, "DebugSampler"]
    for path in (".//TestPlan", ".//TestAction/../hashTree", ".//CookieManager"):
        assert ET.tostring(after.find(path)) == ET.tostring(before.find(path))
    value = after.findtext(".//TestPlan//stringProp[@name='Argument.value']")
    assert value == r"private \${literal}"


@pytest.mark.parametrize("bad", ["route", "alias", "seed", "defaults", "order"])
def test_wrong_generated_environment_is_not_inherited(bad: str) -> None:
    data, scenario = _base(_plan(), 3)
    root = ET.fromstring(data)
    if bad == "route":
        root.find(".//ModuleController").findall(_ROUTE)[-1].text = "another"
    elif bad == "alias":
        ET.SubElement(root.find(".//TestPlan//collectionProp"), "elementProp", name="unexpected")
    elif bad == "seed":
        ET.SubElement(root.find(".//CookieManager/collectionProp"), "elementProp", name="secret")
    elif bad == "defaults":
        jmeter._component(root[0][1], "ConfigTestElement", "HttpDefaultsGui", "HTTP Defaults")
    else:
        root.find(".//HTTPSamplerProxy").find(_COMMENTS).text = "r4"
    with pytest.raises(Har2LoadError):
        _run(ET.tostring(root), scenario, _donor())


@pytest.mark.parametrize("forbidden", ["CookieManager", "ThreadGroup", "Arguments",
                                       "ModuleController", "TestFragmentController"])
def test_session_and_route_invariants_defended_at_the_boundary(forbidden: str) -> None:
    pair = _donor()
    jmeter._component(pair[1], forbidden, forbidden, "second")
    with pytest.raises(Har2LoadError):
        _run(*_base(_plan(), 1), pair)


def test_bounded_serializer_blocks_expanded_output(monkeypatch: pytest.MonkeyPatch) -> None:
    data, scenario = _base(_plan(), 0)
    monkeypatch.setattr(jmeter, "MAX_GENERATED_BYTES", len(data))
    with pytest.raises(Har2LoadError) as error:
        _run(data, scenario, _donor(), "add", [])
    assert error.value.code == "JMX_PLACEMENT_OUTPUT_LIMIT"
