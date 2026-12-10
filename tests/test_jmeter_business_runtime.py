"""Declared UC geometry must survive native correlation without an initializer sample."""

import xml.etree.ElementTree as ET
from dataclasses import replace

from har2load.domain import JSONValue
from har2load.generation_types import RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from tests.test_jmeter_runtime import prop, resolve_path


def _layout(candidate: RequestPlan, prerequisites: int = 0) -> RequestPlan:
    ids = [r.id for r in candidate.requests]
    layout: dict[str, JSONValue] = {
        "uc_id": "UC1", "name": "ProcessOrder", "prerequisites": ids[:prerequisites],
        "steps": [{"id": "submit", "name": "Submit", "controller": "SC",
                   "exchange_ids": ids[prerequisites:], "substeps": []}]}
    return replace(candidate, jmeter_layout=layout)


def test_prerequisite_produces_native_export_before_business_consumer() -> None:
    from tests.test_jmeter_json_extractor import _plan

    build = JMeterGenerator().generate(_layout(_plan(), prerequisites=1))
    assert build.status == "generated", build.diagnostics
    tree = ET.fromstring(build.files[ARTIFACT])
    assert not any(n.tag.startswith("JSR223") or n.tag == "TestAction" for n in tree.iter())
    debug = tree.find(".//ThreadGroup/..")
    assert debug is not None
    branch = debug[list(debug).index(debug.find("ThreadGroup")) + 1]
    assert [n.tag for n in branch[::2]] == ["HTTPSamplerProxy", "ModuleController", "DebugSampler"]
    extractor, = branch[1].iter("JSONPostProcessor")
    assert prop(extractor, "JSONPostProcessor.referenceNames") == "token"
    binding, = [r["locator"] for r in build.source_map if r["kind"] == "binding"]
    consumer = resolve_path(tree, binding["component_path"], binding["request_exchange_id"])
    assert consumer.findtext(".//*[@name='Argument.value']") == '{"x":"${token}"}'
