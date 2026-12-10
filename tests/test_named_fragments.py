"""Named fragment partitions and their physical, not simulated, JMX execution routes."""

import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from test_jmeter_business import IDS, LAST, LOCAL, OUTER, STEP, SUB, _branches, _layout, _plan
from test_parameter_application import changes, declarations, setup

from har2load import jmeter
from har2load.domain import Har2LoadError, JSONValue
from har2load.exchange_review import review_exchanges
from har2load.jmeter_layout import MAX_FRAGMENTS, validate_layout, validate_layout_operation
from har2load.jmeter_presentation import EXCHANGE_PROPERTY

type Row = dict[str, JSONValue]
AUTH: Row = {"name": "TF_Auth", "prerequisites": ["r1"]}
CHOOSE: Row = {"name": "TF_UC1.1", "steps": ["choose", "open"]}
SAVE: Row = {"name": "TF_Finish-v1", "steps": ["save"]}
NAMES = ["TF_Auth", "TF_UC1.1", "TF_Finish-v1"]


def _named(fragments: JSONValue) -> Row:
    return {**_layout(), "fragments": fragments}


@pytest.mark.parametrize("fragments", [
    None, {}, [], [AUTH], [CHOOSE, SAVE], [CHOOSE, AUTH, SAVE], [AUTH, CHOOSE],
    [AUTH, AUTH, CHOOSE, SAVE], [AUTH, SAVE, CHOOSE], [AUTH, CHOOSE, SAVE, SAVE],
    [AUTH, {**CHOOSE, "steps": ["choose"]}, SAVE], [AUTH, {**CHOOSE, "steps": ["open", "choose"]},
                                                   SAVE],
    [AUTH, {**CHOOSE, "steps": ["select", "open"]}, SAVE], [AUTH, CHOOSE, {**SAVE, "steps": []}],
    [{**AUTH, "prerequisites": []}, CHOOSE, SAVE],
    [{**AUTH, "prerequisites": ["r2"]}, CHOOSE, SAVE],
    [AUTH, {**CHOOSE, "prerequisites": ["r1"]}, SAVE], [AUTH, {**CHOOSE, "extra": False}, SAVE],
    [AUTH, CHOOSE, {**SAVE, "name": "TF_uC1.1"}], [AUTH, CHOOSE, {**SAVE, "steps": [None]}],
    [AUTH, {**CHOOSE, "steps": ["choose"]}, {"name": "TF_UI", "steps": ["open"]}, SAVE],
])
def test_invalid_fragment_operation_rejected_before_application(fragments: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as error:
        validate_layout_operation({"op": "set_jmeter_layout", "layout": _named(fragments)})
    assert error.value.code == "JMETER_LAYOUT_INVALID"


@pytest.mark.parametrize("name", ["TF_", "tf_Auth", "TF_1A", "A", "TF_-A", "TF_A\n", "TF_a/b",
                                  "TF_café", "TF_${private}", "TF_" + "x" * 61, True, None, {}])
def test_fragment_names_have_exact_bounded_ascii_syntax(name: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as error:
        validate_layout(_named([{**AUTH, "name": name}, CHOOSE, SAVE]), IDS)
    assert "private" not in str(error.value)


def test_fragment_count_and_name_boundaries() -> None:
    for count in (MAX_FRAGMENTS, MAX_FRAGMENTS + 1):
        prefix = [f"p{i}" for i in range(count - 1)]
        groups: list[JSONValue] = [{"name": f"TF_A{i}", "prerequisites": [key]}
                                   for i, key in enumerate(prefix)]
        groups.append({"name": "TF_" + "X" * 60, "steps": ["choose", "open", "save"]})
        layout = {**_named(groups), "prerequisites": prefix}
        if count == MAX_FRAGMENTS:
            validate_layout(layout, [*prefix, *IDS[1:]])
        else:
            with pytest.raises(Har2LoadError):
                validate_layout(layout, [*prefix, *IDS[1:]])


def _generate(layout: Row) -> tuple[ET.Element, tuple[Row, ...]]:
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(
        replace(_plan(), jmeter_layout=layout))
    assert build.status == "generated", build.diagnostics
    return ET.fromstring(build.files[jmeter.ARTIFACT]), build.source_map


def _labels(branch: ET.Element) -> list[str]:
    return [node.attrib["testname"] for node in branch[::2]]


def test_exact_call_routes_in_one_debug_session_and_business_transaction() -> None:
    root, _ = _generate(_named([AUTH, CHOOSE, SAVE]))
    pairs = _branches(root)
    thread, = root.iter("ThreadGroup")
    assert thread.findtext("*[@name='ThreadGroup.num_threads']") == "1"
    assert _labels(pairs[thread]) == ["MC_Auth", OUTER, "Debug Sampler"]
    aggregate, = (n for n in pairs[thread][::2] if n.tag == "TransactionController")
    assert _labels(pairs[aggregate]) == ["MC_UC1.1", "MC_Finish-v1"]
    fragments = root[0][1].findall("TestFragmentController")
    assert [n.attrib["testname"] for n in fragments] == NAMES
    for module, fragment in zip(root.iter("ModuleController"), fragments, strict=True):
        path = module.findall("collectionProp[@name='ModuleController.node_path']/stringProp")
        assert [p.text for p in path] == ["Test Plan", "Test Plan", fragment.attrib["testname"]]
    assert [_labels(pairs[n]) for n in fragments] == [["login"], [STEP, LOCAL], [LAST]]
    assert len(list(root.iter("CookieManager"))) == 1
    assert not any(n.tag.startswith("JSR223") for n in root.iter())


def test_lowered_request_maps_retain_physical_hierarchy_and_har_order() -> None:
    root, maps = _generate(_named([AUTH, CHOOSE, SAVE]))
    samplers = list(root.iter("HTTPSamplerProxy"))
    assert [n.findtext(f"*[@name='{EXCHANGE_PROPERTY}']") for n in samplers] == IDS
    assert [n.findtext(".//*[@name='Argument.value']") for n in samplers[1:3]] == ["1", "2"]
    rows = [r for r in maps if r["kind"] == "request"]
    assert [r["entity_id"] for r in rows] == IDS
    paths = [cast(Row, r["locator"]) for r in rows]
    assert [p["request_exchange_id"] for p in paths] == IDS
    rooms = ["Test Plan", NAMES[1], STEP, SUB, "rooms"]
    assert [p["component_path"] for p in paths] == [
        ["Test Plan", NAMES[0], "login"], rooms, rooms, ["Test Plan", NAMES[2], LAST, "ok"]]
    for kind in ("business_fragment", "business_module"):
        assert [r["entity_id"] for r in maps if r["kind"] == kind] == NAMES
    assert [r["entity_id"] for r in maps if r["kind"] == "business_step"] == [
        "choose", "open", "save"]


def test_controller_maps_distinguish_call_sites_from_definitions() -> None:
    _, maps = _generate(_named([AUTH, CHOOSE, SAVE]))
    paths = {(row["kind"], row["entity_id"]): cast(Row, row["locator"])["component_path"]
             for row in maps}
    debug = ["Test Plan", "DebugTG"]
    assert paths["business_transaction", "UC1.3"] == [*debug, OUTER]
    for name in NAMES:
        assert paths["business_fragment", name] == ["Test Plan", name]
    assert paths["business_module", "TF_Auth"] == [*debug, "MC_Auth"]
    assert paths["business_module", "TF_UC1.1"] == [*debug, OUTER, "MC_UC1.1"]
    assert paths["business_module", "TF_Finish-v1"] == [*debug, OUTER, "MC_Finish-v1"]
    assert paths["business_substep", "select"] == ["Test Plan", "TF_UC1.1", STEP, SUB]
    assert paths["business_step", "open"] == ["Test Plan", "TF_UC1.1", LOCAL]


def test_without_prerequisites_all_calls_stay_under_the_business_transaction() -> None:
    layout = _named([{"name": "TF_Login", "steps": ["login"]}, CHOOSE, SAVE])
    layout["steps"] = [{"id": "login", "name": "Login", "exchange_ids": ["r1"], "controller": "SC",
                        "substeps": []}, *cast(list[Row], layout["steps"])]
    layout["prerequisites"] = []
    root, _ = _generate(layout)
    pairs = _branches(root)
    assert _labels(pairs[next(root.iter("ThreadGroup"))]) == [OUTER, "Debug Sampler"]
    assert _labels(pairs[next(root.iter("TransactionController"))]) == [
        "MC_Login", "MC_UC1.1", "MC_Finish-v1"]


def test_separate_prerequisite_frags_keep_the_same_call_and_definition_order() -> None:
    layout = _named([AUTH, {"name": "TF_Init", "prerequisites": ["r2"]}, CHOOSE, SAVE])
    layout["prerequisites"] = IDS[:2]
    choose = cast(list[Row], layout["steps"])[0]
    choose["exchange_ids"] = ["r3"]
    cast(list[Row], choose["substeps"])[0]["exchange_ids"] = ["r3"]
    root, _ = _generate(layout)
    pairs = _branches(root)
    assert _labels(pairs[next(root.iter("ThreadGroup"))]) == [
        "MC_Auth", "MC_Init", OUTER, "Debug Sampler"]
    assert [n.attrib["testname"] for n in root.iter("TestFragmentController")] == [
        "TF_Auth", "TF_Init", *NAMES[1:]]
    assert [n.findtext(f"*[@name='{EXCHANGE_PROPERTY}']") for n in root.iter("HTTPSamplerProxy")
            ] == IDS
    fragments = cast(list[Row], layout["fragments"])
    fragments[:2] = reversed(fragments[:2])
    with pytest.raises(Har2LoadError):
        validate_layout(layout, IDS)


def test_named_producer_consumer_survive_revisioned_generation_and_offline_review(
        tmp_path: Path) -> None:
    app, ws, first, last = setup(tmp_path)
    layout = {"uc_id": "UC1", "name": "Search", "prerequisites": [first], "steps": [
        {"id": "find", "name": "Find", "controller": "SC", "exchange_ids": [last], "substeps": []}],
        "fragments": [{"name": "TF_Auth", "prerequisites": [first]},
                      {"name": "TF_UC1.1", "steps": ["find"]}]}
    ops = [*declarations(first, last), {"op": "upgrade_jmeter_layout"},
           {"op": "set_jmeter_layout", "layout": layout}]
    app.changes_apply(ws, changes(tmp_path, first, ops))
    bundle = tmp_path / "generated"
    app.generate(ws, targets=("jmeter",), output=bundle)
    root = ET.parse(bundle / jmeter.ARTIFACT).getroot()
    producer, consumer = root.iter("HTTPSamplerProxy")
    post, = root.iter("JSONPostProcessor")
    assert post in _branches(root)[producer]
    assert "${order_id}" in (consumer.findtext(".//*[@name='Argument.value']") or "")
    review = review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=2,
                              review_pin=None)
    assert cast(Row, review["data"])["total"] == 2
