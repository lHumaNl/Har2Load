"""Synthetic structural checks; do not compile Groovy, start JMeter, or load a capture."""

import re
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
                 replace(model, requests=(producer, replace(consumer, body=None))),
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
def test_reset_precedes_prerequisites_and_maps_resolve(scope: str, business: bool) -> None:
    plan = _later_producer(scope)
    root, maps = _attach(_layout(plan, prerequisites=1) if business else plan)
    selected = {r["kind"]: r for r in maps if r["kind"] not in {"request", "group"} and
                r["locator"].get("extraction_policy") == native.POLICY}
    assert selected.keys() == {"variable", "reset", "initialize", "extractor", "binding"}
    for row in selected.values():
        loc = row["locator"]
        node = resolve_path(root, loc["component_path"], loc.get("request_exchange_id"))
        assert loc["element_type"] == node.tag
    reset = selected["reset"]["locator"]
    assert reset["event"] == scope + "_start" and "request_exchange_id" not in reset
    assert reset["additional_request_exchange_ids"] == ["r1"]
    retry = resolve_path(root, reset["additional_component_paths"][0], "r1")
    assert retry.tag == "UserParameters" and retry.get("testname") == "Reset JSON exports"
    _check_primary_reset(root, reset, scope)
    assert selected["binding"]["locator"]["request_exchange_id"] == "r2"
    assert selected["extractor"]["locator"]["element_type"] == "JSONPostProcessor"
    assert not list(root.iter("JSR223PreProcessor"))


def _check_primary_reset(root: ET.Element, reset: dict, scope: str) -> None:
    start = resolve_path(root, reset["component_path"])
    if scope == "session":
        assert start.tag == "TestPlan" and reset["argument_name"] == "token"
        assert start.findtext(".//elementProp[@name='token']/stringProp[@name='Argument.value']"
                              ) == "ERROR_token"
    else:
        group = next(root.iter("ThreadGroup"))
        debug = root[0][1][list(root[0][1]).index(group) + 1]
        assert debug[0].tag == "TestAction" and debug[1][0] is start
        assert start.tag == "UserParameters" and start.get("testname") == "Reset iteration exports"
        assert prop(debug[0], "ActionProcessor.duration") == "0"


@pytest.mark.parametrize("kind", ["string", "integer", "number"])
def test_upstream_properties_gate_bounds_cleanup_and_quoted_failure_markers(kind: str) -> None:
    tree, _ = _attach(_plan(kind=kind))
    branch = tree.find(".//JSONPostProcessor/..")
    assert branch is not None
    nodes = [node for node in branch[::2] if node.tag != "HeaderManager"]
    reset, guard, extractor, export = nodes
    assert [n.tag for n in nodes] == ["UserParameters", "JSR223PostProcessor",
                                       "JSONPostProcessor", "JSR223PostProcessor"]
    assert prop(extractor, "Sample.scope") == "variable"
    assert prop(extractor, "JSONPostProcessor.match_numbers") == "1"
    assert prop(extractor, "JSONPostProcessor.referenceNames") == "token"
    assert prop(extractor, "JSONPostProcessor.jsonPathExprs") == "$.record[0].id"
    _check_scripts(kind, guard, extractor, export)
    assert reset.findtext("boolProp[@name='UserParameters.per_iteration']") == "false"
    assert reset.findtext("collectionProp/collectionProp/stringProp") == (
        "ERROR_token" if kind == "string" else '"ERROR_token"')


def _check_scripts(kind: str, guard: ET.Element, extractor: ET.Element, export: ET.Element) -> None:
    source = prop(extractor, "Scope.variable")
    before, after = prop(guard, "script"), prop(export, "script")
    assert before.index("prev.isSuccessful()") < before.index("prev.getResponseData()")
    assert before.index("bytes.length > 1048576") < before.index("UTF_8.newDecoder().decode")
    assert "CharacterCodingException" in before and f"vars.remove('{source}')" in after
    assert "bytes.remaining() > 65536" in after and "text.length() > 65536" in after
    assert "!= '1'" in after and "if (!ok) log.warn" in after and "text.isEmpty()" in after
    assert prop(export, "parameters").split()[0] == "token"
    for forbidden in ("setSuccessful", "getResponseDataAsString", "Base64", "${", "$.record"):
        assert forbidden not in before + after
    if kind == "string":
        assert "text.indexOf" in after and "quoted.substring(1, quoted.length() - 1)" in after
    elif kind == "number":
        assert "Math.abs(scale) > 65536" in after and native._NUMBER in after
    else:
        assert native._INTEGER in after


def test_numeric_patterns_are_ascii_and_require_whole_valid_json_literals() -> None:
    for token in ("00", "01", ".5", "5.", "+3", "NaN", "Infinity", "1e", "1,2", "2\n", "٣"):
        assert not re.fullmatch(native._NUMBER, token)
    for token in ("0", "-1", "1E+3", "-0.20e-5"):
        assert re.fullmatch(native._NUMBER, token)
    assert re.fullmatch(native._INTEGER, "-123") and not re.fullmatch(native._INTEGER, "1.5")


@pytest.mark.parametrize("token,valid", [
    ("1e100000", False), ("1e-100000", False), ("1e65536", True),
    ("1.10e65538", True), ("1.10e-65535", False), ("1.10e30", True),
])
def test_exponent_is_checked_against_fraction_length_without_expansion(token: str,
                                                                       valid: bool) -> None:
    tree, _ = _attach(_plan(kind="number"))
    _, formatter = tree.iter("JSR223PostProcessor")
    emitted = prop(formatter, "script")
    assert "number.group(1)?.length()" in emitted
    assert "scale -= Integer.parseInt(number.group(2)" in emitted
    assert "Math.abs(scale) > 65536" in emitted and "NumberFormatException" in emitted
    match = re.fullmatch(native._NUMBER, token)
    assert match and (abs(len(match[1] or "") - int(match[2] or 0)) <= 65536) == valid


def test_null_does_not_alias_empty_or_legitimate_error_text() -> None:
    plan = _plan()
    model = plan.runtime
    assert model is not None
    model = replace(model, extractors=({**model.extractors[0], "allow_empty": True},))
    tree, _ = _attach(replace(plan, runtime=model))
    extractor, = tree.iter("JSONPostProcessor")
    guard, formatter = tree.iter("JSR223PostProcessor")
    default = prop(extractor, "JSONPostProcessor.defaultValues")
    assert default == "${" + native._MISSING + "}"
    assert f"vars.put('{native._MISSING}', Character.toString(Character.MIN_HIGH_SURROGATE))" in (
        prop(guard, "script"))
    script = prop(formatter, "script")
    assert script.index("newEncoder()") < script.index("vars.put(name, text)") < script.index(
        "ok = true")
    assert "ERROR_token" not in script and "text.isEmpty()" not in script


def test_mixed_business_plan_reuses_existing_first_action_and_preserves_strict_variable() -> None:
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
        "UserParameters", "JSR223PreProcessor"]
    loc = next(r["locator"] for r in build.source_map if r["kind"] == "variable" and
               r["entity_id"] == "v2")
    assert resolve_path(root, loc["component_path"]).tag == "JSR223PreProcessor"


def test_two_extractors_share_one_guard_and_panel_but_clean_up_only_on_last_export() -> None:
    plan = _plan()
    model = plan.runtime
    assert model is not None
    other = {**model.variables[0], "id": "v2", "name": "other",
             "source": {"kind": "extracted", "extractor_id": "e2"}}
    producer, consumer = model.requests
    body = RuntimeTemplate(("[", RuntimeSlot("b1", "v1", "json"), ",",
                            RuntimeSlot("b2", "v2", "json"), "]"))
    model = replace(model, variables=(*model.variables, other),
                    extractors=(*model.extractors, {**model.extractors[0], "id": "e2"}),
                    requests=(producer, replace(consumer, body=body)))
    tree, _ = _attach(replace(plan, runtime=model))
    assert len(list(tree.iter("UserParameters"))) == 2  # Iteration + producer attempt.
    assert len(list(tree.iter("JSONPostProcessor"))) == 2
    _, first, last = tree.iter("JSR223PostProcessor")
    cleanup = f"vars.remove('{native._SOURCE}')"
    assert cleanup not in prop(first, "script") and cleanup in prop(last, "script")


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
