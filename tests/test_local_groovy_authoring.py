"""Synthetic structural checks; authored text is data, never an executable fixture."""

import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from typing import cast

import pytest

from har2load import jmeter
from har2load import jmeter_local_groovy as local
from har2load.domain import Har2LoadError, JSONValue
from har2load.extension_runtime import capability_diagnostics
from har2load.extensions import LOCAL_GROOVY_ABI, TargetExtensions
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_types import RuntimePlan, RuntimeRequest, RuntimeTemplate
from tests.test_extensions import block, grouping, helper, obj, variable

type Row = dict[str, JSONValue]
SOURCE = "\t// <&> é\r\nvars prev sampler { !!\r"


def stored(identifier: str, **fields: JSONValue) -> Row:
    record = block(id=identifier, behavior_id=identifier, runtime_abi=LOCAL_GROOVY_ABI,
                   source=SOURCE, failure_policy="author_managed",
                   failed_input_policy="author_managed", reset_outputs=False, **fields)
    container = TargetExtensions.empty()
    TargetExtensions.apply_operation(container, {"op": "upsert_code_block", "block": record},
                                     "synthetic", allow_runtime_abi=True)
    return cast(list[Row], container["blocks"])[0]


def model() -> RuntimePlan:
    first = stored("first", order=1, outputs=["beta", "alpha"])
    second = stored("second", order=2, inputs=["beta"])
    post = stored("post", placement={"event": "after_response", "exchange_id": "ex_b"})
    requests = tuple(RuntimeRequest(e, RuntimeTemplate(("/",)), (), None) for e in ("ex_a", "ex_b"))
    outputs = tuple(variable(id=v, name=v, source={"kind": "agent_code", "behavior_id": "first"})
                    for v in ("alpha", "beta"))
    return RuntimePlan(outputs, (), requests, (post, second, first))


def document() -> tuple[ET.Element, list[Row]]:
    root = ET.Element("jmeterTestPlan")
    _, parent = jmeter._component(ET.SubElement(root, "hashTree"), "TestPlan", "gui", "Plan")
    maps: list[Row] = []
    for exchange in ("ex_a", "ex_b"):
        sampler, children = jmeter._component(parent, "HTTPSamplerProxy", "gui", "Duplicate label")
        jmeter._property(sampler, "TestPlan.comments", "not a stable identity")
        jmeter._component(children, "JSONPostProcessor", "gui", "Existing native extractor")
        maps.append({"kind": "request", "entity_id": exchange, "artifact": jmeter.ARTIFACT,
                     "locator": {"component_path": ["Plan", "Duplicate label"],
                                 "element_type": sampler.tag, "request_exchange_id": exchange}})
    return root, maps


def test_offline_order_and_verbatim_source(monkeypatch: pytest.MonkeyPatch) -> None:
    root, maps = document()
    plan = model()
    before = deepcopy(plan)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("Preparation attempted execution or external access")

    with monkeypatch.context() as patch:
        for name in ("builtins.compile", "builtins.exec", "builtins.eval", "builtins.open",
                     "subprocess.Popen", "socket.socket"):
            patch.setattr(name, forbidden)
        local.attach(root, plan, maps)
    assert before == plan
    scripts = [n for n in ET.fromstring(jmeter._serialize(root)).iter() if n.tag.startswith("JSR")]
    assert [n.tag for n in scripts] == ["JSR223PreProcessor"] * 2 + ["JSR223PostProcessor"]
    assert scripts[0].get("testname") == "beta,alpha <<< JSR223 PreProcessor"
    assert [n.get("testname") for n in scripts[1:]] == ["Run second", "Run post"]
    assert all(n.findtext("stringProp[@name='script']") == SOURCE for n in scripts)


def test_output_maps_are_declarations_not_generated_resets() -> None:
    root, maps = document()
    local.attach(root, model(), maps)
    assert [m["entity_id"] for m in maps if m["kind"] == "code_block"] == [
        "first", "second", "post"]
    assert {m["kind"] for m in maps} == {"request", "code_block", "variable", "initialize"}
    mapped_outputs = [cast(Row, m["locator"]) for m in maps
                      if m["kind"] in ("variable", "initialize")]
    assert len(mapped_outputs) == 4 and all(m["declaration_id"] == "first" for m in mapped_outputs)
    assert {cast(Row, m["locator"])["request_exchange_id"] for m in maps if m["entity_id"] == "post"
            } == {"ex_b"}


def test_no_jmeter_helper_placement_even_without_blocks() -> None:
    for blocks in ([], [stored("local")]):
        schedule = TargetExtensions.plan({"blocks": blocks, "helpers": []}, grouping())
        assert obj(obj(schedule["targets"])["jmeter"])["helper_placement"] == "not_applicable"


@pytest.mark.parametrize("kind,updates", [
    ("helper", {}), ("block", {"target": "loadrunner", "language": "c"}),
    ("block", {"dependencies": [{"kind": "file", "path": "never-open"}]}),
    ("block", {"helper_calls": ["h"]}), ("block", {"depends_on": ["b"]}),
])
def test_local_abi_is_only_for_independent_jmeter_blocks(kind: str, updates: Row) -> None:
    make = helper if kind == "helper" else block
    declaration = make(runtime_abi=LOCAL_GROOVY_ABI, **updates)
    if kind == "block":
        declaration.update(failure_policy="author_managed", failed_input_policy="author_managed",
                           reset_outputs=False)
    op = "upsert_code_block" if kind == "block" else "upsert_helper"
    with pytest.raises(Har2LoadError, match="Invalid target extension"):
        TargetExtensions.validate_operation({"op": op, kind: declaration})


@pytest.mark.parametrize("changes", [
    {"reset_outputs": True}, {"reset_outputs": 0}, {"failure_policy": "mark_error_and_continue"},
    {"failed_input_policy": "skip_and_mark_outputs"}, {"runtime_abi": "scalar_body_v1"},
])
def test_local_source_has_no_implicit_failure_or_reset_contract(changes: Row) -> None:
    record = block(runtime_abi=LOCAL_GROOVY_ABI, failure_policy="author_managed",
                   failed_input_policy="author_managed", reset_outputs=False)
    assert TargetExtensions.validate_operation({"op": "upsert_code_block", "block": record})
    record.update(changes)
    with pytest.raises(Har2LoadError, match="Invalid target extension"):
        TargetExtensions.validate_operation({"op": "upsert_code_block", "block": record})


def test_per_target_abi_does_not_change_loadrunner() -> None:
    c_block = block(id="c", runtime_abi="scalar_body_v1", target="loadrunner", language="c")
    plan = RuntimePlan((), (), (), (stored("local"), c_block))
    assert not capability_diagnostics(plan, "jmeter")
    assert not capability_diagnostics(plan, "loadrunner")
    plan.blocks[0]["runtime_abi"] = "scalar_body_v1"
    assert [d.code for d in capability_diagnostics(plan, "jmeter")] == [
        "GENERATION_EXTENSION_ABI_REQUIRED"]
    assert not capability_diagnostics(plan, "loadrunner")
    c_block["runtime_abi"] = LOCAL_GROOVY_ABI
    assert [d.code for d in capability_diagnostics(plan, "loadrunner")] == [
        "GENERATION_EXTENSION_ABI_REQUIRED"]


@pytest.mark.parametrize("fault", ["marker", "path", "id", "missing", "extra_script", "prior_map"])
def test_wrong_mappings_and_undeclared_scripts_fail_closed(fault: str) -> None:
    root, maps = document()
    if fault == "marker":
        jmeter._property(next(root.iter("HTTPSamplerProxy")), "Har2Load.exchange_id", "ex_b")
    elif fault == "path":
        cast(Row, maps[0]["locator"])["component_path"] = ["Another branch"]
    elif fault == "id":
        maps[1]["entity_id"] = "ex_a"
    elif fault == "missing":
        maps.pop()
    elif fault == "extra_script":
        jmeter._component(root[0], "JSR223Sampler", "gui", "Unexpected script")
    else:
        maps.append({"kind": "initialize", "entity_id": "alpha"})
    with pytest.raises(RuntimeRejected):
        local.attach(root, model(), maps)


@pytest.mark.parametrize("fault", [
    "wrong_place", "reserved", "name", "digest", "xml", "metasyntax", "order"])
def test_unsafe_declarations_are_never_mapped(fault: str) -> None:
    plan = model()
    if fault == "wrong_place":
        plan.variables[0]["initialize"] = {"event": "after_response", "exchange_id": "ex_b"}
    elif fault == "name":
        plan.variables[0]["name"] = "H2L_private"
    elif fault == "digest":
        plan.blocks[0]["source"] = "// changed"
    elif fault == "xml":
        plan.blocks[0].update(source="x\x01", source_digest=sha256(b"x\x01").hexdigest())
    elif fault == "metasyntax":
        plan.blocks[0].update(source="// ${x}", source_digest=sha256(b"// ${x}").hexdigest())
    elif fault == "order":
        plan.blocks[1]["order"] = 0  # Reads the first block's output before its declared write.
    reserved = frozenset({"alpha"}) if fault == "reserved" else frozenset[str]()
    with pytest.raises(RuntimeRejected):
        local.validate(plan, reserved_names=reserved)


def test_missing_producer_and_extra_helper_do_not_disappear() -> None:
    plan = model()
    with pytest.raises(RuntimeRejected, match="GENERATION_EXTENSION_PRODUCER_UNSUPPORTED"):
        local.validate(replace(plan, blocks=()))
    with pytest.raises(RuntimeRejected, match="JMETER_LOCAL_GROOVY_HELPER_UNSUPPORTED"):
        local.validate(replace(plan, helpers=(helper(runtime_abi="scalar_body_v1"),)))
