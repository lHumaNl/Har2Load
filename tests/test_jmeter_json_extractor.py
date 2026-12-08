"""Synthetic structural checks; do not compile Groovy, start JMeter, or load a capture."""

import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load import jmeter_json_extractor as native
from har2load.domain import JSONValue
from har2load.generation_types import RequestPlan
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_types import RuntimePlan, RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_business_runtime import _layout
from tests.test_jmeter_runtime import correlation, prop, resolve_path, variable


def _plan(path: str = "$.record[0].id", kind: str = "string", scope: str = "iteration"
          ) -> RequestPlan:
    plan = correlation(scope=scope)
    model = plan.runtime
    assert model is not None
    ext = {**model.extractors[0], "selector": {"dialect": "json_path_subset_v1",
                                               "expression": path}}
    return replace(plan, runtime=replace(model, extractors=(ext,),
                   variables=({**model.variables[0], "value_type": kind},)))


def _runtime() -> RuntimePlan:
    model = _plan().runtime
    assert model is not None
    return model


def _tree(plan: RequestPlan) -> tuple[ET.Element, list[dict[str, JSONValue]]]:
    return jmeter._document(plan, legacy_sampler_labels=False, include_query=False,
                            native_fields=True, argument_mode="raw")


def _attach(plan: RequestPlan) -> tuple[ET.Element, list[dict[str, JSONValue]]]:
    assert plan.runtime is not None
    _, selected = native.split(plan.runtime)
    root, maps = _tree(plan)
    native.attach(root, plan.runtime, selected, maps)
    return root, maps


@pytest.mark.parametrize("expr", [
    "$", "$.*", "$..name", "$.n()", "$.id;$.other", '$["${token}"]', '$["with.dots"]',
    "$.a[-1]", "$.a[01]", "$.a[2147483648]", "$.x\n", "$.x[?(@.name)]",
    "$" + ".x" * 65, "$." + "a" * 256,
])
def test_unsupported_selectors_keep_the_unchanged_strict_plan(expr: str) -> None:
    model = _plan(path=expr).runtime
    assert model is not None
    unchanged, selected = native.split(model)
    assert unchanged is model and not selected


@pytest.mark.parametrize("attribute,update", [
    ("variables", {"scope": "request", "reset": "before_request"}),
    ("variables", {"initialize": {"event": "before_request", "exchange_id": "r1"}}),
    ("variables", {"initialize": {"event": "after_response", "exchange_id": "r2"}}),
    ("variables", {"value_type": "boolean"}), ("variables", {"value_type": "null"}),
    ("extractors", {"cardinality": "occurrence", "occurrence": 1}),
    ("extractors", {"area": "response_headers"}), ("extractors", {"exchange_id": "absent"}),
    ("extractors", {"on_failure": "abort"}),
])
def test_unsupported_placement_cardinality_and_types(attribute: str, update: dict) -> None:
    model = _runtime()
    model = replace(model, **{attribute: ({**getattr(model, attribute)[0], **update},)})
    assert native.split(model) == (model, ())


@pytest.mark.parametrize("name", ["__jm__x", "${name}", "a'b", "a,b", "H2L_field_json_test",
                                  "userAgent2", "tenantPortSuffix", "altHost", "anyProtocol",
                                  "encoding", "protocol", "START_HMS"])
def test_reserved_or_non_identifier_export_names_stay_strict(name: str) -> None:
    model = _runtime()
    model = replace(model, variables=({**model.variables[0], "name": name},))
    assert native.split(model) == (model, ())


@pytest.mark.parametrize("key", ["token", "token_matchNr", "token_1", "token_10"])
def test_external_inputs_and_native_sibling_side_effects(key: str) -> None:
    model = _runtime()
    ext = {**variable({"kind": "external", "key": key, "allow_empty": True}),
           "id": "v2", "name": "other"}
    model = replace(model, variables=(*model.variables, ext))
    assert native.split(model) == (model, ())
    if key != "token":
        model = _runtime()
        assert native.split(model, reserved_names=frozenset({key, "token"})) == (model, ())


def test_shared_extractor_authored_jmeter_code_and_each_non_json_consumer_block_selection() -> None:
    model = _runtime()
    shared = replace(model, variables=(*model.variables, {**model.variables[0], "id": "v2",
                                                          "name": "other"}))
    slot = RuntimeSlot("bad", "v1", "json")
    producer, consumer = model.requests
    unsafe_url = replace(consumer, url=RuntimeTemplate((slot,)))
    for spec in (shared, replace(model, blocks=({"target": "jmeter"},)),
                 replace(model, helpers=({"target": "jmeter"},)),
                 replace(model, requests=(replace(producer, body=consumer.body), consumer)),
                 replace(model, requests=(producer, unsafe_url)),
                 replace(model, requests=(producer, replace(consumer, headers=(
                     ("X-ID", RuntimeTemplate((replace(slot, encoding="header"),))),))))):
        assert native.split(spec) == (spec, ())


def test_partition_is_independent_preserves_other_bindings_and_never_mutates_input() -> None:
    model = _runtime()
    other = {**variable(), "id": "v2", "name": "opaque"}
    source, consumer = model.requests
    both = RuntimeTemplate(("[", RuntimeSlot("b1", "v1", "json"), ",",
                            RuntimeSlot("b2", "v2", "json"), "]"))
    model = replace(model, variables=(*model.variables, other),
                    extractors=(*model.extractors, {**model.extractors[0], "id": "unowned"}),
                    requests=(source, replace(consumer, body=both)))
    before = deepcopy(model)
    rest, (chosen,) = native.split(model)
    assert model == before and chosen.bindings == (("r2", "b1"),)
    assert rest.variables == (other,) and rest.extractors == (model.extractors[1],)
    assert rest.requests[1].body.parts == ("[", ",", RuntimeSlot("b2", "v2", "json"), "]")


def test_recorded_evidence_exclusions_are_per_variable_not_per_producer() -> None:
    model = _runtime()
    other = {**model.variables[0], "id": "v2", "name": "other",
             "source": {"kind": "extracted", "extractor_id": "e2"}}
    second = {**model.extractors[0], "id": "e2"}
    model = replace(model, variables=(*model.variables, other),
                    extractors=(*model.extractors, second))
    rest, (chosen,) = native.split(model, strict_ids=frozenset({"v1"}))
    assert chosen.variable_id == "v2" and not chosen.bindings
    assert rest.variables == (model.variables[0],) and rest.extractors == (model.extractors[0],)
    assert rest.requests == model.requests


def _later_producer(scope: str) -> RequestPlan:
    plan = _plan(scope=scope)
    model = plan.runtime
    assert model is not None
    group, = plan.groups
    return replace(plan, requests=(replace(plan.requests[0], id="r0"), *plan.requests),
                   groups=(replace(group, exchange_ids=("r0", *group.exchange_ids)),),
                   runtime=replace(model, requests=(replace(model.requests[0], id="r0"),
                                                    *model.requests)))


@pytest.mark.parametrize("scope", ["iteration", "session"])
@pytest.mark.parametrize("business", [False, True])
def test_direct_maps_resolve_under_later_producer(scope: str, business: bool) -> None:
    plan = _later_producer(scope)
    root, maps = _attach(_layout(plan, prerequisites=1) if business else plan)
    selected = {r["kind"]: r for r in maps if r["kind"] not in {"request", "group"} and
                r["locator"].get("extraction_policy") == native.POLICY}
    assert selected.keys() == {"variable", "initialize", "extractor", "binding"}
    extractor, = root.iter("JSONPostProcessor")
    for row in selected.values():
        loc = row["locator"]
        node = resolve_path(root, loc["component_path"], loc.get("request_exchange_id"))
        assert loc["element_type"] == node.tag
        if row["kind"] == "binding":
            assert loc["request_exchange_id"] == "r2" and node.tag == "HTTPSamplerProxy"
        else:
            assert loc["request_exchange_id"] == "r1" and node is extractor
    assert not any(r["kind"] == "reset" for r in maps)
    _assert_no_helpers(root)


def _assert_no_helpers(root: ET.Element) -> None:
    assert not [n.tag for n in root.iter() if n.tag.startswith("JSR223") or
                n.tag in ("UserParameters", "TestAction")]
    assert root.find(".//elementProp[@name='token']") is None


@pytest.mark.parametrize("kind", ["string", "integer", "number"])
def test_main_sample_direct_properties_and_typed_failure_markers(kind: str) -> None:
    tree, _ = _attach(_plan(kind=kind))
    branch = tree.find(".//JSONPostProcessor/..")
    assert branch is not None
    nodes = [node for node in branch[::2] if node.tag != "HeaderManager"]
    extractor, = nodes
    assert extractor.tag == "JSONPostProcessor"
    assert extractor.find("*[@name='Sample.scope']") is None
    assert extractor.find("*[@name='Scope.variable']") is None
    assert prop(extractor, "JSONPostProcessor.match_numbers") == "1"
    assert prop(extractor, "JSONPostProcessor.referenceNames") == "token"
    assert prop(extractor, "JSONPostProcessor.jsonPathExprs") == "$.record[0].id"
    assert prop(extractor, "JSONPostProcessor.defaultValues") == (
        "ERROR_token" if kind == "string" else '"ERROR_token"')
    _assert_no_helpers(tree)


@pytest.mark.parametrize("path,eligible", [
    ("$.items[?(@.kind == 'chosen')].id", True), ("$.items[?(@.kind)]", False),
    ("$.items[?(@.kind == '${key}')].id", False), ("$.items[0].id", False),
])
def test_filter_selection_preserves_validated_expression(path: str, eligible: bool) -> None:
    plan = _plan()
    model = _runtime()
    selector = {"dialect": "json_path_filter_v1", "expression": path}
    model = replace(model, extractors=({**model.extractors[0], "selector": selector},))
    tree, _ = _attach(replace(plan, runtime=model))
    assert [prop(n, "JSONPostProcessor.jsonPathExprs") for n in tree.iter("JSONPostProcessor")] == (
        [path] if eligible else [])


def test_mixed_business_plan_keeps_only_the_strict_startup_action() -> None:
    plan = _later_producer("iteration")
    model = plan.runtime
    assert model is not None
    other = {**variable(), "id": "v2", "name": "other"}
    model = replace(model, variables=(*model.variables, other))
    plan = _layout(replace(plan, runtime=model), prerequisites=1)
    build = jmeter.JMeterGenerator(environment_aliases={}, json_extractor="native").generate(plan)
    assert build.status == "generated", build.diagnostics
    root = ET.fromstring(build.files[jmeter.ARTIFACT])
    _, = root.iter("TestAction")
    action_tree = root.find(".//TestAction/../hashTree")
    assert action_tree is not None and [c.tag for c in action_tree[::2]] == [
        "JSR223PreProcessor"]
    extractor, = root.iter("JSONPostProcessor")
    assert prop(extractor, "JSONPostProcessor.referenceNames") == "token"
    loc = next(r["locator"] for r in build.source_map if r["kind"] == "variable" and
               r["entity_id"] == "v2")
    assert resolve_path(root, loc["component_path"]).tag == "JSR223PreProcessor"


@pytest.mark.parametrize("kind", ["string", "integer", "number"])
def test_unbound_sibling_emits_its_own_direct_extractor_and_no_lifecycle(kind: str) -> None:
    plan = _plan(kind=kind)
    model = plan.runtime
    assert model is not None
    other = {**model.variables[0], "id": "v2", "name": "other",
             "source": {"kind": "extracted", "extractor_id": "e2"}}
    model = replace(model, variables=(*model.variables, other),
                    extractors=(*model.extractors, {**model.extractors[0], "id": "e2"}))
    build = jmeter.JMeterGenerator(environment_aliases={}, json_extractor="native").generate(
        _layout(replace(plan, runtime=model)))
    assert build.status == "generated", build.diagnostics
    root = ET.fromstring(build.files[jmeter.ARTIFACT])
    assert [prop(n, "JSONPostProcessor.referenceNames") for n in root.iter("JSONPostProcessor")
            ] == ["token", "other"]
    assert [prop(n, "JSONPostProcessor.defaultValues") for n in root.iter("JSONPostProcessor")
            ] == ["ERROR_token" if kind == "string" else '"ERROR_token"', "ERROR_other"]
    assert {r["kind"] for r in build.source_map if r["entity_id"] == "v2"} == {
        "variable", "initialize"}
    _assert_no_helpers(root)


def test_budget_check_is_exact_and_precedes_tree_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan()
    model = plan.runtime
    assert model is not None
    _, selection = native.split(model)
    root, maps = _tree(plan)
    final_size = len(list(_attach(plan)[0].iter()))
    original = ET.tostring(root)
    monkeypatch.setattr(jmeter, "MAX_DOCUMENT_NODES", final_size - 1)
    with pytest.raises(RuntimeRejected, match="^JMETER_OUTPUT_LIMIT$"):
        native.attach(root, model, selection, maps)
    assert ET.tostring(root) == original
    monkeypatch.setattr(jmeter, "MAX_DOCUMENT_NODES", final_size)
    native.attach(root, model, selection, maps)
    assert len(list(root.iter())) == final_size


def test_direct_export_does_not_shadow_an_installed_thread_variable() -> None:
    plan = _plan(scope="session")
    assert plan.runtime is not None
    _, selection = native.split(plan.runtime)
    root, maps = _tree(plan)
    args = root.find(".//elementProp[@name='TestPlan.user_defined_variables']/collectionProp")
    assert args is not None
    entry = ET.SubElement(args, "elementProp", name="token", elementType="Argument")
    jmeter._property(entry, "Argument.name", "token")
    with pytest.raises(RuntimeRejected, match="^JMETER_ENVIRONMENT_NAME_COLLISION$"):
        native.attach(root, plan.runtime, selection, maps)
    assert not list(root.iter("JSONPostProcessor"))
