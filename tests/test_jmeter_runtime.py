"""Synthetic plans shared by target tests; no JMeter or Groovy execution."""

import socket
import subprocess
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace

import pytest

from har2load.domain import JSONValue
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan, TargetBuild
from har2load.jmeter import JMeterGenerator
from har2load.runtime_types import RuntimePlan, RuntimeRequest, RuntimeSlot, RuntimeTemplate

ARTIFACT = "jmeter/scenario.jmx"


def variable(source: dict[str, JSONValue] | None = None) -> dict[str, JSONValue]:
    return {"id": "v1", "name": "token", "value_type": "string", "scope": "iteration",
            "reset": "iteration_start", "initialize": {"event": "iteration_start"},
            "source": source or {"kind": "literal", "value": "safe"},
            "purpose": "Synthetic test", "sensitive": False}


def extractor(dialect: str = "boundary_v1") -> dict[str, JSONValue]:
    selector: dict[str, JSONValue] = {"dialect": dialect, "left": "[", "right": "]"}
    if dialect == "json_path_subset_v1":
        selector = {"dialect": dialect, "expression": '$["a.b"][0]'}
    return {"id": "e1", "exchange_id": "r1", "area": "response_body", "selector": selector,
            "cardinality": "exactly_one", "allow_empty": False,
            "on_failure": "mark_error_and_continue"}


def plan(value: dict[str, JSONValue] | None = None) -> RequestPlan:
    request = NativeRequest("r1", "g1", "POST", "https://example.invalid/a?q=x",
                            (("Content-Type", "application/json"),), b'{"x":"old"}', "json")
    runtime = RuntimeRequest("r1", RuntimeTemplate((request.url,)),
                             (("Content-Type", RuntimeTemplate(("application/json",))),),
                             RuntimeTemplate(('{"x":', RuntimeSlot("b1", "v1", "json"), '}')))
    return RequestPlan((request,), (NativeGroup("g1", "Safe", ("r1",)),),
                       runtime=RuntimePlan((value or variable(),), (), (runtime,)))


def correlation(dialect: str = "json_path_subset_v1", scope: str = "iteration") -> RequestPlan:
    declaration = variable({"kind": "extracted", "extractor_id": "e1"})
    declaration.update(initialize={"event": "after_response", "exchange_id": "r1"},
                       scope=scope, reset=scope + "_start")
    candidate = plan(declaration)
    assert candidate.runtime is not None
    producer = replace(candidate.runtime.requests[0], body=RuntimeTemplate(('"producer"',)))
    consumer = replace(candidate.runtime.requests[0], id="r2")
    requests = (*candidate.requests, replace(candidate.requests[0], id="r2"))
    return replace(candidate, requests=requests,
                   groups=(NativeGroup("g1", "Safe", ("r1", "r2")),),
                   runtime=replace(candidate.runtime, extractors=(extractor(dialect),),
                                   requests=(producer, consumer)))


def root(candidate: RequestPlan) -> ET.Element:
    result = JMeterGenerator().generate(candidate)
    assert result.status == "generated", result.diagnostics
    return ET.fromstring(result.files[ARTIFACT])


def prop(node: ET.Element, name: str) -> str:
    child = node.find(f"stringProp[@name='{name}']")
    assert child is not None
    return child.text or ""


def resolve_path(tree: ET.Element, path: list[str], exchange_id: str | None = None) -> ET.Element:
    branch = tree.find("hashTree")
    element = tree
    for name in path:
        assert branch is not None
        pairs = zip(branch[::2], branch[1::2], strict=True)
        (element, branch), = [(n, t) for n, t in pairs if n.get("testname") == name
                              and (not exchange_id or n.tag != "HTTPSamplerProxy"
                                   or exchange_id in (n.findtext("*[@name='Har2Load.exchange_id']"),
                                                      n.findtext("*[@name='TestPlan.comments']")))]
    return element


def assert_blocked(build: TargetBuild) -> None:
    assert build.status == "blocked" and not build.files and not build.source_map
    assert any(d.target == "jmeter" and d.severity == "error" for d in build.diagnostics)


def test_native_generation_is_deterministic_offline_and_leaves_plan_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_jmeter_json_extractor import _plan

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("External I/O during preparation")

    candidate = _plan()
    before = deepcopy(candidate)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr("os.getenv", forbidden)
    result = JMeterGenerator().generate(candidate)
    assert result.status == "generated", result.diagnostics
    assert result.metadata["execution"] == result.metadata["native_validation"] == "not_run"
    assert result == JMeterGenerator().generate(candidate) and before == candidate
    tree = ET.fromstring(result.files[ARTIFACT])
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
    _, = tree.iter("JSONPostProcessor")


@pytest.mark.parametrize("unsupported", ["boundary", "cookie", "unowned", "topology"])
def test_no_partial_output_or_captured_fallback(unsupported: str) -> None:
    from tests.test_jmeter_json_extractor import _plan

    candidate = _plan()
    model = candidate.runtime
    assert model is not None
    if unsupported == "topology":
        model = replace(model, requests=model.requests[:-1])
    elif unsupported == "unowned":
        model = replace(model, extractors=(*model.extractors, {**extractor(), "id": "unused"}))
    else:
        record = extractor()
        if unsupported == "cookie":
            record.update(area="response_cookies", selector={"dialect": "name_v1", "name": "id"})
        model = replace(model, extractors=(record,))
    assert_blocked(JMeterGenerator().generate(replace(candidate, runtime=model)))
