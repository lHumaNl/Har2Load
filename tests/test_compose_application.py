"""Exercise the public composition boundary with real, strictly synthetic generated bundles."""

import hashlib
import json
import os
import shlex
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from har2load.application import Application
from har2load.cli import main
from har2load.jmeter import ARTIFACT, JMeterGenerator
from tests.test_parameter_application import changes, setup
from tests.test_parameters import binding, variable


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def hashes(root):
    return {p.relative_to(root): digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def make_bundle(root, name, target="jmeter", *, query=""):
    app = Application()
    source, ws, bundle = (root / (name + suffix) for suffix in (".har", "-ws", "-gen"))
    source.write_text(json.dumps({"log": {"entries": [{
        "request": {"method": "GET", "url": "https://synthetic.invalid/PRIVATE_" + name + query},
        "response": {"status": 200, "content": {"mimeType": "text/plain", "text": "ok"}}}]}}))
    app.import_capture(source, ws)
    targets = ("jmeter", "loadrunner") if target == "both" else (target,)
    assert app.generate(ws, output=bundle, targets=targets, host_layout="auto")["status"] != "error"
    return bundle


def invoke(capsys, a, b, *options, code=0, labels=("TF_UC1", "TF_UC1.1")):
    actual = main(["compose", "jmeter", "--uc", labels[0], str(a), "--uc", labels[1], str(b),
                   *map(str, options)])
    public = capsys.readouterr().out
    assert "PRIVATE_" not in public and str(a) not in public
    assert actual == code, public
    return json.loads(public)


def force_policy(patch: pytest.MonkeyPatch, **options: object) -> None:
    patch.setattr("har2load.generation.JMeterGenerator",
                  lambda **kw: JMeterGenerator(**(kw | options)))


def legacy_bundle(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    with monkeypatch.context() as patch:
        force_policy(patch, legacy_sampler_labels=True, argument_mode="raw")
        return old_producer(make_bundle(root, "legacy"))


def old_producer(bundle: Path, version: str = "0.16.0a1") -> Path:
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    report = json.loads((bundle / "report.json").read_bytes())
    report["producer_version"] = report["generation"]["producer_version"] = version
    if report["targets"]["jmeter"].get("host_layout") == "defaults":
        root = ET.parse(bundle / ARTIFACT).getroot()
        plan, branch = root[0]
        assert branch[0].get("testname") == "UDV Target"
        plan.find("elementProp/collectionProp").extend(branch[0][0])
        del branch[:2]
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        (bundle / ARTIFACT).write_bytes(data)
        sha = manifest["files"][ARTIFACT] = digest(data)
        report["generation"]["native_artifact_digests"][ARTIFACT] = sha
        for row in report["source_map"]:
            if row.get("artifact") == ARTIFACT:
                row["artifact_sha256"] = sha
    repin(bundle, manifest, report)
    return bundle


def test_current_static_panel_cannot_be_claimed_by_historical_producer(tmp_path, capsys):
    a, b = make_bundle(tmp_path, "first"), make_bundle(tmp_path, "second")
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    report["producer_version"] = report["generation"]["producer_version"] = "0.24.0a2"
    repin(b, manifest, report)
    assert invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]["code"] == (
        "COMPOSE_JMX_INVALID")


def test_no_legacy_composition_with_inner_location(tmp_path, capsys, monkeypatch):
    a, b = legacy_bundle(tmp_path, monkeypatch), make_bundle(tmp_path, "second")
    manifest = json.loads((a / "manifest.json").read_bytes())
    report = json.loads((a / "report.json").read_bytes())
    report["parameters"]["bindings"].append({
        "location": {"area": "request_json", "pointer": "/value", "inner_pointer": "/id"}})
    repin(a, manifest, report)
    assert invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]["code"] == (
        "COMPOSE_BUNDLE_INVALID")


def change_label_policy(bundle: Path, policy: object, *, remove: bool = False) -> None:
    manifest_path, report_path = bundle / "manifest.json", bundle / "report.json"
    manifest = json.loads(manifest_path.read_bytes())
    report = json.loads(report_path.read_bytes())
    for metadata in (manifest, report):
        target = metadata["targets"]["jmeter"]
        if remove:
            target.pop("sampler_label_policy")
            target.pop("jmeter_argument_mode", None)
        else:
            target["sampler_label_policy"] = policy
    repin(bundle, manifest, report)


def repin(bundle: Path, manifest: dict, report: dict) -> None:
    report_path, manifest_path = bundle / "report.json", bundle / "manifest.json"
    report_path.write_text(json.dumps(report))
    manifest["report_sha256"] = manifest["files"]["report.json"] = digest(report_path.read_bytes())
    manifest_path.write_text(json.dumps(manifest))


def test_historical_producer_cannot_claim_endpoint_policy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    a, b = make_bundle(tmp_path, "first"), make_bundle(tmp_path, "repinned")
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    report["producer_version"] = report["generation"]["producer_version"] = "0.15.0a1"
    repin(b, manifest, report)
    error = invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_BUNDLE_INVALID" and "UC input #2" in error["message"]


def static_binding_bundles(root: Path) -> tuple[Path, Path, Path]:
    app, workspace, producer, _ = setup(root)
    bundles = tuple(root / name for name in ("plain", "named", "renamed"))
    app.generate(workspace, targets=("jmeter",), output=bundles[0], host_layout="defaults")
    record = variable(name="item", source={"kind": "literal", "value": "create"})
    location = binding(exchange_id=producer, location={"area": "request_path", "index": 0})
    operations = [{"op": "upsert_variable", "variable": record},
                  {"op": "upsert_binding", "binding": location}]
    app.changes_apply(workspace, changes(root, producer, operations))
    app.generate(workspace, targets=("jmeter",), output=bundles[1], host_layout="defaults")
    operations = [{"op": "upsert_variable", "variable": {**record, "name": "other"}}]
    app.changes_apply(workspace, changes(root, producer, operations, "rename", 2))
    app.generate(workspace, targets=("jmeter",), output=bundles[2], host_layout="defaults")
    return bundles


@pytest.mark.parametrize("legacy_first", [False, True])
def test_shared_step_checks_legacy_folded_binding_in_pinned_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    legacy_first: bool,
) -> None:
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    with monkeypatch.context() as patch:
        force_policy(patch, legacy_sampler_labels=True, argument_mode="raw")
        _, bound, _ = static_binding_bundles(old_dir)
        old_producer(bound)
    plain, _, _ = static_binding_bundles(new_dir)
    inputs = (bound, plain) if legacy_first else (plain, bound)
    invoke(capsys, *inputs, "--check")
    uses = []
    for label, src in zip(("TF_UC1", "TF_UC1.1"), inputs, strict=True):
        first = ET.parse(src / ARTIFACT).find(".//TestFragmentController")
        group = first.findtext("stringProp[@name='TestPlan.comments']")
        uses.append({"uc": label, "groups": [group],
                     "manifest_sha256": digest((src / "manifest.json").read_bytes())})
    proposal = tmp_path / "share.json"
    proposal.write_text(json.dumps({"schema_version": "1.0", "blocks": [{
        "name": "TF_Common", "decision": "user_confirmed", "reason": "Synthetic trial",
        "uses": uses}]}))
    result = invoke(capsys, *inputs, "--shared-steps", proposal, "--check", code=3)
    assert result["diagnostics"][0]["code"] == "COMPOSE_SHARED_MISMATCH"


@pytest.mark.parametrize("recipient,donor", [(0, 1), (1, 0), (1, 2)])
def test_reject_rehashed_jmx_with_added_removed_or_renamed_folded_bindings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], recipient: int, donor: int,
) -> None:
    bundles = static_binding_bundles(tmp_path)
    source, valid = bundles[recipient], bundles[donor]
    invoke(capsys, valid, source, "--check")
    manifest = json.loads((source / "manifest.json").read_bytes())
    report = json.loads((source / "report.json").read_bytes())
    replacement = (valid / ARTIFACT).read_bytes()  # Canonical metadata AND corresponding testname.
    assert replacement != (source / ARTIFACT).read_bytes()
    (source / ARTIFACT).write_bytes(replacement)
    sha = manifest["files"][ARTIFACT] = digest(replacement)
    report["generation"]["native_artifact_digests"][ARTIFACT] = sha
    for row in report["source_map"]:
        if row.get("artifact") == ARTIFACT:
            row["artifact_sha256"] = sha
    repin(source, manifest, report)
    error = invoke(capsys, valid, source, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_JMX_INVALID" and "UC input #2" in error["message"]


def test_mixed_bundle_composition_preserves_source_provenance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = legacy_bundle(tmp_path, monkeypatch), make_bundle(tmp_path, "new")
    before = [hashes(a), hashes(b)]
    output = tmp_path / "combined"
    invoke(capsys, a, b, "--output", output)
    sources = json.loads((output / "composition.json").read_bytes())["sources"]
    for source, original in zip(sources, before, strict=True):
        assert source["manifest_sha256"] == original[Path("manifest.json")]
        assert source["jmx_sha256"] == original[Path("jmeter/scenario.jmx")]
    assert before == [hashes(a), hashes(b)]


@pytest.mark.parametrize("legacy,policy,remove,code", [
    (True, "endpoint_v1", False, "COMPOSE_JMX_INVALID"),
    (False, None, True, "COMPOSE_BUNDLE_INVALID"),
    (False, None, False, "COMPOSE_BUNDLE_INVALID"),
    (False, "unknown", False, "COMPOSE_BUNDLE_INVALID"),
])
def test_bundle_policy_is_mandatory_evidence_not_a_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    legacy: bool, policy: str | None, remove: bool, code: str,
) -> None:
    a = make_bundle(tmp_path, "first")
    b = legacy_bundle(tmp_path, monkeypatch) if legacy else make_bundle(tmp_path, "second")
    change_label_policy(b, policy, remove=remove)
    dest = tmp_path / "blocked"
    error = invoke(capsys, a, b, "--output", dest, code=3)["diagnostics"][0]
    assert error["code"] == code and "UC input #2" in error["message"]
    assert not dest.exists()


@pytest.mark.parametrize("claim,code", [("raw", "COMPOSE_JMX_INVALID"),
                                        (None, "COMPOSE_BUNDLE_INVALID"),
                                        ("foreign", "COMPOSE_BUNDLE_INVALID")])
def test_argument_mode_must_regenerate_source_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], claim: str | None, code: str,
) -> None:
    a = make_bundle(tmp_path, "first")
    b = make_bundle(tmp_path, "rows", query="?x=one&x=two")
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    for data in (manifest, report):
        data["targets"]["jmeter"]["jmeter_argument_mode"] = claim
    repin(b, manifest, report)
    assert invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]["code"] == code


def test_pre_argument_endpoint_bundle_reads_as_raw(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = make_bundle(tmp_path, "first")
    with monkeypatch.context() as patch:
        force_policy(patch, argument_mode="raw")
        b = make_bundle(tmp_path, "old_endpoint", query="?x=one&x=two")
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    for data in (manifest, report):
        del data["targets"]["jmeter"]["jmeter_argument_mode"]
    repin(b, manifest, report)
    old_producer(b)
    invoke(capsys, a, b, "--check")


@pytest.mark.parametrize("actual,claim", [("auto", "editable"), ("editable", "auto")])
def test_noncanonical_argument_spelling_distinguishes_declared_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    actual: str, claim: str,
) -> None:
    a = make_bundle(tmp_path, "first")
    with monkeypatch.context() as patch:
        force_policy(patch, argument_mode=actual, include_query=True)
        b = make_bundle(tmp_path, "noncanonical", query="?k=%41")
    invoke(capsys, a, b, "--check")
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    for data in (report, manifest):
        data["targets"]["jmeter"]["jmeter_argument_mode"] = claim
    repin(b, manifest, report)
    error = invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_JMX_INVALID"


def test_query_policy_must_match_label_and_pinned_static_bindings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = make_bundle(tmp_path, "source", query="?key=PRIVATE_QUERY")
    b, ws, app = tmp_path / "bound", tmp_path / "source-ws", Application()
    exchange = app.summary(ws)["data"]["entries"][0]["id"]
    record = variable(name="chosen", source={"kind": "literal", "value": "PRIVATE_QUERY"})
    location = binding(exchange_id=exchange, location={"area": "request_query", "index": 0})
    operations = [{"op": "upsert_variable", "variable": record},
                  {"op": "upsert_binding", "binding": location}]
    app.changes_apply(ws, changes(tmp_path, exchange, operations))
    with monkeypatch.context() as patch:
        force_policy(patch, include_query=True)
        app.generate(ws, output=b, targets=("jmeter",), host_layout="defaults")
    invoke(capsys, a, b, "--check")
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    report["parameters"]["variables"][0]["name"] = "different"
    repin(b, manifest, report)
    error = invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("policy,mode", [("endpoint_query_v1", None), ("endpoint_v1", "raw"),
                                         ("endpoint_v1", "auto"), (None, "editable")])
def test_016_producer_cannot_claim_new_features(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], policy: str | None, mode: str | None,
) -> None:
    a, b = make_bundle(tmp_path, "first"), old_producer(make_bundle(tmp_path, "old"))
    manifest = json.loads((b / "manifest.json").read_bytes())
    report = json.loads((b / "report.json").read_bytes())
    for data in (report, manifest):
        target = data["targets"]["jmeter"]
        for key, value in (("sampler_label_policy", policy), ("jmeter_argument_mode", mode)):
            if value is None:
                del target[key]
            else:
                target[key] = value
    repin(b, manifest, report)
    error = invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_BUNDLE_INVALID"


@pytest.mark.parametrize("visible", [True, False])
def test_query_visibility_claim_does_not_fall_back_to_other_endpoint_policy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    visible: bool,
) -> None:
    a = make_bundle(tmp_path, "first")
    with monkeypatch.context() as patch:
        force_policy(patch, include_query=visible)
        b = make_bundle(tmp_path, "second", query="?k=PRIVATE_VALUE")
    invoke(capsys, a, b, "--check")
    change_label_policy(b, "endpoint_v1" if visible else "endpoint_query_v1")
    error = invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_JMX_INVALID"


def test_cli_composition_is_deterministic_private_and_manifest_last(tmp_path, capsys, monkeypatch):
    a, b = make_bundle(tmp_path, "first", "both"), make_bundle(tmp_path, "second")
    original = hashes(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("Composition must never start native processes or contact endpoints")

    monkeypatch.setattr("socket.socket", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    check = invoke(capsys, a, b, "--check")["data"]
    assert not check["write_performed"] and hashes(tmp_path) == original
    dest = tmp_path / "combined"
    result = invoke(capsys, a, b, "--output", dest)["data"]
    assert result["write_performed"] and result["files"] == check["files"]
    manifest = json.loads((dest / "manifest.json").read_bytes())
    assert manifest["kind"] == "composed_jmeter_artifacts" and manifest["status"] == "complete"
    assert manifest["execution"] == manifest["native_validation"] == "not_run"
    assert set(manifest["files"]) == {"jmeter/scenario.jmx", "composition.json"}
    for name, expected in manifest["files"].items():
        assert digest((dest / name).read_bytes()) == expected
    report = json.loads((dest / "composition.json").read_bytes())
    assert [s["label"] for s in report["sources"]] == ["TF_UC1", "TF_UC1.1"]
    for uc, bundle in zip(report["sources"], (a, b), strict=True):
        assert uc["manifest_sha256"] == digest((bundle / "manifest.json").read_bytes())
        assert uc["jmx_sha256"] == digest((bundle / "jmeter/scenario.jmx").read_bytes())
        assert uc["scenario_revision"] == 1
    saved = hashes(dest)
    error = invoke(capsys, a, b, "--output", dest, code=3)
    assert error["diagnostics"][0]["code"] == "COMPOSE_DESTINATION_EXISTS"
    assert hashes(dest) == saved
    assert all(digest((tmp_path / p).read_bytes()) == h for p, h in original.items())
    invoke(capsys, dest, a, "--check", code=3)  # Derived products have a distinct contract.


@pytest.mark.parametrize("tamper", ["jmeter/scenario.jmx", "report.json", "report.md",
                                     "loadrunner/Action.c"])
def test_checks_every_listed_source_digest_before_writing(tmp_path, capsys, tamper):
    a, b = make_bundle(tmp_path, "a", "both"), make_bundle(tmp_path, "b")
    with (a / tamper).open("ab") as stream:
        stream.write(b"\n")
    dest = tmp_path / "failed"
    result = invoke(capsys, b, a, "--output", dest, code=3)
    assert "UC input #2" in result["diagnostics"][0]["message"]
    assert not dest.exists()


@pytest.mark.parametrize("mutation", ["path", "absent", "replaced-report", "symlink-dir",
                                      "symlink-file", "raw", "wrong-kind", "blocked-target"])
def test_rejects_nonbundles_and_inconsistent_or_unsafe_inputs(tmp_path, capsys, mutation):
    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b")
    path = a / "manifest.json"
    manifest = json.loads(path.read_bytes())
    if mutation == "path":
        manifest["files"]["../foreign"] = "0" * 64
    elif mutation == "absent":
        del manifest["files"]["report.json"]
    elif mutation == "replaced-report":
        raw = (b / "report.json").read_bytes()
        (a / "report.json").write_bytes(raw)
        manifest["files"]["report.json"] = manifest["report_sha256"] = digest(raw)
    elif mutation == "symlink-dir":
        (a / "jmeter").rename(a / "moved")
        (a / "jmeter").symlink_to(a / "moved", target_is_directory=True)
    elif mutation == "symlink-file":
        (a / "report.md").rename(a / "elsewhere")
        (a / "report.md").symlink_to(a / "elsewhere")
    elif mutation == "raw":
        a = a / "jmeter/scenario.jmx"
    elif mutation == "wrong-kind":
        manifest["kind"] = "composed_jmeter_artifacts"
    else:
        manifest["targets"]["jmeter"]["status"] = "blocked"
    path.write_text(json.dumps(manifest))
    invoke(capsys, a, b, "--check", code=3)


def test_output_inside_source_refused(tmp_path, capsys):
    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b")
    invoke(capsys, a, b, "--output", a / "bad", code=3)
    assert not (a / "bad").exists()


def test_output_inside_source_via_case_alias(tmp_path, capsys):
    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b")
    alias = a.with_name(a.name.upper())
    if not alias.exists() or not a.samefile(alias):
        pytest.skip("Filesystem is case-sensitive")
    invoke(capsys, a, b, "--output", alias / "derived", code=3)
    assert not (a / "derived").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
def test_input_with_junction_refused(tmp_path, capsys):
    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b")
    external = tmp_path / "other"
    (a / "jmeter").rename(external)
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(a / "jmeter"), str(external)],
                   check=True)
    invoke(capsys, a, b, "--check", code=3)


def test_genuine_partial_accepted_but_aggregate_status_must_be_consistent(tmp_path, capsys):
    from tests.test_cookie_application import setup

    app, ws, producer, _ = setup(tmp_path, host_only=True)
    a = tmp_path / "partial"
    result = app.generate(ws, output=a, initial_cookies=(producer + ":/response/cookies/0",),
                          host_layout="defaults")
    assert result["data"]["generation_status"] == "partial"
    b = make_bundle(tmp_path, "other")
    dest = tmp_path / "composed"
    invoke(capsys, a, b, "--output", dest)
    report = json.loads((dest / "composition.json").read_bytes())
    assert report["sources"][0]["source_generation_status"] == "partial"
    path = a / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["generation_status"] = "generated"
    path.write_text(json.dumps(manifest))
    invoke(capsys, a, b, "--check", code=3)


def test_partial_write_has_no_completion_manifest_and_retry_uses_new_path(tmp_path, capsys,
                                                                         monkeypatch):
    from har2load.reporting import ReportPublisher

    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b")
    dest = tmp_path / "incomplete"
    write = ReportPublisher.write_file

    def fail_report(path, data):
        if path.name == "composition.json":
            raise OSError("injected failure")
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(ReportPublisher, "write_file", staticmethod(fail_report))
        invoke(capsys, a, b, "--output", dest, code=5)
    assert (dest / "jmeter/scenario.jmx").is_file() and not (dest / "manifest.json").exists()
    invoke(capsys, a, b, "--output", dest, code=3)
    invoke(capsys, a, b, "--output", tmp_path / "retry")


def test_aggregate_source_budget_fails_closed(tmp_path, capsys, monkeypatch):
    from har2load.composition import _Budget

    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b")
    size = sum(p.stat().st_size for p in a.rglob("*") if p.is_file())
    monkeypatch.setattr("har2load.composition._Budget", lambda: _Budget(remaining=size))
    assert invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]["code"] == "COMPOSE_LIMIT"


@pytest.mark.parametrize("label", ["TF_UC1", "tf_UC1", "TF_uc1", "TF_../a", "TF_${x}"])
def test_labels_rejected_before_reading_inputs(tmp_path, capsys, label):
    error = invoke(capsys, Path("not-read"), Path("not-read2"), "--check",
                   labels=("TF_UC1", label), code=2)
    assert error["diagnostics"][0]["code"] == "COMPOSE_LABEL_INVALID"


def test_documented_compose_recipes_work_with_generated_inputs(tmp_path, capsys, monkeypatch):
    """The README example paths are relative to the user's working directory."""
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    examples = [shlex.split(line)[1:] for line in readme.splitlines()
                if line.startswith("har2load compose jmeter ")]
    assert len(examples) == 2
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "workspaces"
    root.mkdir()
    for name in ("catalog", "search"):
        make_bundle(root, name).rename(root / name)
    for args in examples:
        assert main(args) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["data"]["uc_count"] == 2
    assert (root / "common-debug" / "manifest.json").is_file()
