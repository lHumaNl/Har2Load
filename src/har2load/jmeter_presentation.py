"""Finalize ordinary generated plans only, after runtime lowering and source mapping."""

import xml.etree.ElementTree as ET
from typing import cast

from har2load import jmeter
from har2load.domain import JSONValue

PLAN_NAME = "Test Plan"
EXCHANGE_PROPERTY = "Har2Load.exchange_id"
_COMMENTS = "stringProp[@name='TestPlan.comments']"
_MODULE_PATH = "collectionProp[@name='ModuleController.node_path']"


def cache_pair() -> tuple[ET.Element, ET.Element]:
    branch = ET.Element("hashTree")
    cache, tree = jmeter._component(branch, "CacheManager", "CacheManagerGui", "HTTP Cache Manager")
    jmeter._property(cache, "clearEachIteration", True)
    jmeter._property(cache, "useExpires", False)
    jmeter._property(cache, "CacheManager.controlledByThread", False)
    jmeter._property(cache, "maxSize", "100", "intProp")
    return cache, tree


def _reroot(root: ET.Element, mappings: list[dict[str, JSONValue]]) -> None:
    plan = root[0][0]
    plan.set("testname", PLAN_NAME)
    for comment in plan.findall(_COMMENTS):
        plan.remove(comment)
    for module in root.iter("ModuleController"):
        path = module.find(_MODULE_PATH)
        assert path is not None
        path[1].text = PLAN_NAME  # The first segment is the synthetic GUI root.
    for row in mappings:
        locator = cast(dict[str, JSONValue], row["locator"])
        cast(list[str], locator["component_path"])[0] = PLAN_NAME
        for additional in cast(list[list[str]], locator.get("additional_component_paths", [])):
            additional[0] = PLAN_NAME


def finalize(root: ET.Element, mappings: list[dict[str, JSONValue]]) -> None:
    """Apply once to the generated tree; do not normalize historical composer inputs."""
    _reroot(root, mappings)
    for node in root.iter():
        if node.tag == "HTTPSamplerProxy":
            # Duplicate endpoint labels need an identity for both transfer and report locators.
            marker = node.find(_COMMENTS)
            assert marker is not None
            marker.set("name", EXCHANGE_PROPERTY)
        elif node.tag in {"TestFragmentController", "TransactionController",
                          "GenericController", "ModuleController"}:
            # Controller identity is already in the report; module routes are name-based.
            marker = node.find(_COMMENTS)
            if marker is not None:
                node.remove(marker)
    branch = root[0][1]
    after_jar = next(i + 2 for i, node in enumerate(branch) if node.tag == "CookieManager")
    branch[after_jar:after_jar] = cache_pair()
    if sum(1 for _ in root.iter()) > jmeter.MAX_DOCUMENT_NODES:
        raise jmeter._Rejected("JMETER_OUTPUT_LIMIT")
