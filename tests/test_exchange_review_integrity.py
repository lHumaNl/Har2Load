import hashlib
import json

import pytest

from har2load.application import Application
from har2load.cli import main
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from tests.test_parameter_application import changes, declarations, setup


def _review(app, workspace, bundle):
    return review_exchanges(app, workspace, bundle, source=None, selection=None,
                            offset=0, limit=1, review_pin=None)


def test_review_does_not_follow_head_after_generation(tmp_path):
    app, ws, producer, consumer = setup(tmp_path)
    bundle = tmp_path / "bundle"
    app.generate(ws, targets=("jmeter",), output=bundle)
    app.changes_apply(ws, changes(tmp_path, producer, declarations(producer, consumer)))
    assert app.summary(ws)["scenario_revision"] == 2
    result = _review(app, ws, bundle)
    assert result["scenario_revision"] == 1
    assert result["data"]["rows"][0]["producers"]["count"] == 0


@pytest.mark.parametrize("damage", ["revision", "kind", "model", "file_traversal", "xml_dtd"])
def test_invalid_metadata_or_xml_never_succeeds(tmp_path, damage):
    app, ws, _, _ = setup(tmp_path)
    bundle = tmp_path / "bundle"
    app.generate(ws, targets=("jmeter",), output=bundle)
    meta = bundle / "manifest.json"
    manifest = json.loads(meta.read_bytes())
    if damage == "revision":
        manifest["scenario_revision"] = True
    elif damage == "model":
        manifest["model_sha256"] = "0" * 64
    elif damage == "kind":
        manifest["kind"] = "generated_runtime_artifacts"
    elif damage == "file_traversal":
        manifest["files"]["../../secret"] = "0" * 64
    else:
        jmx = bundle / "jmeter/scenario.jmx"
        report = bundle / "report.json"
        original = manifest["files"]["jmeter/scenario.jmx"]
        jmx.write_bytes(b'<!DOCTYPE test [<!ENTITY x SYSTEM "file:///never">]><test>&x;</test>')
        digest = hashlib.sha256(jmx.read_bytes()).hexdigest()
        report.write_bytes(report.read_bytes().replace(original.encode(), digest.encode()))
        manifest["files"]["jmeter/scenario.jmx"] = digest
        manifest["files"]["report.json"] = hashlib.sha256(report.read_bytes()).hexdigest()
        manifest["report_sha256"] = manifest["files"]["report.json"]
    meta.write_text(json.dumps(manifest))
    with pytest.raises(Har2LoadError, match="consistent generated bundle") as exc:
        _review(app, ws, bundle)
    assert exc.value.code == "REVIEW_BUNDLE_INVALID"


def test_matching_workspace_required(tmp_path):
    app, ws, _, _ = setup(tmp_path)
    bundle = tmp_path / "bundle"
    app.generate(ws, targets=("jmeter",), output=bundle)
    other = tmp_path / "other.har"
    other.write_text('{"log":{"entries":[{}]}}')
    different = tmp_path / "other-workspace"
    Application().import_capture(other, different)
    with pytest.raises(Har2LoadError) as exc:
        _review(app, different, bundle)
    assert exc.value.code == "REVIEW_WORKSPACE_MISMATCH"


@pytest.mark.parametrize("damage", ["producer", "incompatible", "missing_binding"])
def test_rehashed_report_with_inconsistent_producer_or_binding_fails_cli(tmp_path, capsys, damage):
    app, ws, first, last = setup(tmp_path)
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    bundle = tmp_path / "bundle"
    app.generate(ws, targets=("jmeter",), output=bundle)
    report_file, meta = bundle / "report.json", bundle / "manifest.json"
    report = json.loads(report_file.read_bytes())
    if damage == "missing_binding":
        report["source_map"] = [r for r in report["source_map"]
                                if (r["target"], r["kind"]) != ("jmeter", "binding")]
    else:
        report["generation"]["producer_version"] = "0.11.0a1"
        if damage == "incompatible":
            report["producer_version"] = "0.11.0a1"
    report_file.write_text(json.dumps(report))
    manifest = json.loads(meta.read_bytes())
    manifest["report_sha256"] = manifest["files"]["report.json"] = hashlib.sha256(
        report_file.read_bytes()).hexdigest()
    meta.write_text(json.dumps(manifest))
    assert main(["review", "exchanges", "--workspace", str(ws), "--bundle", str(bundle)]) == 3
    diag = json.loads(capsys.readouterr().out)["diagnostics"][0]
    assert diag["code"] == ("REVIEW_EXCHANGE_MISMATCH" if damage == "missing_binding"
                            else "REVIEW_BUNDLE_INVALID")


@pytest.mark.parametrize("damage", ["check_value", "binding_index"])
def test_rehashed_booleans_cannot_stand_in_for_numbers(tmp_path, capsys, damage):
    if damage == "check_value":
        app, ws, first, last = setup(tmp_path, body='{"id":1}')
        app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    else:
        from tests.test_exchange_review_fields import _declarations

        app = Application()
        raw, ws = tmp_path / "source.har", tmp_path / "ws"
        request = {"method": "GET", "url": "https://example.invalid/x",
                   "headers": [{"name": "X-Id", "value": "original"}]}
        response = {"status": 200, "content": {"mimeType": "text/plain", "text": "ok"}}
        raw.write_text(json.dumps({"log": {"entries": [{"request": request,
                                                        "response": response}]}}))
        app.import_capture(raw, ws)
        first = app.summary(ws)["data"]["entries"][0]["id"]
        ops = _declarations(first, {"area": "request_header", "index": 0}, False)
        ops[0]["variable"]["source"]["value"] = "PRIVATE_REPLACEMENT"
        app.changes_apply(ws, changes(tmp_path, first, ops))
    bundle = tmp_path / "gen"
    app.generate(ws, targets=("jmeter",), output=bundle)
    args = ["review", "exchanges", "--workspace", str(ws), "--bundle", str(bundle)]
    assert main(args) == 0
    capsys.readouterr()
    report_file, meta = bundle / "report.json", bundle / "manifest.json"
    r = json.loads(report_file.read_bytes())
    if damage == "check_value":
        check = r["extraction_checks"][0]
        assert check["value"] == 1 and type(check["value"]) is int
        check["value"] = True
    else:
        loc = next(row["binding_location"] for row in r["source_map"] if
                   row["kind"] == "binding" and row["target"] == "jmeter")
        assert type(loc["index"]) is int and loc["index"] == 0
        loc["index"] = False
    report_file.write_text(json.dumps(r))
    manifest = json.loads(meta.read_bytes())
    manifest["report_sha256"] = manifest["files"]["report.json"] = hashlib.sha256(
        report_file.read_bytes()).hexdigest()
    meta.write_text(json.dumps(manifest))
    assert main(args) == 3
    raw_output = capsys.readouterr().out
    assert "PRIVATE_REPLACEMENT" not in raw_output
    assert json.loads(raw_output)["diagnostics"][0]["code"] in (
        "REVIEW_BUNDLE_INVALID", "REVIEW_EXCHANGE_MISMATCH")
