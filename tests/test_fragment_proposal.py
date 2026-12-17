import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from har2load.application import Application
from har2load.cli import main
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.har_selection import select_har
from har2load.http1_convert import convert_http1
from tests.test_exchange_review_fields import _repin
from tests.test_parameter_application import setup


def example(path):
    app, ws, first, last = setup(path)
    layout = path / "layout.json"
    layout.write_text(json.dumps({"uc_id": "UC1.1", "name": "Catalog", "prerequisites": [first],
        "steps": [{"id": "use", "name": "Use", "controller": "TC", "exchange_ids": [last],
                   "substeps": []}]}))
    digest = hashlib.sha256((path / "source.har").read_bytes()).hexdigest()
    tags = {"schema_version": "1.0", "capture_sha256": digest, "annotated_sha256": None,
            "entry_count": 2, "steps": [
                {"number": 1, "label": "Login", "tf": "TF_Auth", "entries": [0]},
                {"number": 2, "label": "Use", "tf": "TF_UC1.1", "entries": [1]}]}
    return app, ws, layout, tags


def invoke(path, capsys, ws, layout, tags, args, expected=0, **extra):
    tf = path / "tf-map.json"
    tf.write_text(json.dumps(tags))
    pin = extra.get("pin", hashlib.sha256(tf.read_bytes()).hexdigest())
    code = main(["layout", "fragments", str(tf), "--map-sha256", pin, "--workspace", str(ws),
                 "--revision", "1", "--layout", str(layout), *map(str, args)])
    result = json.loads(capsys.readouterr().out)
    assert code == expected, result
    return result


def test_pinned_tf_proposal_is_reviewable_before_apply(tmp_path, capsys):
    app, ws, layout, tags = example(tmp_path)
    out = tmp_path / "change.json"
    check = invoke(tmp_path, capsys, ws, layout, tags, ["--check"])
    write = invoke(tmp_path, capsys, ws, layout, tags, ["--output", out])
    assert check["data"]["change_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert write["data"]["change_sha256"] == check["data"]["change_sha256"]
    assert app.store.load(ws).scenario_revision == 1
    assert invoke(tmp_path, capsys, ws, layout, tags, ["--output", out], 4)["status"] == "error"
    app.changes_validate(ws, out)
    app.changes_apply(ws, out)
    bundle = tmp_path / "bundle"
    assert app.generate(ws, targets=("jmeter",), output=bundle)["status"] == "ok"
    root = ET.parse(bundle / "jmeter/scenario.jmx")
    assert [n.get("testname") for n in root.iter("TestFragmentController")] == [
        "TF_Auth", "TF_UC1.1-Catalog"]
    assert [n.get("testname") for n in root.iter("ModuleController")] == ["MC_Auth", "MC_UC1.1"]
    assert len(list(root.iter("CookieManager"))) == len(list(root.iter("ThreadGroup"))) == 1
    review = review_exchanges(app, ws, bundle, source=None, selection=None, offset=0,
                              limit=2, review_pin=None)
    assert [r["layout"]["fragment"] for r in review["data"]["rows"]] == [
        "TF_Auth", "TF_UC1.1-Catalog"]
    assert review["data"]["rows"][1]["layout"]["declared_fragment"] == "TF_UC1.1"
    # A consistently rehashed handoff must not attribute the same JMX to a different layout.
    report_file = bundle / "report.json"
    report = json.loads(report_file.read_bytes())
    report["jmeter_layout"]["fragments"][0]["name"] = "TF_Other"
    report_file.write_text(json.dumps(report))
    _repin(bundle, root.getroot())
    with pytest.raises(Har2LoadError) as err:
        review_exchanges(app, ws, bundle, source=None, selection=None, offset=0,
                         limit=2, review_pin=None)
    assert err.value.code == "REVIEW_BUNDLE_INVALID"


@pytest.mark.parametrize("damage", ["pin", "har", "gap", "duplicate", "role", "count", "index"])
def test_no_guessing_from_partial_or_ambiguous_evidence(tmp_path, capsys, damage):
    _, ws, layout, tags = example(tmp_path)
    extra = {}
    if damage == "pin":
        extra["pin"] = "0" * 64
    elif damage == "har":
        tags["capture_sha256"] = "0" * 64
    elif damage == "count":
        tags["entry_count"] += 1
    elif damage == "role":
        tags["steps"][1]["tf"] = "TF_Auth"
    else:
        tags["steps"][1]["entries"] = {"gap": [], "duplicate": [0], "index": [True]}[damage]
    out = tmp_path / "bad.json"
    assert invoke(tmp_path, capsys, ws, layout, tags, ["--output", out], 3, **extra)["status"] == (
        "error")
    assert not out.exists() and Application().store.load(ws).scenario_revision == 1


def test_recorded_steps_shortcut_joins_selected_and_converted_har_exactly(tmp_path, capsys):
    p = tmp_path
    app, _, _, tags = example(p)
    original = p / "annotated.har"
    content = json.loads((p / "source.har").read_bytes())
    entries = content["log"]["entries"]
    entries.insert(1, {"request": {"method": "GET", "url": "https://example.invalid/icon"},
                       "response": {"status": 200}})
    for row in entries:
        for side in ("request", "response"):
            row[side].update(httpVersion="HTTP/2", headers=[])
    original.write_text(json.dumps(content))
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    tags.update(annotated_sha256=digest, entry_count=3)
    tags["steps"][1]["entries"] = [2]  # 1 is unassigned but explicitly excluded
    tf = p / "tf-map.json"
    tf.write_text(json.dumps(tags))
    plan, selected = p / "keep.json", p / "selected"
    plan.write_text(json.dumps({"schema_version": "1.0", "index_base": 0, "source_sha256": digest,
        "decisions": [{"start": i, "end": i, "action": "exclude" if i == 1 else "keep",
                       "reason": "explicit"} for i in range(3)]}))
    select_har(original, plan, selected)
    before = selected / "selected.har"
    converted = p / "http1.har"
    convert_http1(before, converted)
    assert before.read_bytes() != converted.read_bytes()
    ws = p / "converted-ws"
    app.import_capture(converted, ws)
    out = p / "change.json"
    map_sha = hashlib.sha256(tf.read_bytes()).hexdigest()
    args = ["layout", "fragments", str(tf), "--map-sha256", map_sha,
            "--business-from", "TF_UC1.1", "--uc-id", "UC1.1", "--name", "Catalog",
            "--workspace", str(ws), "--revision", "1", "--source", str(original),
            "--selection", str(selected)]
    assert main([*args, "--check"]) == 3
    assert json.loads(capsys.readouterr().out)["diagnostics"][0]["code"] == "SELECTION_MISMATCH"
    assert main([*args, "--before-http1", str(original), "--check"]) == 3
    err = json.loads(capsys.readouterr().out)["diagnostics"][0]
    assert err["code"] == "HTTP1_DERIVATION_MISMATCH"
    assert main([*args, "--before-http1", str(before), "--output", str(out)]) == 0
    result = json.loads(capsys.readouterr().out)["data"]
    assert result["selection_sha256"] and not result["workspace_changed"]
    app.changes_validate(ws, out)
    app.changes_apply(ws, out)
    layout = app.store.load(ws).scenario["jmeter_layout"]
    assert layout["fragments"] == [
        {"name": "TF_Auth", "prerequisites": layout["prerequisites"], "prerequisite_steps": [
            {"id": "step1", "name": "Login", "exchange_ids": layout["prerequisites"]}]},
        {"name": "TF_UC1.1", "steps": ["step2"]}]
    assert layout["steps"][0]["controller"] == "SC"
