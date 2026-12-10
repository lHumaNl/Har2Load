"""Synthetic authoring-to-JMX acceptance; no browser, HTTP or JMeter execution."""

import hashlib
import json
import xml.etree.ElementTree as ET

from har2load.application import Application
from har2load.cli import main
from tests.test_parameter_application import changes, declarations


def test_one_confirmed_rule_wires_over_one_hundred_consumers(tmp_path, capsys):
    source = tmp_path / "source.har"
    literal = "synthetic-8d35c13b"
    rows = [{"request": {"method": "GET", "url": "https://example.invalid/start"},
             "response": {"status": 200, "content": {
                 "mimeType": "application/json", "text": json.dumps({"id": literal})}}}]
    for _ in range(101):
        rows.append({"request": {"method": "POST", "url": "https://example.invalid/use",
                     "postData": {"mimeType": "application/json",
                                  "text": json.dumps({"order": literal, "page": 1})}},
                     "response": {"status": 200}})
    source.write_text(json.dumps({"log": {"entries": rows}}))
    ws = tmp_path / "ws"
    app = Application()
    app.import_capture(source, ws)
    producer = app.summary(ws)["data"]["entries"][0]["id"]
    ops = declarations(producer, "unused")[1:]
    ops[0]["variable"]["value_type"] = "string"
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    argv = ["bulk", "bindings", "--variable", "var_id", "--workspace", str(ws),
            "--revision", "2"]
    assert main([*argv, "--check"]) == 0
    result = capsys.readouterr().out
    assert literal not in result
    preview = json.loads(result)["data"]
    out = tmp_path / "proposal.json"
    assert main([*argv, "--output", str(out), "--preview-pin", preview["preview_pin"]]) == 0
    assert capsys.readouterr().out and app.store.load(ws).scenario_revision == 2
    assert hashlib.sha256(out.read_bytes()).hexdigest() == preview["change_sha256"]
    assert len(json.loads(out.read_bytes())["operations"]) == 101
    app.changes_validate(ws, out)
    app.changes_apply(ws, out)
    bundle = tmp_path / "bundle"
    assert app.generate(ws, targets=("jmeter",), output=bundle)["status"] == "ok"
    tree = ET.parse(bundle / "jmeter/scenario.jmx")
    assert len(tree.findall(".//JSONPostProcessor")) == 1
    assert sum(node.text == '{"order": "${order_id}", "page": 1}'
               for node in tree.iter("stringProp")) == 101
