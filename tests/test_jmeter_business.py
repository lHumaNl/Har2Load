"""Synthetic structural checks; controller paths do not prove native timing or replay."""

import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace
from typing import cast

import pytest

from har2load import jmeter
from har2load.domain import JSONValue
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter_business import render

type Row = dict[str, JSONValue]
COMMENTS = "stringProp[@name='TestPlan.comments']"
UC = "UC1.3-CreateBooking"
FRAGMENT = f"TF_{UC}"
OUTER = f"TC_{UC}"
STEP = f"TC_{UC}_1-Choose"
SUB = f"SC_{UC}_1.1-SelectRoom"
LOCAL = f"SC_{UC}_2-OpenModal"
LAST = f"SC_{UC}_3-Save"
IDS = ["r1", "r2", "r3", "r4"]


def _layout() -> Row:
    return {"uc_id": "UC1.3", "name": "CreateBooking", "prerequisites": ["r1"], "steps": [
        {"id": "choose", "name": "Choose", "controller": "TC", "exchange_ids": ["r2", "r3"],
         "substeps": [{"id": "select", "name": "SelectRoom", "exchange_ids": ["r2", "r3"]}]},
        {"id": "open", "name": "OpenModal", "controller": "SC", "exchange_ids": [], "substeps": []},
        {"id": "save", "name": "Save", "controller": "SC", "exchange_ids": ["r4"], "substeps": []},
    ]}


def _plan() -> RequestPlan:
    groups = (NativeGroup("g1", "Before", ("r1", "r2")), NativeGroup("g2", "After", ("r3", "r4")))
    urls = ("one.invalid/login", "two.invalid/rooms?q=1", "two.invalid/rooms?q=2", "one.invalid/ok")
    requests = tuple(NativeRequest(rid, group.id, "GET", "https://" + url, (("X-Row", rid),))
                     for rid, group, url in zip(IDS, (groups[0],) * 2 + (groups[1],) * 2,
                                                urls, strict=True))
    return RequestPlan(requests, groups)


def _document() -> tuple[ET.Element, list[Row]]:
    return jmeter._document(_plan(), legacy_sampler_labels=False, include_query=False,
                            argument_mode="raw")


def _branches(root: ET.Element) -> dict[ET.Element, ET.Element]:
    pairs = {n: t for parent in root.iter("hashTree")
             for n, t in zip(parent[::2], parent[1::2], strict=True)}
    assert all(n.get("enabled") == "true" and t.tag == "hashTree" for n, t in pairs.items())
    return pairs


def test_detached_sampler_pairs_and_real_traversal_preserved_across_capture_groups() -> None:
    root, maps = _document()
    before = _branches(root)
    http = list(root.iter("HTTPSamplerProxy"))
    wire = [(ET.tostring(node), ET.tostring(before[node])) for node in http]
    render(root, maps, _layout())
    after = _branches(root)
    assert list(root.iter("HTTPSamplerProxy")) == http
    assert all(before[n] is after[n] for n in http)
    assert [(ET.tostring(n), ET.tostring(after[n])) for n in http] == wire
    assert [r["entity_id"] for r in maps if r["kind"] == "request"] == IDS
    debug = after[next(root.iter("ThreadGroup"))]
    assert [n.tag for n in debug[::2]] == ["HTTPSamplerProxy", "ModuleController", "DebugSampler"]
    assert [n.findtext(COMMENTS) for n in debug.iter("HTTPSamplerProxy")] == IDS[:1]
    fragment, = root.iter("TestFragmentController")
    assert [n.findtext(COMMENTS) for n in after[fragment].iter("HTTPSamplerProxy")] == IDS[1:]
    module, = root.iter("ModuleController")
    segments = module.findall("collectionProp[@name='ModuleController.node_path']/*")
    assert [p.text for p in segments] == ["Test Plan", "Har2Load", fragment.attrib["testname"]]


def _rendered() -> ET.Element:
    root, maps = _document()
    render(root, maps, _layout())
    return ET.fromstring(jmeter._serialize(root))


def test_empty_prefix_and_multiple_substeps_route_each_exchange_once() -> None:
    root, maps = _document()
    layout = _layout()
    layout["prerequisites"] = []
    first = cast(list[Row], layout["steps"])[0]
    first["exchange_ids"] = IDS[:3]
    first["substeps"] = [
        {"id": "begin", "name": "Begin", "exchange_ids": ["r1"]},
        {"id": "openRoom", "name": "OpenRoom", "exchange_ids": []},
        {"id": "select", "name": "SelectRoom", "exchange_ids": ["r2", "r3"]}]
    render(root, maps, layout)
    branches = _branches(root)
    debug = branches[next(root.iter("ThreadGroup"))]
    assert [n.tag for n in debug[::2]] == ["ModuleController", "DebugSampler"]
    children = list(root.iter("GenericController"))[:3]
    assert [n.get("testname") for n in children] == [
        f"SC_{UC}_1.1-Begin", f"SC_{UC}_1.2-OpenRoom", f"SC_{UC}_1.3-SelectRoom"]
    assert [[s.findtext(COMMENTS) for s in branches[n].iter("HTTPSamplerProxy")] for n in children
            ] == [["r1"], [], ["r2", "r3"]]
    assert [n.findtext(COMMENTS) for n in root.iter("HTTPSamplerProxy")] == IDS


def test_controller_schema_has_no_timer_or_fabricated_local_sampler() -> None:
    tree = _rendered()
    branches = _branches(tree)
    controllers = {n.get("testname"): n for n in tree.iter() if n.tag in (
        "TestFragmentController", "TransactionController", "GenericController")}
    assert set(controllers) == {FRAGMENT, OUTER, STEP, SUB, LOCAL, LAST}
    for name in (OUTER, STEP):
        tx = controllers[name]
        assert tx.tag == "TransactionController"
        assert tx.get("guiclass") == "TransactionControllerGui"
        for flag in ("parent", "includeTimers"):
            assert tx.findtext(f"boolProp[@name='TransactionController.{flag}']") == "false"
    assert [c.get("testname") for c in branches[controllers[FRAGMENT]][::2]] == [OUTER]
    assert [c.get("testname") for c in branches[controllers[OUTER]][::2]] == [STEP, LOCAL, LAST]
    for name in (SUB, LOCAL, LAST):
        assert controllers[name].tag == "GenericController"
        assert controllers[name].get("guiclass") == "LogicControllerGui"
    assert len(branches[controllers[LOCAL]]) == 0
    assert not any(n.tag.endswith("Timer") for n in tree.iter())


def _resolve(root: ET.Element, row: Row) -> tuple[str, ...]:
    locator = cast(Row, row["locator"])
    path = cast(list[str], locator["component_path"])
    branch = root[0]
    for i, name in enumerate(path):
        pairs = zip(branch[::2], branch[1::2], strict=True)
        node, branch = next((n, t) for n, t in pairs if n.get("testname") == name
                            and (i < len(path) - 1 or n.findtext(COMMENTS) == row["entity_id"]))
    assert node.tag == locator["element_type"]
    return tuple(path)


def test_actual_controller_and_duplicate_label_maps_survive_argument_and_host_lowering() -> None:
    build = jmeter.JMeterGenerator(host_defaults=True).generate(
        replace(_plan(), jmeter_layout=_layout()))
    assert build.status == "generated", build.diagnostics
    root = ET.fromstring(build.files[jmeter.ARTIFACT])
    paths = {(r["kind"], r["entity_id"]): _resolve(root, r) for r in build.source_map}
    assert set(paths) == {("request", rid) for rid in IDS} | {
        ("business_fragment", "UC1.3"), ("business_module", "UC1.3"),
        ("business_transaction", "UC1.3"), ("business_step", "choose"), ("business_step", "open"),
        ("business_step", "save"), ("business_substep", "select")}
    assert paths["request", "r1"] == ("Har2Load", "DebugTG", "login")
    assert paths["request", "r2"] == paths["request", "r3"] == (
        "Har2Load", FRAGMENT, OUTER, STEP, SUB, "rooms")
    assert paths["request", "r4"] == ("Har2Load", FRAGMENT, OUTER, LAST, "ok")
    http = list(root.iter("HTTPSamplerProxy"))
    assert [n.findtext("stringProp[@name='HTTPSampler.domain']") for n in http] == [
        "", "${host2}", "${host2}", ""]
    assert [n.findtext(".//stringProp[@name='Argument.value']") for n in http[1:3]] == ["1", "2"]


def _break_contract(issue: str, root: ET.Element, maps: list[Row], layout: Row) -> None:
    step = cast(list[Row], layout["steps"])[0]
    sub = cast(list[Row], step["substeps"])[0]
    if issue in {"duplicate", "omission", "order"}:
        prefixes = {"duplicate": ["r1", "r1"], "omission": [], "order": ["r4"]}
        layout["prerequisites"] = prefixes[issue]
    elif issue == "child_partition":
        sub["exchange_ids"] = ["r3"]
    elif issue == "comment":
        sampler = next(root.iter("HTTPSamplerProxy"))
        comment = sampler.find(COMMENTS)
        assert comment is not None
        sampler.remove(comment)
    else:
        row = next(r for r in maps if r["kind"] == "request")
        if issue == "map_id":
            row["entity_id"] = "r3"
        else:
            cast(Row, row["locator"])["request_exchange_id"] = "r2"


@pytest.mark.parametrize("issue", ["duplicate", "omission", "order", "child_partition",
                                   "map_id", "comment", "locator"])
def test_invalid_partition_or_ambiguous_source_blocks_without_mutating(issue: str) -> None:
    root, maps = _document()
    layout = _layout()
    _break_contract(issue, root, maps, layout)
    snapshot, expected = ET.tostring(root), deepcopy(maps)
    with pytest.raises(jmeter._Rejected, match="^JMETER_LAYOUT_INVALID$"):
        render(root, maps, layout)
    assert ET.tostring(root) == snapshot and maps == expected
