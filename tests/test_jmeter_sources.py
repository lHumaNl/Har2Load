"""Editable UDV constants and inputs; no snapshot, generator or hidden formatter."""

import random
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace

import pytest

from har2load.domain import JSONValue
from har2load.generation_types import RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_environment import panels
from tests.test_jmeter_hosts import assert_empty_plan_udv
from tests.test_jmeter_runtime import assert_blocked, plan, prop, resolve_path, root, variable


def external(value: str | None = None, key: str = "token") -> dict[str, JSONValue]:
    source: dict[str, JSONValue] = {"kind": "external", "key": key, "allow_empty": False}
    if value is not None:
        source["initial_value"] = value
    return variable(source)


def text_plan(declaration: dict[str, JSONValue]) -> RequestPlan:
    candidate = plan(declaration)
    model = candidate.runtime
    assert model is not None
    native = replace(candidate.requests[0], body=b"capture", body_kind="text",
                     headers=(("Content-Type", "text/plain"),))
    template = replace(model.requests[0], body=RuntimeTemplate((RuntimeSlot("b1", "v1", "text"),)),
                       headers=(("Content-Type", RuntimeTemplate(("text/plain",))),))
    return replace(candidate, requests=(native,), runtime=replace(model, requests=(template,)))


def _single_input(tree: ET.Element, label: str = "UDV Inputs") -> ET.Element:
    assert_empty_plan_udv(tree)
    assert [n.get("testname") for n in tree.findall("./hashTree/hashTree/Arguments")] == [
        "UDV Target", "UDV Base", label]
    panel = resolve_path(tree, ["Test Plan", label])
    row, = panel.findall("collectionProp/elementProp")
    return row


@pytest.mark.parametrize("value", ["visible", "ERROR_token", "雪\t\r\n<&"])
def test_native_input_consumer_references_the_actual_udv_key(value: str) -> None:
    candidate = text_plan(external(value, key="OPERATOR_INPUT"))
    before = deepcopy(candidate)
    tree = root(candidate)
    sampler, = tree.iter("HTTPSamplerProxy")
    key = _single_input(tree)
    assert prop(key, "Argument.name") == "OPERATOR_INPUT"
    assert prop(key, "Argument.value") == value
    assert sampler.findtext(".//*[@name='Argument.value']") == "${OPERATOR_INPUT}"
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
    assert candidate == before


@pytest.mark.parametrize("declaration", [
    external(), external(""), external("${untrusted}"), external(r"a\b"),
    external("\x00"), external("\ud800"), external("ok", "__jm__DebugTG__idx"),
    {**external("ok"), "scope": "request", "reset": "before_request",
     "initialize": {"event": "before_request", "exchange_id": "r1"}},
])
def test_unrepresentable_input_is_not_silently_seeded_or_reset(declaration):
    build = JMeterGenerator().generate(text_plan(declaration))
    assert_blocked(build)
    assert "untrusted" not in repr(build.diagnostics) + repr(build.metadata)


@pytest.mark.parametrize("source", [
    {"kind": "generated", "generator": "integer", "minimum": -(2**63), "maximum": 2**63-1},
    {"kind": "generated", "generator": "string", "length": 4096, "alphabet": "abc"},
    {"kind": "generated", "generator": "uuid"},
    {"kind": "generated", "generator": "utc_datetime", "offset_seconds": 0, "format": "iso8601"},
    {"kind": "generated", "generator": "utc_date_range", "minimum": "0001-01-01",
     "maximum": "9999-12-31", "format": "iso8601"},
])
def test_generated_variables_block_without_drawing_at_preparation(source, monkeypatch):
    monkeypatch.setattr(random, "Random", lambda *a, **k: pytest.fail("unexpected draw"))
    result = JMeterGenerator().generate(text_plan(variable(source)))
    assert_blocked(result)
    assert any(d.code == "JMETER_NATIVE_SOURCE_UNSUPPORTED" for d in result.diagnostics)


def test_conflicting_native_seeds_cannot_publish_half_a_plan() -> None:
    candidate = text_plan(external("first"))
    model = candidate.runtime
    assert model is not None
    other = {**external("second"), "id": "v2", "name": "other"}
    model = replace(model, variables=(*model.variables, other))
    assert_blocked(JMeterGenerator().generate(replace(candidate, runtime=model)))


@pytest.mark.parametrize("second_value", [None, "shared"])
@pytest.mark.parametrize("sensitive", [None, "v1", "v2"])
def test_compatible_declarations_share_one_editable_input(
    second_value: str | None, sensitive: str | None,
) -> None:
    candidate = text_plan({**external("shared", "KEY"), "sensitive": sensitive == "v1"})
    other = {**external(second_value, "KEY"), "id": "v2", "name": "other",
             "sensitive": sensitive == "v2"}
    assert candidate.runtime is not None
    model = replace(candidate.runtime, variables=(*candidate.runtime.variables, other))
    build = JMeterGenerator().generate(replace(candidate, runtime=model))
    assert build.status == "generated", build.diagnostics
    tree = ET.fromstring(build.files[ARTIFACT])
    label = "UDV Secrets" if sensitive else "UDV Inputs"
    row = _single_input(tree, label)
    assert prop(row, "Argument.name") == "KEY" and prop(row, "Argument.value") == "shared"
    assert tree.findtext(".//HTTPSamplerProxy//*[@name='Argument.value']") == "${KEY}"
    for kind in ("initialize", "variable"):
        locators = {r["entity_id"]: r["locator"] for r in build.source_map if r["kind"] == kind}
        assert locators == dict.fromkeys(("v1", "v2"), {
            "component_path": ["Test Plan", label], "element_type": "Arguments",
            "argument_name": "KEY"})


@pytest.mark.parametrize("value,kind,expected", [("literal", "string", "literal"),
                                                  (True, "boolean", "true"), (7, "integer", "7")])
def test_literal_is_native_data_and_consumer_does_not_repeat_value(
    value: JSONValue, kind: str, expected: str,
) -> None:
    candidate = text_plan({**variable({"kind": "literal", "value": value}), "value_type": kind})
    tree = root(candidate)
    row = _single_input(tree)
    assert (prop(row, "Argument.name"), prop(row, "Argument.value")) == ("token", expected)
    assert tree.findtext(".//HTTPSamplerProxy//*[@name='Argument.value']") == "${token}"
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())


def test_source_panels_follow_custom_settings_and_precede_defaults() -> None:
    literal = {**variable({"kind": "literal", "value": "雪\t\r\n<&"}), "sensitive": True}
    candidate = text_plan(literal)
    assert candidate.runtime is not None
    other = {**external("plain", "KEY"), "id": "v2", "name": "other"}
    model = replace(candidate.runtime, variables=(other, literal))
    generator = JMeterGenerator(udv_groups={"Transport": ["encoding"]})
    build = generator.generate(replace(candidate, runtime=model))
    assert build.status == "generated", build.diagnostics
    tree = ET.fromstring(build.files[ARTIFACT])
    assert_empty_plan_udv(tree)
    assert [n.get("testname") for n in tree[0][1][::2]][:6] == [
        "UDV Target", "UDV Base", "UDV Transport", "UDV Secrets", "UDV Inputs",
        "HTTP Request Defaults"]
    groups = panels(tree)
    assert groups["UDV Secrets"] == {"token": "雪\t\r\n<&"}
    assert groups["UDV Inputs"] == {"KEY": "plain"}
    assert groups["UDV Transport"] == {"encoding": "UTF-8"}
    assert tree.findtext(".//HTTPSamplerProxy//*[@name='Argument.value']") == "${token}"


@pytest.mark.parametrize("groups", [
    {"Secrets": ["encoding"]}, {"Inputs": ["mainHost"]}, {"Base": ["KEY"]}, {"Other": ["token"]},
])
def test_custom_settings_cannot_impersonate_panels_or_move_sources(
    groups: dict[str, list[str]],
) -> None:
    candidate = text_plan({**external("private", "KEY"), "sensitive": True})
    build = JMeterGenerator(udv_groups=groups).generate(candidate)
    assert_blocked(build)
    assert [d.code for d in build.diagnostics] == ["JMETER_UDV_GROUP_INVALID"]
    assert "private" not in repr(build.diagnostics)
