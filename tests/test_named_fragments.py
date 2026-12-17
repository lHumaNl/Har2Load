"""Named fragment partitions and their physical, not simulated, JMX execution routes."""

import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from test_jmeter_business import IDS, LAST, LOCAL, STEP, SUB, _branches, _document, _layout, _plan
from test_parameter_application import changes, declarations, setup

from har2load import jmeter
from har2load.domain import Har2LoadError, JSONValue
from har2load.exchange_review import review_exchanges
from har2load.jmeter_business import render
from har2load.jmeter_layout import (
    MAX_FRAGMENTS,
    MAX_NODES,
    validate_layout,
    validate_layout_operation,
)
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from tests.test_exchange_review_fields import _repin

type Row = dict[str, JSONValue]
AUTH: Row = {"name": "TF_Auth", "prerequisites": ["r1"]}
CHOOSE: Row = {"name": "TF_UC1.1", "steps": ["choose", "open"]}
SAVE: Row = {"name": "TF_Finish-v1", "steps": ["save"]}
NAMES = ["TF_Auth", "TF_UC1.1", "TF_Finish-v1"]
TRANSACTIONS = ["TC_Auth", "TC_UC1.1", "TC_Finish-v1"]
OPEN: Row = {"id": "start", "name": "OpenApplication", "exchange_ids": ["r1"]}
LOGIN: Row = {"id": "login", "name": "Login", "exchange_ids": ["r2", "r3"]}


def _named(fragments: JSONValue) -> Row:
    return {**_layout(), "fragments": fragments}


def _browse(prerequisite_steps: JSONValue) -> Row:
    auth: Row = {"name": "TF_Auth", "prerequisites": IDS[:3],
                 "prerequisite_steps": prerequisite_steps}
    return {"uc_id": "UC1.1", "name": "BrowseMeetingRooms", "prerequisites": IDS[:3],
            "steps": [{"id": "browse", "name": "Browse", "controller": "SC",
                       "exchange_ids": ["r4"], "substeps": []}],
            "fragments": [auth, {"name": "TF_UC1.1", "steps": ["browse"]}]}


@pytest.mark.parametrize("steps", [
    None, {}, [], [None], [OPEN], [LOGIN, OPEN], [OPEN, OPEN, LOGIN],
    [OPEN, {**LOGIN, "id": "start"}], [OPEN, {**LOGIN, "id": "browse"}],
    [OPEN, {**LOGIN, "name": "Not Valid"}], [OPEN, {**LOGIN, "controller": "SC"}],
    [OPEN, {**LOGIN, "exchange_ids": ["r3", "r2"]}],
    [OPEN, {**LOGIN, "exchange_ids": ["r2", "r2"]}],
    [OPEN, {**LOGIN, "exchange_ids": ["r2", "r4"]}],
    [OPEN, {**LOGIN, "exchange_ids": ["r2", "r3", "r4"]}],
])
def test_prerequisite_steps_are_strict_ordered_local_partitions(steps: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as error:
        validate_layout_operation({"op": "set_jmeter_layout", "layout": _browse(steps)})
    assert error.value.code == "JMETER_LAYOUT_INVALID"


@pytest.mark.parametrize("identifier", ["UC1", "choose", "select"])
def test_prerequisite_step_ids_share_the_layout_namespace(identifier: str) -> None:
    auth = {**AUTH, "prerequisite_steps": [{**OPEN, "id": identifier}]}
    with pytest.raises(Har2LoadError):
        validate_layout({**_named([auth, CHOOSE, SAVE]), "uc_id": "UC1"}, IDS)


def test_multiple_prerequisite_fragments_check_local_coverage_and_global_ids() -> None:
    layout = _browse([OPEN, LOGIN])
    auth = {**AUTH, "prerequisite_steps": [OPEN]}
    init = {"name": "TF_Init", "prerequisites": IDS[1:3], "prerequisite_steps": [LOGIN]}
    business = {"name": "TF_UC1.1", "steps": ["browse"]}
    layout["fragments"] = [auth, init, business]
    root, _ = _generate(layout)
    assert [c.get("testname") for c in root.iter("GenericController")][:2] == [
        "SC_Auth_1-OpenApplication", "SC_Init_1-Login"]
    init["prerequisite_steps"] = [{**LOGIN, "id": "start"}]
    with pytest.raises(Har2LoadError):
        validate_layout(layout, IDS)
    auth["prerequisite_steps"], init["prerequisite_steps"] = [LOGIN], [OPEN]
    with pytest.raises(Har2LoadError):
        validate_layout(layout, IDS)


def test_prerequisite_steps_count_towards_combined_node_budget() -> None:
    empty = [{**OPEN, "id": f"ui{i}", "exchange_ids": []} for i in range(MAX_NODES - 4)]
    auth = {**AUTH, "prerequisite_steps": [*empty, OPEN]}
    layout = _named([auth, CHOOSE, SAVE])  # Three business steps and one substep.
    with pytest.raises(Har2LoadError):
        validate_layout(layout, IDS)
    auth["prerequisite_steps"] = [*empty[1:], OPEN]
    validate_layout(layout, IDS)


@pytest.mark.parametrize("fragments", [
    None, {}, [], [AUTH], [CHOOSE, SAVE], [CHOOSE, AUTH, SAVE], [AUTH, CHOOSE],
    [AUTH, AUTH, CHOOSE, SAVE], [AUTH, SAVE, CHOOSE], [AUTH, CHOOSE, SAVE, SAVE],
    [AUTH, {**CHOOSE, "steps": ["choose"]}, SAVE], [AUTH, {**CHOOSE, "steps": ["open", "choose"]},
                                                   SAVE],
    [AUTH, {**CHOOSE, "steps": ["select", "open"]}, SAVE], [AUTH, CHOOSE, {**SAVE, "steps": []}],
    [{**AUTH, "prerequisites": []}, CHOOSE, SAVE],
    [{**AUTH, "prerequisites": ["r2"]}, CHOOSE, SAVE],
    [AUTH, {**CHOOSE, "prerequisites": ["r1"]}, SAVE], [AUTH, {**CHOOSE, "extra": False}, SAVE],
    [AUTH, {**CHOOSE, "prerequisite_steps": [OPEN]}, SAVE],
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


def test_auth_steps_and_single_business_title_live_in_their_fragments() -> None:
    root, maps = _generate(_browse([OPEN, LOGIN]))
    pairs = _branches(root)
    assert _labels(pairs[next(root.iter("ThreadGroup"))]) == [
        "MC_Auth", "MC_UC1.1", "Debug Sampler"]
    auth, browse = root.iter("TestFragmentController")
    auth_tc, browse_tc = root.iter("TransactionController")
    assert pairs[auth][::2] == [auth_tc] and pairs[browse][::2] == [browse_tc]
    assert auth_tc.get("testname") == "TC_Auth"
    assert browse_tc.get("testname") == "TC_UC1.1-BrowseMeetingRooms"
    assert browse.get("testname") == "TF_UC1.1-BrowseMeetingRooms"
    assert list(root.iter("ModuleController"))[1].find("collectionProp")[-1].text == (
        browse.get("testname"))
    assert _labels(pairs[browse_tc]) == ["SC_UC1.1-BrowseMeetingRooms_1-Browse"]
    assert _labels(pairs[auth_tc]) == ["SC_Auth_1-OpenApplication", "SC_Auth_2-Login"]
    assert [_labels(pairs[n]) for n in pairs[auth_tc][::2]] == [["login"], ["rooms", "rooms"]]
    paths = {(row["kind"], row["entity_id"]): cast(Row, row["locator"])["component_path"]
             for row in maps}
    base = ["Test Plan", "TF_Auth", "TC_Auth"]
    assert paths["prerequisite_step", "start"] == [*base, "SC_Auth_1-OpenApplication"]
    assert paths["request", "r2"] == [*base, "SC_Auth_2-Login", "rooms"]
    title = ["Test Plan", "TF_UC1.1-BrowseMeetingRooms"]
    assert paths["business_fragment", "TF_UC1.1"] == title
    assert paths["business_transaction", "UC1.1"] == [*title, "TC_UC1.1-BrowseMeetingRooms"]
    assert paths["request", "r4"][:2] == title


@pytest.mark.parametrize("name", ["TF_UC1.1-BrowseMeetingRooms", "TF_ExplicitName"])
def test_non_shorthand_business_labels_are_not_rewritten(name):
    layout = _browse([OPEN, LOGIN])
    layout["fragments"][1]["name"] = name
    root, _ = _generate(layout)
    assert list(root.iter("TestFragmentController"))[-1].get("testname") == name


def test_expanded_title_cannot_shadow_auth_fragment():
    layout = _browse([OPEN, LOGIN])
    layout["fragments"][0]["name"] = "TF_UC1.1-browsemeetingrooms"
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(
        replace(_plan(), jmeter_layout=layout))
    assert build.status == "blocked" and not build.files


def test_exact_call_routes_in_one_debug_session_with_self_contained_fragments() -> None:
    root, _ = _generate(_named([AUTH, CHOOSE, SAVE]))
    pairs = _branches(root)
    thread, = root.iter("ThreadGroup")
    assert thread.findtext("*[@name='ThreadGroup.num_threads']") == "1"
    assert _labels(pairs[thread]) == ["MC_Auth", "MC_UC1.1", "MC_Finish-v1", "Debug Sampler"]
    assert pairs[thread][::2] == [*root.iter("ModuleController"), *root.iter("DebugSampler")]
    fragments = root[0][1].findall("TestFragmentController")
    assert [n.attrib["testname"] for n in fragments] == NAMES
    for module, fragment in zip(root.iter("ModuleController"), fragments, strict=True):
        path = module.findall("collectionProp[@name='ModuleController.node_path']/stringProp")
        assert [p.text for p in path] == ["Test Plan", "Test Plan", fragment.attrib["testname"]]
    for fragment, title, labels in zip(fragments, TRANSACTIONS, [["login"], [STEP, LOCAL], [LAST]],
                                       strict=True):
        main, = pairs[fragment][::2]
        assert main.tag == "TransactionController" and main.get("testname") == title
        assert _labels(pairs[main]) == labels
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
    rooms = ["Test Plan", NAMES[1], TRANSACTIONS[1], STEP, SUB, "rooms"]
    assert [p["component_path"] for p in paths] == [
        ["Test Plan", NAMES[0], TRANSACTIONS[0], "login"], rooms, rooms,
        ["Test Plan", NAMES[2], TRANSACTIONS[2], LAST, "ok"]]
    for kind in ("business_fragment", "business_module", "business_transaction"):
        assert [r["entity_id"] for r in maps if r["kind"] == kind] == NAMES
    assert [r["entity_id"] for r in maps if r["kind"] == "business_step"] == [
        "choose", "open", "save"]


def test_controller_maps_distinguish_call_sites_from_definitions() -> None:
    _, maps = _generate(_named([AUTH, CHOOSE, SAVE]))
    paths = {(row["kind"], row["entity_id"]): cast(Row, row["locator"])["component_path"]
             for row in maps}
    debug = ["Test Plan", "DebugTG"]
    for name, title in zip(NAMES, TRANSACTIONS, strict=True):
        assert paths["business_fragment", name] == ["Test Plan", name]
        assert paths["business_transaction", name] == ["Test Plan", name, title]
    assert paths["business_module", "TF_Auth"] == [*debug, "MC_Auth"]
    assert paths["business_module", "TF_UC1.1"] == [*debug, "MC_UC1.1"]
    assert paths["business_module", "TF_Finish-v1"] == [*debug, "MC_Finish-v1"]
    base = ["Test Plan", "TF_UC1.1", "TC_UC1.1"]
    assert paths["business_substep", "select"] == [*base, STEP, SUB]
    assert paths["business_step", "open"] == [*base, LOCAL]


def test_without_prerequisites_all_calls_stay_directly_under_debug() -> None:
    layout = _named([{"name": "TF_Login", "steps": ["login"]}, CHOOSE, SAVE])
    layout["steps"] = [{"id": "login", "name": "Login", "exchange_ids": ["r1"], "controller": "SC",
                        "substeps": []}, *cast(list[Row], layout["steps"])]
    layout["prerequisites"] = []
    root, _ = _generate(layout)
    pairs = _branches(root)
    assert _labels(pairs[next(root.iter("ThreadGroup"))]) == [
        "MC_Login", "MC_UC1.1", "MC_Finish-v1", "Debug Sampler"]


def test_named_route_rejects_unexpected_debug_components_instead_of_dropping_them() -> None:
    root, maps = _document()
    debug = _branches(root)[next(root.iter("ThreadGroup"))]
    debug[-2].tag = "Unexpected"
    before = ET.tostring(root)
    with pytest.raises(jmeter._Rejected, match="^JMETER_LAYOUT_INVALID$"):
        render(root, maps, _named([AUTH, CHOOSE, SAVE]))
    assert ET.tostring(root) == before


def test_separate_prerequisite_frags_keep_the_same_call_and_definition_order() -> None:
    layout = _named([AUTH, {"name": "TF_Init", "prerequisites": ["r2"]}, CHOOSE, SAVE])
    layout["prerequisites"] = IDS[:2]
    choose = cast(list[Row], layout["steps"])[0]
    choose["exchange_ids"] = ["r3"]
    cast(list[Row], choose["substeps"])[0]["exchange_ids"] = ["r3"]
    root, _ = _generate(layout)
    pairs = _branches(root)
    assert _labels(pairs[next(root.iter("ThreadGroup"))]) == [
        "MC_Auth", "MC_Init", "MC_UC1.1", "MC_Finish-v1", "Debug Sampler"]
    assert [n.attrib["testname"] for n in root.iter("TestFragmentController")] == [
        "TF_Auth", "TF_Init", *NAMES[1:]]
    assert [n.findtext(f"*[@name='{EXCHANGE_PROPERTY}']") for n in root.iter("HTTPSamplerProxy")
            ] == IDS
    fragments = cast(list[Row], layout["fragments"])
    fragments[:2] = reversed(fragments[:2])
    with pytest.raises(Har2LoadError):
        validate_layout(layout, IDS)


def _search(first: str, last: str) -> Row:
    return {"uc_id": "UC1", "name": "Search", "prerequisites": [first], "steps": [
        {"id": "find", "name": "Find", "controller": "SC", "exchange_ids": [last], "substeps": []}],
        "fragments": [{"name": "TF_Auth", "prerequisites": [first],
                       "prerequisite_steps": [{**OPEN, "exchange_ids": [first]}]},
                      {"name": "TF_UC1.1", "steps": ["find"]}]}


def test_named_producer_consumer_survive_revisioned_generation_and_offline_review(
        tmp_path: Path) -> None:
    app, ws, first, last = setup(tmp_path)
    layout = _search(first, last)
    layout["fragments"][0]["prerequisite_steps"] = [
        {"id": "auth", "name": "Login", "exchange_ids": [first]}]
    ops = [*declarations(first, last), {"op": "upgrade_jmeter_layout"},
           {"op": "set_jmeter_layout", "layout": layout}]
    app.changes_apply(ws, changes(tmp_path, first, ops))
    assert app.store.load(ws).scenario["jmeter_layout"] == layout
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
    assert review["data"]["rows"][0]["layout"]["step_id"] == "auth"
    _repin(bundle, root, version="0.24.0a2")
    with pytest.raises(Har2LoadError):
        review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=2,
                         review_pin=None)


def test_short_title_bundle_reproduces_only_under_its_original_producer(tmp_path, monkeypatch):
    app, ws, first, last = setup(tmp_path)
    layout = _search(first, last)
    layout["uc_id"] = "UC1.1"
    ops = [*declarations(first, last), {"op": "upgrade_jmeter_layout"},
           {"op": "set_jmeter_layout", "layout": layout}]
    app.changes_apply(ws, changes(tmp_path, first, ops))
    bundle = tmp_path / "historical"
    with monkeypatch.context() as patch:
        patch.setattr("har2load.jmeter_business.render",
                      lambda root, maps, layout, **_: render(root, maps, layout,
                                                             original_titles=True))
        app.generate(ws, targets=("jmeter",), output=bundle)
    root = ET.parse(bundle / jmeter.ARTIFACT).getroot()
    assert _labels(root[0][1]).count("TF_UC1.1") == 1
    with pytest.raises(Har2LoadError, match="Native artifact differs"):
        review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=2,
                         review_pin=None)
    _repin(bundle, root, version="0.26.0a1")
    review = review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=2,
                              review_pin=None)
    assert review["data"]["rows"][1]["layout"]["fragment"] == "TF_UC1.1"
