"""Public CLI regression: a redirect is evidence, never a request-scheduling instruction."""

import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from har2load.application import Application
from har2load.cli import main
from har2load.domain import GroupingPolicy, Har2LoadError
from har2load.grouping import StepGrouper
from har2load.scenario import ScenarioEditor
from har2load.serialization import canonical_bytes
from tests.test_source_order_policy import write_historical_manifest


def source(tmp_path):
    base = "https://example.invalid"
    entries = [
        {"startedDateTime": f"2026-12-01T10:00:0{second}Z", "time": 0,
         "request": {"method": "GET", "url": base + path}, "response": response}
        for second, path, response in (
            (3, "/start", {"status": 302, "redirectURL": "/finish?x=1",
                           "headers": [{"name": "Location", "value": "finish?x=1"}]}),
            (1, "/background", {"status": 200}),
            (2, "/finish?x=1", {"status": 200}),
        )
    ]
    path = tmp_path / "source.har"
    path.write_text(json.dumps({"log": {"entries": entries}}))
    return path


def test_redirect_inspection_is_read_only_and_cli_preserves_order(tmp_path, capsys):
    har, ws = source(tmp_path), tmp_path / "ws"
    assert main(["import", str(har), "--workspace", str(ws)]) == 0
    capsys.readouterr()
    before = {p.name: p.read_bytes() for p in ws.iterdir()}
    inspect = ["inspect", "--workspace", str(ws), "--section", "redirects", "--revision", "1"]
    assert main(inspect) == 0
    result = json.loads(capsys.readouterr().out)
    row, = json.loads(result["data"]["content"])["redirects"]
    assert row["source_index"] == 0 and row["location_state"] == "agrees"
    assert row["match_state"] == "one_observed" and row["candidates"][0]["source_index"] == 2
    assert {p.name: p.read_bytes() for p in ws.iterdir()} == before
    out = tmp_path / "out"
    assert main(["generate", "--workspace", str(ws), "--target", "jmeter", "--output", str(out),
                 "--sampler-label-query"]) == 0
    nodes = list(ET.parse(out / "jmeter/scenario.jmx").iter("HTTPSamplerProxy"))
    assert [s.get("testname") for s in nodes] == ["start", "background", "finish?x=1"]
    for s in nodes:
        for prop in ("follow_redirects", "auto_redirects"):
            assert s.findtext(f"*[@name='HTTPSampler.{prop}']") == "false"


def test_legacy_audit_works_but_conflicting_jmeter_order_is_rejected(tmp_path):
    har = source(tmp_path)
    app = Application()
    capture = app.importer.parse(har.read_bytes())
    old = StepGrouper().group(capture, policy=GroupingPolicy.LEGACY_TIMESTAMP)
    ws = tmp_path / "legacy"
    ws.mkdir()
    (ws / "capture.har").write_bytes(har.read_bytes())
    initial = canonical_bytes(ScenarioEditor().initial(capture, old))
    (ws / "scenario.json").write_bytes(initial)
    write_historical_manifest(ws, "2.0", capture.sha256, hashlib.sha256(initial).hexdigest())
    assert [e["source_index"] for e in app.summary(ws)["data"]["entries"]] == [1, 2, 0]
    result = app.generate(ws, targets=("jmeter",))
    assert result["status"] == "error"
    assert any(d["code"] == "JMETER_HAR_ORDER_REQUIRED" for d in result["diagnostics"])


@pytest.mark.parametrize("options", [{"argument_mode": "raw"}, {"include_query": True}])
def test_jmeter_controls_do_not_silently_change_loadrunner_only_generation(tmp_path, options):
    ws, out = tmp_path / "ws", tmp_path / "out"
    app = Application()
    app.import_capture(source(tmp_path), ws)
    with pytest.raises(Har2LoadError, match="Invalid JMeter generation options"):
        app.generate(ws, output=out, targets=("loadrunner",), **options)
    assert not out.exists()
