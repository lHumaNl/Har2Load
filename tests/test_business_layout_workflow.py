"""Use the same revisioned CLI contract as the scenario author."""

import json
import xml.etree.ElementTree as ET
from dataclasses import replace

from har2load import jmeter_runtime
from har2load.application import Application
from har2load.cli import main
from har2load.jmeter import JMeterGenerator
from tests.test_changes_application import write_change
from tests.test_jmeter_runtime import plan, variable


def test_author_apply_inspect_generate_and_clear(tmp_path, capsys):
    ws, har = tmp_path / "ws", tmp_path / "capture.har"
    har.write_text(json.dumps({"log": {"entries": [
        {"request": {"method": "GET", "url": "https://example.invalid/" + path},
         "response": {"status": 200}} for path in ("login", "rooms?a=1", "save")
    ]}}))

    def cli(*args):
        assert main(list(map(str, args))) == 0
        return json.loads(capsys.readouterr().out)["data"]

    cli("import", har, "--workspace", ws)
    ids = [row["id"] for row in cli("summary", "--workspace", ws)["entries"]]
    layout = {"uc_id": "UC1.3", "name": "CreateBooking", "prerequisites": ids[:1], "steps": [
        {"id": "fill", "name": "FillData", "controller": "TC", "exchange_ids": ids[1:2],
         "substeps": [{"id": "select", "name": "SelectRoom", "exchange_ids": ids[1:2]}]},
        {"id": "save", "name": "SaveBooking", "controller": "SC", "exchange_ids": ids[2:],
         "substeps": []}]}
    change = write_change(tmp_path, ids[0], [
        {"op": "upgrade_jmeter_layout"}, {"op": "set_jmeter_layout", "layout": layout}])
    cli("changes", "validate", change, "--workspace", ws)
    cli("changes", "apply", change, "--workspace", ws)
    inspect = ("inspect", "--workspace", ws, "--section", "jmeter-layout")
    assert json.loads(cli(*inspect, "--revision", 2)["content"]) == layout
    assert json.loads(cli(*inspect, "--revision", 1)["content"]) is None
    outputs = []
    for rev in (1, 2):
        dest = tmp_path / f"gen{rev}"
        cli("generate", "--workspace", ws, "--revision", rev, "--output", dest)
        outputs.append(dest)
    old, new = outputs
    report = json.loads((new / "report.json").read_bytes())
    assert report["jmeter_layout"] == layout
    assert report["targets"]["jmeter"]["business_layout_policy"] == "declared_uc_v1"
    assert "business_layout_policy" not in json.loads(
        (old / "manifest.json").read_bytes())["targets"]["jmeter"]
    assert (old / "loadrunner/Action.c").read_bytes() == (new / "loadrunner/Action.c").read_bytes()
    xml = ET.parse(new / "jmeter/scenario.jmx")
    assert [s.get("testname") for s in xml.iter("TransactionController")] == [
        "TC_UC1.3-CreateBooking", "TC_UC1.3-CreateBooking_1-FillData"]
    assert {s.get("testname") for s in xml.iter("GenericController")} >= {
        "SC_UC1.3-CreateBooking_1.1-SelectRoom", "SC_UC1.3-CreateBooking_2-SaveBooking"}
    assert [s.get("testname") for s in xml.iter("HTTPSamplerProxy")] == ["login", "rooms", "save"]
    rows = {r["entity_id"]: r for r in report["source_map"] if r["target"] == "jmeter"
            and r["kind"] == "request"}
    assert "TC_UC1.3-CreateBooking" not in rows[ids[0]]["locator"]["component_path"]
    assert rows[ids[1]]["locator"]["component_path"][-2:] == [
        "SC_UC1.3-CreateBooking_1.1-SelectRoom", "rooms"]
    clear = write_change(tmp_path, ids[0], [{"op": "set_jmeter_layout", "layout": None}],
                         identifier="clear", base=2)
    cli("changes", "apply", clear, "--workspace", ws)
    restored = tmp_path / "restored"
    cli("generate", "--workspace", ws, "--output", restored, "--target", "jmeter")
    jmx = "jmeter/scenario.jmx"
    assert (restored / jmx).read_bytes() == (old / jmx).read_bytes()


def test_host_lowering_only_changes_the_http_request_preprocessor():
    candidate = replace(plan(), jmeter_layout={
        "uc_id": "UC1", "name": "Search", "prerequisites": [],
        "steps": [{"id": "find", "name": "FindRoom", "controller": "TC",
                   "exchange_ids": ["r1"], "substeps": []}]})
    build = JMeterGenerator(host_defaults=True).generate(candidate)
    root = ET.fromstring(build.files["jmeter/scenario.jmx"])
    init, request = root.iter("JSR223PreProcessor")
    script = "stringProp[@name='script']"
    assert init.findtext(script) == jmeter_runtime.SCRIPT
    assert request.findtext(script) == jmeter_runtime.HOST_DEFAULTS_SCRIPT


def test_unused_capture_label_does_not_block_declared_layout():
    candidate = plan()
    candidate = replace(candidate, groups=(replace(candidate.groups[0], name="Open ${tenant}"),))
    gen = JMeterGenerator()
    assert gen.generate(candidate).status == "blocked"
    layout = {"uc_id": "UC1", "name": "Search", "prerequisites": [],
              "steps": [{"id": "find", "name": "FindRoom", "controller": "SC",
                         "exchange_ids": ["r1"], "substeps": []}]}
    build = gen.generate(replace(candidate, jmeter_layout=layout))
    assert build.status == "generated"
    assert b"Open ${tenant}" not in build.files["jmeter/scenario.jmx"]


def test_public_processor_label_uses_declaration_not_sorted_id_order(tmp_path):
    ws, src = tmp_path / "ws", tmp_path / "record.har"
    src.write_text(json.dumps({"log": {"entries": [{"request": {
        "method": "GET", "url": "https://example.invalid/search"}, "response": {"status": 200}}]}}))
    app = Application()
    app.import_capture(src, ws)
    eid = app.summary(ws)["data"]["entries"][0]["id"]
    base = variable({"kind": "generated", "generator": "uuid"})
    z = {"op": "upsert_variable", "variable": {**base, "id": "z", "name": "roomId"}}
    a = {"op": "upsert_variable", "variable": {**base, "id": "a", "name": "deskId"}}
    layout = {"uc_id": "UC1", "name": "Search", "prerequisites": [],
              "steps": [{"id": "find", "name": "FindRoom", "controller": "SC",
                         "exchange_ids": [eid], "substeps": []}]}
    app.changes_apply(ws, write_change(tmp_path, eid, [z, a]))
    app.changes_apply(ws, write_change(tmp_path, eid, [{"op": "upgrade_jmeter_layout"},
        {"op": "set_jmeter_layout", "layout": layout}, z], base=2, identifier="layout"))
    app.changes_apply(ws, write_change(tmp_path, eid, [{"op": "remove_variable", "id": "z"}, z],
                                       base=3, identifier="redeclare"))
    for rev, names in ((3, "roomId,deskId"), (4, "deskId,roomId")):
        dest = tmp_path / f"gen{rev}"
        app.generate(ws, revision=rev, output=dest, targets=("jmeter",))
        xml = ET.parse(dest / "jmeter/scenario.jmx")
        assert next(xml.iter("JSR223PreProcessor")).get("testname") == (
            names + " <<< JSR223 PreProcessor")
