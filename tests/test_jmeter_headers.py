"""Bounded header extraction must neither fall back to scripts nor weaken cardinality."""

from dataclasses import replace

import pytest

from har2load.generation_types import RequestPlan
from har2load.jmeter import JMeterGenerator
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_runtime import assert_blocked, correlation, extractor, prop, root


def headers(name: str = "X-Token", scope: str = "iteration") -> RequestPlan:
    candidate = correlation(scope=scope)
    assert candidate.runtime is not None
    definition = {**extractor(), "area": "response_headers",
                  "selector": {"dialect": "name_v1", "name": name}}
    return replace(candidate, runtime=replace(candidate.runtime, extractors=(definition,)))


@pytest.mark.parametrize("name", ["PRIVATE_HEADER_NAME", "Set-Cookie"])
@pytest.mark.parametrize("cardinality", ["exactly_one", "occurrence"])
def test_header_selector_blocks_without_a_body_or_script_substitute(name, cardinality):
    candidate = headers(name)
    model = candidate.runtime
    assert model is not None
    definition = {**model.extractors[0], "cardinality": cardinality}
    if cardinality == "occurrence":
        definition["occurrence"] = 2
    build = JMeterGenerator().generate(replace(candidate, runtime=replace(
        model, extractors=(definition,))))
    assert_blocked(build)
    assert name not in repr(build.diagnostics) + repr(build.metadata)


def test_native_header_occurrence_writes_visible_ref_at_the_producer():
    candidate = headers("X-Token")
    model = candidate.runtime
    assert model is not None
    producer, consumer = model.requests
    record = {**model.extractors[0], "cardinality": "occurrence", "occurrence": 2,
              "allow_empty": True}
    body = RuntimeTemplate((RuntimeSlot("b1", "v1", "text"),))
    native = replace(candidate.requests[1], headers=(("Content-Type", "text/plain"),),
                     body_kind="text", body=b"captured")
    consumer = replace(consumer, headers=(("Content-Type", RuntimeTemplate(("text/plain",))),),
                       body=body)
    candidate = replace(candidate, requests=(candidate.requests[0], native),
                        runtime=replace(model, requests=(producer, consumer), extractors=(record,)))
    tree = root(candidate)
    sampler, dest = tree.iter("HTTPSamplerProxy")
    branch = next(b for b in tree.iter("hashTree") if sampler in b)
    node, = branch[list(branch).index(sampler) + 1].iter("RegexExtractor")
    assert prop(node, "RegexExtractor.useHeaders") == "true"
    assert prop(node, "RegexExtractor.refname") == "token"
    assert prop(node, "RegexExtractor.match_number") == "2"
    assert prop(node, "RegexExtractor.default") == "ERROR_token"
    assert dest.findtext(".//*[@name='Argument.value']") == "${token}"
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
