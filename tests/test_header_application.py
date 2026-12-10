"""Header sources use the existing explicit correlation model, never name heuristics."""

import hashlib
import json
import xml.etree.ElementTree as ET

import pytest
from test_runtime_application import digest_tree, setup


@pytest.mark.parametrize("name", ["X-Token", "x-token", "X-TOKEN"])
def test_header_source_generation_maps_privacy_and_revision_are_preserved(
    tmp_path, monkeypatch, name,
):
    app, workspace = setup(tmp_path, selector={"dialect": "name_v1", "name": name},
                           area="response_headers", occurrence=1, text_consumer=True)
    before = digest_tree(workspace)
    model = app.store.load(workspace).scenario

    def forbidden(*args, **kwargs):
        pytest.fail("Preparation must not resolve or execute native header sources")

    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.socket", forbidden)
    monkeypatch.setattr("os.getenv", forbidden)
    output = tmp_path / "generated"
    checked = app.generate(workspace, revision=2)
    result = app.generate(workspace, output=output, revision=2)
    assert checked["status"] == result["status"] == "ok", result
    assert checked["data"]["report_sha256"] == result["data"]["report_sha256"]
    assert "recorded" not in json.dumps(result)
    assert digest_tree(workspace) == before
    report = json.loads((output / "report.json").read_bytes())
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert report["report_schema_version"] == "1.7"
    assert report["generation"]["response_header_policy"] == "target_specific"
    assert report["generation"]["native_status_policy"] == "target_specific"
    assert report["targets"]["loadrunner"]["native_status_policy"] == (
        "markers_only_native_status_v1")
    assert report["generation"]["runtime_validation"] == "not_run"
    assert report["generation"]["profile_version"] == "5"
    for target in ("jmeter", "loadrunner"):
        assert report["targets"][target]["profile_version"] == "5"
        if target == "loadrunner":
            assert report["targets"][target]["response_header_policy"] == (
                "native_response_headers_v1")
        rows = [r for r in report["source_map"]
                if r["target"] == target and r["kind"] == "extractor"]
        assert len(rows) == 1 and rows[0]["status"] == "generated"
        assert rows[0]["artifact_sha256"] == manifest["files"][rows[0]["artifact"]]
        for path in (output / target).rglob("*"):
            if path.is_file():
                assert b"recorded" not in path.read_bytes()
    for path, digest in manifest["files"].items():
        assert hashlib.sha256((output / path).read_bytes()).hexdigest() == digest
    tree = ET.parse(output / "jmeter/scenario.jmx")
    producer, consumer = tree.iter("HTTPSamplerProxy")
    branch = next(b[i + 1] for b in tree.iter("hashTree") for i, n in enumerate(b)
                  if n is producer)
    child, = tree.iter("RegexExtractor")
    assert child in branch
    assert child.findtext("*[@name='RegexExtractor.useHeaders']") == "true"
    assert child.findtext("*[@name='RegexExtractor.refname']") == "token"
    assert consumer.findtext(".//*[@name='Argument.value']") == "${token}"
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
    source = report["variables"][0]["formation"]["native_header"]
    assert source["target_policies"] == {"jmeter": "native_header_occurrence_v1",
                                         "loadrunner": "native_response_headers_v1"}
    assert source["refresh"] == "declared_producer_attempt"
    assert source["cookie_jar_used"] is False and source["har_parity"] == "unverified"
    assert model == app.store.load(workspace).scenario
    assert app.generate(workspace, revision=1)["status"] == "ok"


def test_jmeter_only_header_report_does_not_claim_loadrunner_validation(tmp_path):
    app, ws = setup(tmp_path, selector={"dialect": "name_v1", "name": "X-Token"},
                    area="response_headers", occurrence=1, text_consumer=True)
    out = tmp_path / "out"
    assert app.generate(ws, targets=("jmeter",), output=out)["status"] == "ok"
    report = json.loads((out / "report.json").read_bytes())
    target = report["targets"]["jmeter"]
    assert report["generation"]["response_header_policy"] == "native_header_occurrence_v1"
    assert target["response_header_policy"] == "native_header_occurrence_v1"
    assert any("do not validate live response size" in s for s in target["limitations"])
    assert report["generation"]["failure_changes_json_type"] is False
    header = report["variables"][0]["formation"]["native_header"]
    assert header["policy"] == "native_header_occurrence_v1"
    assert header["target_policies"] == {"jmeter": header["policy"]}


def test_unused_header_extractor_is_not_dropped(tmp_path):
    app, workspace = setup(tmp_path, selector={"dialect": "name_v1", "name": "X-Token"},
                           area="response_headers", unused=True)
    output = tmp_path / "generated"
    assert app.generate(workspace, output=output)["data"]["generation_status"] == "partial"
    report = json.loads((output / "report.json").read_bytes())
    assert [r["target"] for r in report["source_map"] if r["kind"] == "extractor"
            and r["status"] == "generated"] == ["loadrunner"]
    assert not (output / "jmeter").exists()


def test_required_header_uniqueness_is_not_rewritten_as_first_occurrence(tmp_path):
    app, ws = setup(tmp_path, selector={"dialect": "name_v1", "name": "X-Token"},
                    area="response_headers", text_consumer=True)
    assert app.validate(ws)["data"]["captured_failures"] == 0
    result = app.generate(ws, output=tmp_path / "out")
    assert result["data"]["generation_status"] == "partial"
    assert ("JMETER_NATIVE_EXTRACTOR_UNSUPPORTED", "e") in {
        (d["code"], d["entity_id"]) for d in result["diagnostics"]}
    assert not (tmp_path / "out/jmeter").exists()
    assert result["data"]["targets"]["loadrunner"]["status"] == "generated"


def test_cookie_extraction_remains_separate_from_native_cookie_jar(tmp_path):
    app, workspace = setup(tmp_path, selector={"dialect": "name_v1", "name": "SID"},
                           area="response_cookies")
    result = app.generate(workspace)
    assert result["status"] == "error"
    assert all(t["status"] == "blocked" for t in result["data"]["targets"].values())


def test_out_of_native_header_profile_does_not_mutate_valid_model(tmp_path):
    app, workspace = setup(tmp_path, selector={"dialect": "name_v1", "name": "X Token"},
                           area="response_headers")
    before = digest_tree(workspace)
    result = app.generate(workspace)
    assert result["status"] == "error"
    assert all(t["status"] == "blocked" for t in result["data"]["targets"].values())
    assert digest_tree(workspace) == before
