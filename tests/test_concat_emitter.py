"""Synthetic structural checks only; no capture access or JMeter execution."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter, jmeter_environment
from har2load import jmeter_json_extractor as native
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_types import RuntimePlan, RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_json_extractor import _plan, _runtime, _tree
from tests.test_jmeter_runtime import prop, variable

_PATH = "$.items[*].id"
_EXPORT = "equipmentIds_ALL"


def _concat(name: str = _EXPORT) -> RuntimePlan:
    model = _runtime()
    extractor = {**model.extractors[0], "cardinality": "all_concat", "on_failure": "native_concat",
                 "allow_empty": False, "selector": {"dialect": "json_path_candidates_v1",
                                                    "expression": _PATH}}
    return replace(model, extractors=(extractor,), variables=({**model.variables[0],
                                                               "name": name},))


def _second(model: RuntimePlan, name: str, policy: str = "random_one") -> RuntimePlan:
    second = {**model.variables[0], "name": name, "id": "v2",
              "source": {"kind": "extracted", "extractor_id": "e2"}}
    extractor = {**model.extractors[0], "id": "e2", "cardinality": policy,
                 "on_failure": "native_concat" if policy == "all_concat" else
                 "mark_error_and_continue"}
    producer, consumer = model.requests
    both = RuntimeTemplate(('{"ids":', RuntimeSlot("b1", "v1", "json"), ',"one":',
                            RuntimeSlot("b2", "v2", "json"), '}'))
    return replace(model, variables=(*model.variables, second),
                   extractors=(*model.extractors, extractor),
                   requests=(producer, replace(consumer, body=both)))


def test_same_expression_has_independent_native_writers_and_actual_string_consumers() -> None:
    model = _second(_concat(), "chosen")
    rest, selected = native.split(model, reserved_names=frozenset({_EXPORT, "chosen"}))
    assert not rest.variables and not rest.extractors
    assert [(c.selection_policy, c.random_one, c.extractor_id) for c in selected] == [
        ("all_concat", False, "e1"), ("random_one", True, "e2")]
    plan = replace(_plan(), runtime=model)
    root, maps = _tree(plan)
    native.attach(root, model, selected, maps)
    jmeter_environment.lower(root, plan, {}, None, "raw", maps)
    concat, random = root.iter("JSONPostProcessor")
    for node in (concat, random):
        assert prop(node, "JSONPostProcessor.jsonPathExprs") == _PATH
        assert node.find("*[@name='Sample.scope']") is None
        assert node.find("*[@name='Scope.variable']") is None
    _assert_properties(concat, _EXPORT, "equipmentIds", "-1", "true")
    _assert_properties(random, "chosen", "chosen", "0", "false")
    assert not any(n.tag.startswith("JSR223") or n.tag == "TestAction" for n in root.iter())
    bodies = {v.text for v in root.findall(".//stringProp[@name='Argument.value']")}
    assert '{"ids":"${equipmentIds_ALL}","one":"${chosen}"}' in bodies


def _assert_properties(node: ET.Element, label: str, ref: str, match: str, concat: str) -> None:
    assert node.get("testname") == label + " <<< JSON Extractor"
    assert prop(node, "JSONPostProcessor.referenceNames") == ref
    assert prop(node, "JSONPostProcessor.match_numbers") == match
    assert prop(node, "JSONPostProcessor.defaultValues") == "ERROR_" + ref
    assert node.findtext("boolProp[@name='JSONPostProcessor.compute_concat']") == concat


def test_selection_source_maps_keep_existing_random_and_exact_contracts() -> None:
    model = _second(_concat(), "chosen")
    _, selection = native.split(model)
    root, maps = _tree(replace(_plan(), runtime=model))
    native.attach(root, model, selection, maps)
    expected = {"selection_policy": "all_concat", "match_number": -1,
                "reference_name": "equipmentIds", "export_name": _EXPORT}
    concat = [r for r in maps if r["entity_id"] in {"e1", "v1", "b1"}]
    assert {r["kind"] for r in concat} == {"extractor", "initialize", "variable", "binding"}
    for row in concat:
        loc = row["locator"]
        assert all(loc[k] == v for k, v in expected.items())
        assert loc["request_exchange_id"] == ("r2" if row["kind"] == "binding" else "r1")
    for row in maps:
        if row["entity_id"] in {"e2", "v2", "b2"}:
            metadata = {k: v for k, v in row["locator"].items() if k in expected}
            assert metadata == ({} if row["kind"] == "binding" else {
                "selection_policy": "random_one", "match_number": 0})
    _, (exact,) = native.split(_runtime())
    assert exact.selection_policy == "exactly_one" and not exact.random_one


@pytest.mark.parametrize("name", ["ids", "_ALL", "bad name_ALL", "__jm__n_ALL", "H2L_x_ALL",
                                  "gatewayHost_ALL", "userAgent2_ALL", "encoding_ALL"])
def test_invalid_or_reserved_export_or_reference_name(name: str) -> None:
    model = _concat(name)
    assert native.split(model) == (model, ())


@pytest.mark.parametrize("name", ["equipmentIds", "equipmentIds_1", "equipmentIds_9999",
                                  "equipmentIds_matchNr", _EXPORT])
def test_external_or_declared_name_cannot_overlap_native_family(name: str) -> None:
    model = _concat()
    for other in (variable({"kind": "external", "key": name}), {**variable(), "name": name}):
        declared = replace(model, variables=(*model.variables, {**other, "id": "v2"}))
        assert native.split(declared) == (declared, ())
    # reserved_names includes the export itself in production.
    if name != _EXPORT:
        assert native.split(model, reserved_names=frozenset({name, _EXPORT})) == (model, ())


@pytest.mark.parametrize(("first", "other", "policy"), [
    ("a_ALL", "a", "random_one"), ("a_ALL", "a_1", "random_one"),
    ("a_1_ALL", "a", "random_one"), ("a_ALL", "a_matchNr_ALL", "all_concat"),
    ("a_1_ALL", "a_ALL", "all_concat"), ("a_ALL", "a_ALL_ALL", "all_concat"),
    ("a_ALL_ALL", "a", "random_one"),
])
def test_overlapping_extractor_families_never_selected(first: str, other: str, policy: str) -> None:
    model = _second(_concat(first), other, policy)
    assert native.split(model) == (model, ())


def test_random_and_concat_may_not_share_an_extractor_id() -> None:
    model = _second(_concat(), "chosen")
    first, second = model.extractors
    with pytest.raises(RuntimeRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        native.split(replace(model, extractors=(first, {**second, "id": first["id"]})))


@pytest.mark.parametrize("update", [
    {"cardinality": "random_one"}, {"on_failure": "mark_error_and_continue"},
    {"on_failure": None}, {"allow_empty": True}, {"occurrence": 1}, {"area": "response_headers"},
    {"selector": {"dialect": "json_path_subset_v1", "expression": "$.x"}},
    {"selector": {"dialect": "json_path_candidates_v1", "expression": "$..x"}},
])
def test_only_explicit_native_concat_declarations_are_eligible(update: dict) -> None:
    model = _concat()
    model = replace(model, extractors=({**model.extractors[0], **update},))
    assert native.split(model) == (model, ())


def test_only_later_direct_json_string_slots_are_eligible() -> None:
    model = _concat()
    producer, consumer = model.requests
    for rejected in (replace(model, variables=({**model.variables[0], "value_type": "integer"},)),
                     replace(model, requests=(consumer, producer)),
                     replace(model, requests=(producer, replace(consumer, body=None,
                             url=RuntimeTemplate((RuntimeSlot("b1", "v1", "json"),)))))):
        assert native.split(rejected) == (rejected, ())
    assert native.split(model, strict_ids=frozenset({"v1"})) == (model, ())


@pytest.mark.parametrize("name", ["equipmentIds", "equipmentIds_77", "equipmentIds_matchNr",
                                  _EXPORT])
def test_attach_rejects_installed_native_family_collision_before_mutation(name: str) -> None:
    model = _concat()
    _, selection = native.split(model)
    root, maps = _tree(replace(_plan(), runtime=model))
    args = root.find(".//elementProp[@name='TestPlan.user_defined_variables']/collectionProp")
    assert args is not None
    entry = ET.SubElement(args, "elementProp", name=name, elementType="Argument")
    jmeter._property(entry, "Argument.name", name)
    with pytest.raises(RuntimeRejected, match="^JMETER_ENVIRONMENT_NAME_COLLISION$"):
        native.attach(root, model, selection, maps)
    assert not list(root.iter("JSONPostProcessor"))
