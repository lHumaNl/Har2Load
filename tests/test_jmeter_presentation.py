"""Ordinary plan presentation and source identity, checked without executing JMeter."""

import xml.etree.ElementTree as ET
from dataclasses import replace
from typing import cast

import pytest

from har2load import jmeter, jmeter_presentation, jmeter_udv_groups
from har2load.domain import JSONValue
from tests.test_jmeter_business import _document, _layout, _plan
from tests.test_jmeter_runtime import correlation

_COMMENTS = "stringProp[@name='TestPlan.comments']"
_EXCHANGE = "stringProp[@name='Har2Load.exchange_id']"
_ROUTE = "collectionProp[@name='ModuleController.node_path']/stringProp"
type _Row = dict[str, JSONValue]


def test_final_plan_name_cache_scope_and_all_module_routes() -> None:
    root, maps = _document()
    jmeter._property(root[0][0], "TestPlan.comments", "temporary root comment")
    jmeter_presentation.finalize(root, maps)
    test_plan, branch = root[0]
    assert test_plan.get("testname") == "Test Plan" and test_plan.find(_COMMENTS) is None
    cache, = root.iter("CacheManager")
    assert cache in branch[::2] and len(branch[list(branch).index(cache) + 1]) == 0
    assert cache.attrib == {"testname": "HTTP Cache Manager", "testclass": "CacheManager",
                            "guiclass": "CacheManagerGui", "enabled": "true"}
    assert [(p.tag, p.get("name"), p.text) for p in cache] == [
        ("boolProp", "clearEachIteration", "true"), ("boolProp", "useExpires", "false"),
        ("boolProp", "CacheManager.controlledByThread", "false"), ("intProp", "maxSize", "100")]
    routes = [[p.text for p in m.findall(_ROUTE)] for m in root.iter("ModuleController")]
    assert routes == [["Test Plan", "Test Plan", n.get("testname")]
                      for n in branch if n.tag == "TestFragmentController"]
    assert len(routes) == 2


def _resolve(root: ET.Element, path: list[str], eid: str | None) -> ET.Element:
    node, branch = root, root[0]
    for label in path:
        pairs = zip(branch[::2], branch[1::2], strict=True)
        (node, branch), = [(n, t) for n, t in pairs if n.get("testname") == label
                           and (n.tag != "HTTPSamplerProxy" or n.findtext(_EXCHANGE) == eid)]
    return node


@pytest.mark.parametrize("business", [False, True])
def test_generated_ids_stay_out_of_all_gui_comments(business: bool) -> None:
    plan = replace(_plan(), jmeter_layout=_layout() if business else None)
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(plan)
    assert build.status == "generated", build.diagnostics
    root = ET.fromstring(build.files[jmeter.ARTIFACT])
    assert not root.findall(".//*[@name='TestPlan.comments']")
    for row in build.source_map:
        locator = cast(_Row, row["locator"])
        node = _resolve(root, cast(list[str], locator["component_path"]),
                        cast(str | None, locator.get("request_exchange_id")))
        assert node.tag == locator["element_type"] and row["entity_id"]


def test_runtime_locators_with_duplicate_labels_still_resolve_after_finalization() -> None:
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(correlation())
    assert build.status == "generated", build.diagnostics
    root = ET.fromstring(build.files[jmeter.ARTIFACT])
    maps = build.source_map
    samplers = list(root.iter("HTTPSamplerProxy"))
    assert len({n.get("testname") for n in samplers}) == 1
    assert [n.findtext(_EXCHANGE) for n in samplers] == ["r1", "r2"]
    assert all(n.find(_COMMENTS) is None for n in samplers)
    for row in maps:
        locator = cast(_Row, row["locator"])
        node = _resolve(root, cast(list[str], locator["component_path"]),
                        cast(str | None, locator.get("request_exchange_id")))
        assert node.tag == locator["element_type"]
    reset, = [cast(_Row, row["locator"]) for row in maps if row["kind"] == "reset"]
    path, = cast(list[list[str]], reset["additional_component_paths"])
    exchange, = cast(list[str], reset["additional_request_exchange_ids"])
    assert _resolve(root, path, exchange).tag == "JSR223PreProcessor"


def test_panel_names_follow_the_same_convention_for_defaults_and_user_groups() -> None:
    branch = ET.Element("hashTree")
    jmeter_udv_groups.attach(branch, {}, {"encoding": "UTF-8"}, {"Transport": ["encoding"]})
    assert [n.get("testname") for n in branch[::2]] == ["UDV Target", "UDV Base", "UDV Transport"]


def test_final_node_limit_includes_cache_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    root, maps = _document()
    monkeypatch.setattr(jmeter, "MAX_DOCUMENT_NODES", sum(1 for _ in root.iter()))
    with pytest.raises(jmeter._Rejected, match="^JMETER_OUTPUT_LIMIT$"):
        jmeter_presentation.finalize(root, maps)
