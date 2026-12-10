"""Use the same revisioned CLI contract as the scenario author."""

import json
import xml.etree.ElementTree as ET
from dataclasses import replace

from har2load.cli import main
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import JMeterGenerator
from tests.test_changes_application import write_change
from tests.test_parameter_application import changes, declarations, setup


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


def test_unused_capture_label_does_not_block_declared_layout():
    request = NativeRequest("r1", "g", "GET", "https://example.invalid/", (), None, "none")
    candidate = RequestPlan((request,), (NativeGroup("g", "Open ${tenant}", ("r1",)),))
    gen = JMeterGenerator()
    assert gen.generate(candidate).status == "blocked"
    layout = {"uc_id": "UC1", "name": "Search", "prerequisites": [],
              "steps": [{"id": "find", "name": "FindRoom", "controller": "SC",
                         "exchange_ids": ["r1"], "substeps": []}]}
    build = gen.generate(replace(candidate, jmeter_layout=layout))
    assert build.status == "generated"
    assert b"Open ${tenant}" not in build.files["jmeter/scenario.jmx"]


def test_native_extractor_stays_on_prerequisite_before_business_consumer(tmp_path):
    app, ws, first, last = setup(tmp_path)
    layout = {"uc_id": "UC1", "name": "Search", "prerequisites": [first],
              "steps": [{"id": "find", "name": "FindRoom", "controller": "SC",
                         "exchange_ids": [last], "substeps": []}]}
    app.changes_apply(ws, changes(tmp_path, first, [*declarations(first, last),
        {"op": "upgrade_jmeter_layout"}, {"op": "set_jmeter_layout", "layout": layout}]))
    dest = tmp_path / "generated"
    assert app.generate(ws, output=dest, targets=("jmeter",))["status"] == "ok"
    xml = ET.parse(dest / "jmeter/scenario.jmx")
    producer, consumer = xml.iter("HTTPSamplerProxy")
    assert [s.findtext("*[@name='Har2Load.exchange_id']") for s in (producer, consumer)] == [
        first, last]
    post, = xml.iter("JSONPostProcessor")
    branch = next(b[i + 1] for b in xml.iter("hashTree") for i, n in enumerate(b)
                  if n is producer)
    assert post in branch
    assert post.findtext("*[@name='JSONPostProcessor.referenceNames']") == "order_id"
    assert "${order_id}" in consumer.findtext(".//*[@name='Argument.value']")
    assert not any(n.tag.startswith("JSR223") for n in xml.iter())
