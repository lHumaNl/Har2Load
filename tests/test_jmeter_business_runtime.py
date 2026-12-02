"""Synthetic structural checks; never compile Groovy or execute a JMeter plan."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter, jmeter_business_runtime, jmeter_extensions
from har2load import jmeter_runtime as runtime
from har2load.domain import JSONValue
from har2load.generation_types import MAX_GENERATED_BYTES, RequestPlan
from tests.test_jmeter_extensions import block, helper
from tests.test_jmeter_runtime import config, correlation, plan, prop, resolve_path, variable

type _Row = dict[str, JSONValue]


def _layout(candidate: RequestPlan, prerequisites: int = 0) -> RequestPlan:
    ids = [r.id for r in candidate.requests]
    layout: _Row = {"uc_id": "UC1", "name": "ProcessOrder", "prerequisites": ids[:prerequisites],
                    "steps": [{"id": "submit", "name": "Submit", "controller": "SC",
                               "exchange_ids": ids[prerequisites:], "substeps": []}]}
    return replace(candidate, jmeter_layout=layout)


def _attach(candidate: RequestPlan, prerequisites: int = 0) -> tuple[ET.Element, list[_Row]]:
    build = jmeter.JMeterGenerator().generate(_layout(candidate, prerequisites))
    assert build.status == "generated", build.diagnostics
    return ET.fromstring(build.files[jmeter.ARTIFACT]), list(build.source_map)


def _named(tree: ET.Element, tag: str, name: str) -> ET.Element:
    return next(node for node in tree.iter(tag) if node.get("testname") == name)


def test_initializer_is_a_zero_pause_before_prerequisite_and_module() -> None:
    candidate = correlation()
    initial = {**variable({"kind": "generated", "generator": "uuid"}), "id": "v2", "name": "runId"}
    model = replace(candidate.runtime, variables=(initial, *candidate.runtime.variables))
    tree, rows = _attach(replace(candidate, runtime=model), prerequisites=1)
    debug = tree.find(".//TestAction/..")
    assert debug is not None
    assert [n.tag for n in debug[::2]] == [
        "TestAction", "HTTPSamplerProxy", "ModuleController", "DebugSampler"]
    action, branch = debug[:2]
    assert action.attrib["guiclass"] == "TestActionGui"
    assert [(p.tag, p.get("name"), p.text) for p in action] == [
        ("intProp", "ActionProcessor.target", "0"), ("intProp", "ActionProcessor.action", "1"),
        ("stringProp", "ActionProcessor.duration", "0")]
    assert not list(tree.iter("JSR223Sampler"))
    assert len(branch) == 2 and branch[0].tag == "JSR223PreProcessor"
    assert config(branch[0])["event"] == "iteration_start"
    assert branch[0].get("testname") == "runId <<< JSR223 PreProcessor"
    locator = next(r["locator"] for r in rows
                   if r["kind"] == "initialize" and r["entity_id"] == "v2")
    assert resolve_path(tree, locator["component_path"]) is branch[0]
    assert locator["element_type"] == branch[0].tag and "request_exchange_id" not in locator


def test_request_names_follow_declared_producers_not_bindings_resets_or_opaque_source() -> None:
    candidate = correlation()
    model = candidate.runtime
    placement = {"event": "after_response", "exchange_id": "r1"}
    authored = {**variable({"kind": "agent_code", "behavior_id": "behavior"}),
                "id": "v2", "name": "jobId", "initialize": placement}
    another = {**authored, "id": "v3", "name": "queueId"}
    producer = {**block("vars.put('notDeclared', 'opaque')"), "outputs": ["v3", "v2"],
                "placement": placement, "helper_calls": ["helper"]}
    model = replace(model, variables=(authored, another, *model.variables), blocks=(producer,),
                    helpers=(helper(),))
    tree, rows = _attach(replace(candidate, runtime=model))
    produced = _named(tree, "JSR223PostProcessor", "token,queueId,jobId <<< JSR223 PostProcessor")
    assert not list(tree.iter("JSONPostProcessor"))
    assert len(tree.findall(".//JSR223PreProcessor[@testname='Prepare request']")) == 2
    assert _named(tree, "JSR223PostProcessor", "Process response") is not produced
    assert _named(tree, "JSR223PreProcessor", "Reset iteration state") is not produced
    _assert_shared_maps(tree, rows, produced)
    setup, = tree.iter("JSR223Sampler")
    assert prop(setup, "script") == jmeter_extensions.SETUP_SCRIPT
    assert config(setup)["extensions"]["blocks"][0]["source"] == producer["source"]


def _assert_shared_maps(tree: ET.Element, rows: list[_Row], produced: ET.Element) -> None:
    for row in rows:
        locator = row["locator"]
        node = resolve_path(tree, locator["component_path"], locator.get("request_exchange_id"))
        assert locator["element_type"] == node.tag
        if row["kind"] in {"code_block", "helper_call", "reset_outputs", "extractor"}:
            assert node is produced and locator["request_exchange_id"] == "r1"
        elif row["kind"] == "helper_definition":
            assert node.tag == "JSR223Sampler"


def test_duplicate_endpoints_still_resolve_each_request_scoped_reset() -> None:
    candidate = correlation()
    scoped = {**variable(), "id": "v2", "name": "requestValue", "scope": "request",
              "reset": "before_request", "initialize": {"event": "before_request",
                                                        "exchange_id": "r1"}}
    model = replace(candidate.runtime, variables=(*candidate.runtime.variables, scoped))
    tree, rows = _attach(replace(candidate, runtime=model))
    samplers = list(tree.iter("HTTPSamplerProxy"))
    assert samplers[0].get("testname") == samplers[1].get("testname")
    locator = next(r["locator"] for r in rows if r["kind"] == "reset" and r["entity_id"] == "v2")
    assert locator["additional_request_exchange_ids"] == ["r1", "r2"]
    for path, eid in zip(locator["additional_component_paths"],
                         locator["additional_request_exchange_ids"], strict=True):
        pre = resolve_path(tree, path, eid)
        assert pre.tag == "JSR223PreProcessor" and config(pre)["request"]["id"] == eid
    assert resolve_path(tree, locator["component_path"], "r1").get("testname") == (
        "requestValue <<< JSR223 PreProcessor")


@pytest.mark.parametrize("tag,name", [("HTTPSamplerProxy", "Prepare request"),
                                      ("ThreadGroup", "Flow Control Action")])
def test_new_labels_cannot_collide_with_other_component_types_in_same_branch(
    tag: str, name: str,
) -> None:
    candidate = plan()
    root, maps = jmeter._document(_layout(candidate), legacy_sampler_labels=False,
                                  include_query=False, argument_mode="raw")
    parent = root.find(f".//{tag}/..")
    i = next(i for i, node in enumerate(parent) if node.tag == tag)
    jmeter._component(parent[i + 1], "GenericController", "LogicControllerGui", name)
    configs = runtime.prepare(candidate.runtime, MAX_GENERATED_BYTES)
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_BUSINESS_RUNTIME_NAME_COLLISION$"):
        jmeter_business_runtime.attach(root, candidate.runtime, configs, maps)


def test_legacy_and_authored_layout_keep_identical_fused_scripts_and_configurations() -> None:
    candidate = correlation()
    legacy = jmeter.JMeterGenerator().generate(candidate)
    tree = ET.fromstring(legacy.files[jmeter.ARTIFACT])
    business, _ = _attach(candidate, prerequisites=1)

    def scripts(root: ET.Element) -> dict[tuple[str, str], tuple[str, str]]:
        return {(cfg["event"], (cfg["request"] or {}).get("id", "")):
                (prop(node, "script"), prop(node, "parameters"))
                for node in root.iter() if node.tag.startswith("JSR223")
                for cfg in [config(node)]}

    assert scripts(tree) == scripts(business)


def test_duplicate_exported_names_block_without_partial_artifacts() -> None:
    candidate = plan()
    model = replace(candidate.runtime, variables=(variable(), {**variable(), "id": "different"}))
    build = jmeter.JMeterGenerator().generate(_layout(replace(candidate, runtime=model)))
    assert build.status == "blocked" and not build.files and not build.source_map
    assert {d.code for d in build.diagnostics} == {"JMETER_BUSINESS_RUNTIME_NAME_COLLISION"}


def _ordered_outputs_plan() -> RequestPlan:
    candidate = correlation()
    token = candidate.runtime.variables[0]
    scalar = {**token, "id": "v2", "name": "taskId"}
    code = {**token, "id": "v3", "name": "jobId",
            "source": {"kind": "agent_code", "behavior_id": "behavior"}}
    extra = {**code, "id": "v4", "name": "queueId"}
    producer = {**block(), "placement": token["initialize"], "outputs": ["v4", "v3"]}
    model = replace(candidate.runtime, variables=(token, scalar, code, extra), blocks=(producer,))
    return _layout(replace(candidate, runtime=model))


def test_variable_order_only_changes_scalar_display_and_its_locator() -> None:
    candidate = _ordered_outputs_plan()
    tree, rows = jmeter._document(candidate, legacy_sampler_labels=False, include_query=False,
                                  argument_mode="raw")
    configs = runtime.prepare(candidate.runtime, MAX_GENERATED_BYTES)
    jmeter_business_runtime.attach(tree, candidate.runtime, configs, rows,
                                  variable_order=("v3", "v2", "v4", "v1"))
    post = _named(tree, "JSR223PostProcessor",
                  "taskId,token,queueId,jobId <<< JSR223 PostProcessor")
    assert prop(post, "parameters") == configs["after_response", "r1"]
    assert prop(post, "script") == runtime.SCRIPT
    _assert_shared_maps(tree, rows, post)
    unchanged, _ = _attach(candidate)
    _named(unchanged, "JSR223PostProcessor", "token,taskId,queueId,jobId <<< JSR223 PostProcessor")


@pytest.mark.parametrize("order", [(), ("v1", "v2"), ("v1", "v1", "v3", "v4"),
                                   ("v1", "v2", "v3", "unknown"), ("v1", "v2", "v3", "v4", "v1")])
def test_variable_order_rejects_non_permutations(order: tuple[str, ...]) -> None:
    model = _ordered_outputs_plan().runtime
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        jmeter_business_runtime._output_names(model, variable_order=order)
