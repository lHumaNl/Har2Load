"""Verify exact local script placement; never compile or execute authored source."""

import xml.etree.ElementTree as ET
from dataclasses import replace
from hashlib import sha256

import pytest

from har2load.domain import JSONValue
from har2load.generation_types import RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_runtime import assert_blocked, plan, prop, resolve_path


def block(source: str = "emit('v1', 'fresh')") -> dict[str, JSONValue]:
    return {"id": "block", "target": "jmeter", "language": "groovy", "source": source,
            "source_digest": sha256(source.encode()).hexdigest(), "change_id": "synthetic",
            "runtime_abi": "scalar_body_v1", "behavior_id": "behavior", "order": 0,
            "placement": {"event": "before_request", "exchange_id": "r1"},
            "inputs": [], "outputs": ["v1"], "helper_calls": [], "depends_on": [],
            "dependencies": [], "side_effects": [], "purpose": "Synthetic wrapper",
            "failure_policy": "mark_error_and_continue",
            "failed_input_policy": "skip_and_mark_outputs", "reset_outputs": True}


def helper(identifier: str = "helper", source: str = "return inputs.value") -> dict[str, JSONValue]:
    return {"id": identifier, "target": "jmeter", "language": "groovy", "source": source,
            "source_digest": sha256(source.encode()).hexdigest(), "change_id": "synthetic",
            "runtime_abi": "scalar_body_v1", "namespace": "fixture", "symbol": identifier,
            "parameters": [{"name": "value", "value_type": "string"}], "return_type": "string",
            "depends_on": [], "dependencies": [], "side_effects": [], "purpose": "Synthetic",
            "stateless": True, "thread_safe": True}


def authored(source: str = "emit('v1', 'fresh')") -> RequestPlan:
    """Historical scalar-body ABI fixture used across targets; do not silently upgrade it."""
    candidate = plan()
    assert candidate.runtime is not None
    output = {**candidate.runtime.variables[0],
              "source": {"kind": "agent_code", "behavior_id": "behavior"},
              "initialize": {"event": "before_request", "exchange_id": "r1"}}
    return replace(candidate, runtime=replace(candidate.runtime, variables=(output,),
                                              blocks=(block(source),)))


def local_script(event: str = "before_request") -> RequestPlan:
    source = "// PRIVATE_LOCAL <&>\r\nvars.put('token', 'fresh')\n"
    candidate = authored(source)
    model = candidate.runtime
    assert model is not None
    placement = {"event": event, "exchange_id": "r1"}
    local = {**block(source), "runtime_abi": "jmeter_local_groovy_v1", "placement": placement,
             "failure_policy": "author_managed", "failed_input_policy": "author_managed",
             "reset_outputs": False}
    declaration = {**model.variables[0], "initialize": placement}
    request = replace(model.requests[0], body=RuntimeTemplate(('"static"',)))
    return replace(candidate, runtime=replace(model, blocks=(local,), variables=(declaration,),
                                               requests=(request,)))


@pytest.mark.parametrize(("event", "tag"), [
    ("before_request", "JSR223PreProcessor"), ("after_response", "JSR223PostProcessor")])
def test_local_source_is_the_only_script_and_resolves_to_its_sampler(event: str, tag: str) -> None:
    candidate = local_script(event)
    result = JMeterGenerator().generate(candidate)
    assert result.status == "generated", result.diagnostics
    tree = ET.fromstring(result.files[ARTIFACT])
    node, = [n for n in tree.iter() if n.tag.startswith("JSR223")]
    assert node.tag == tag
    assert prop(node, "script") == candidate.runtime.blocks[0]["source"]
    assert prop(node, "scriptLanguage") == "groovy"
    assert not node.findtext("*[@name='parameters']") and not node.findtext("*[@name='filename']")
    assert not list(tree.iter("SetupThreadGroup")) and not list(tree.iter("TestAction"))
    row, = [r for r in result.source_map if r["kind"] == "code_block"]
    loc = row["locator"]
    assert row["entity_id"] == "block" and loc["request_exchange_id"] == "r1"
    assert resolve_path(tree, loc["component_path"], "r1") is node
    assert not [r for r in result.source_map if r["kind"] in {"reset", "reset_outputs"}]
    assert "PRIVATE_LOCAL" not in repr(result.metadata) + repr(result.diagnostics)


@pytest.mark.parametrize("unsupported", ["old_wrapper", "missing_abi", "helper", "dependency"])
def test_unsupported_abi_and_dependencies_are_not_wrapped_or_dropped(unsupported: str) -> None:
    candidate = local_script()
    model = candidate.runtime
    assert model is not None
    declaration = dict(model.blocks[0])
    if unsupported == "old_wrapper":
        declaration["runtime_abi"] = "scalar_body_v1"
    elif unsupported == "missing_abi":
        del declaration["runtime_abi"]
    elif unsupported == "helper":
        model = replace(model, helpers=(helper(),))
    else:
        declaration["dependencies"] = [{"kind": "file", "path": "never-read"}]
    result = JMeterGenerator().generate(replace(candidate, runtime=replace(
        model, blocks=(declaration,))))
    assert_blocked(result)
    assert "PRIVATE_LOCAL" not in repr(result.diagnostics)


def test_native_extractor_and_independent_local_writer_keep_distinct_source_and_bindings():
    from tests.test_jmeter_json_extractor import _plan

    candidate = _plan()
    model = candidate.runtime
    assert model is not None
    declaration = local_script("after_response").runtime.blocks[0]
    source = "vars.put('copy', vars.get('token'))"
    local = {**declaration, "inputs": ["v1"], "outputs": ["v2"], "source": source,
             "source_digest": sha256(source.encode()).hexdigest()}
    var = {**model.variables[0], "id": "v2", "name": "copy",
           "source": {"kind": "agent_code", "behavior_id": "behavior"}}
    native = replace(candidate.requests[1], body_kind="text", body=b"recorded",
                     headers=(("Content-Type", "text/plain"),))
    producer, consumer = model.requests
    consumer = replace(consumer, headers=(("Content-Type", RuntimeTemplate(("text/plain",))),),
                       body=RuntimeTemplate((RuntimeSlot("b1", "v1", "text"), ":",
                                             RuntimeSlot("b2", "v2", "text"))))
    result = JMeterGenerator().generate(replace(candidate, requests=(candidate.requests[0], native),
        runtime=replace(model, variables=(*model.variables, var), blocks=(local,),
                        requests=(producer, consumer))))
    assert result.status == "generated", result.diagnostics
    tree = ET.fromstring(result.files[ARTIFACT])
    node, = [n for n in tree.iter() if n.tag.startswith("JSR223")]
    assert node.tag == "JSR223PostProcessor" and prop(node, "script") == source
    post, = tree.iter("JSONPostProcessor")
    branch = next(b for b in tree.iter("hashTree") if post in b)
    assert list(branch).index(post) < list(branch).index(node)
    _, dest = tree.iter("HTTPSamplerProxy")
    assert dest.findtext(".//*[@name='Argument.value']") == "${token}:${copy}"
