"""Editable UDV constants and inputs; no snapshot, generator or hidden formatter."""

import random
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace

import pytest

from har2load.domain import JSONValue
from har2load.generation_types import RequestPlan
from har2load.jmeter import JMeterGenerator
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_runtime import assert_blocked, plan, prop, root, variable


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


@pytest.mark.parametrize("value", ["visible", "ERROR_token", "雪\t\r\n<&"])
def test_native_input_consumer_references_the_actual_udv_key(value: str) -> None:
    candidate = text_plan(external(value, key="OPERATOR_INPUT"))
    before = deepcopy(candidate)
    tree = root(candidate)
    sampler, = tree.iter("HTTPSamplerProxy")
    key, = tree.findall(".//TestPlan/elementProp/collectionProp/elementProp")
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
def test_compatible_declarations_share_one_editable_input(second_value):
    candidate = text_plan(external("shared", "KEY"))
    other = {**external(second_value, "KEY"), "id": "v2", "name": "other"}
    model = candidate.runtime
    assert model is not None
    build = JMeterGenerator().generate(replace(candidate, runtime=replace(
        model, variables=(*model.variables, other))))
    assert build.status == "generated", build.diagnostics
    tree = ET.fromstring(build.files["jmeter/scenario.jmx"])
    row, = tree.findall(".//TestPlan/elementProp/collectionProp/elementProp")
    assert (prop(row, "Argument.name"), prop(row, "Argument.value")) == ("KEY", "shared")
    locators = [(r["entity_id"], r["locator"]["argument_name"]) for r in build.source_map
                if r["kind"] == "variable"]
    assert sorted(locators) == [("v1", "KEY"), ("v2", "KEY")]


@pytest.mark.parametrize("value,kind,expected", [("literal", "string", "literal"),
                                                  (True, "boolean", "true"), (7, "integer", "7")])
def test_literal_is_native_data_and_consumer_does_not_repeat_value(value, kind, expected):
    candidate = text_plan({**variable({"kind": "literal", "value": value}), "value_type": kind})
    tree = root(candidate)
    row, = tree.findall(".//TestPlan/elementProp/collectionProp/elementProp")
    assert (prop(row, "Argument.name"), prop(row, "Argument.value")) == ("token", expected)
    assert tree.findtext(".//HTTPSamplerProxy//*[@name='Argument.value']") == "${token}"
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
