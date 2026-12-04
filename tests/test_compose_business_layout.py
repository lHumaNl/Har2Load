"""Verify ordinary bundles as before; never reinterpret an explicit business layout."""

import json
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest

from har2load.application import Application
from har2load.jmeter import ARTIFACT
from tests.test_compose_application import hashes, invoke, make_bundle, repin
from tests.test_parameter_application import changes, declarations, setup
from tests.test_wrapper_application import setup as authored_setup

POLICY = "business_layout_policy"
DECLARED = "declared_uc_v1"
UNSUPPORTED = "COMPOSE_BUSINESS_LAYOUT_UNSUPPORTED"
OLD, NEW = "0.17.0a1", "0.18.0a1"


def metadata(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    return (json.loads((root / "manifest.json").read_bytes()),
            json.loads((root / "report.json").read_bytes()))


def mark_producer(report: dict[str, Any], version: str) -> None:
    report["producer_version"] = report["generation"]["producer_version"] = version


def layout(ids: list[str]) -> dict[str, Any]:
    return {"uc_id": "UC1.1", "name": "PrivateLayout", "prerequisites": ids[:-1],
            "steps": [{"id": "submit", "name": "Submit", "controller": "TC",
                       "exchange_ids": ids[-1:], "substeps": []}]}


def declare(manifest: dict[str, Any], report: dict[str, Any]) -> None:
    mark_producer(report, NEW)
    report["scenario_schema_version"] = "1.6"
    report["jmeter_layout"] = layout(report["scenario"]["ordered_exchange_ids"])
    report["diff"]["jmeter_layout"] = {"before": None, "after": report["jmeter_layout"],
                                       "changed": True}
    for data in (manifest, report):
        data["targets"]["jmeter"][POLICY] = DECLARED


def test_017_and_018_ordinary_bundles_preserve_verified_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    make_bundle(tmp_path, "static", query="?key=%41&key=two")
    static, scalar = tmp_path / "editable", tmp_path / "scalar"
    Application().generate(tmp_path / "static-ws", output=static, targets=("jmeter",),
                           include_query=True, argument_mode="editable", host_layout="defaults")
    app, ws, first, last = setup(tmp_path)
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    app.generate(ws, output=scalar, targets=("jmeter",), host_layout="defaults")
    expected = invoke(capsys, static, scalar, "--check")["data"]["files"][ARTIFACT]
    for bundle, version in ((static, OLD), (scalar, NEW)):
        manifest, report = metadata(bundle)
        mark_producer(report, version)
        repin(bundle, manifest, report)
    output = tmp_path / "composed"
    assert invoke(capsys, static, scalar, "--output", output)["data"]["files"][ARTIFACT] == expected
    sources = json.loads((output / "composition.json").read_bytes())["sources"]
    assert [s["producer_version"] for s in sources] == [OLD, NEW]


@pytest.mark.parametrize("authored", [False, True])
def test_explicit_declaration_is_never_an_ordinary_tree_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], authored: bool,
) -> None:
    first = make_bundle(tmp_path, "ordinary")
    if authored:
        app, ws = authored_setup(tmp_path)
        candidate = tmp_path / "authored"
        app.generate(ws, output=candidate, targets=("jmeter",), host_layout="literal")
        code = invoke(capsys, first, candidate, "--check", code=3)["diagnostics"][0]["code"]
        assert code == "COMPOSE_PROFILE_UNSUPPORTED"
    else:
        candidate = make_bundle(tmp_path, "second")
    manifest, report = metadata(candidate)
    declare(manifest, report)
    repin(candidate, manifest, report)
    original, out = hashes(candidate), tmp_path / "refused"
    error = invoke(capsys, first, candidate, "--output", out, code=3)["diagnostics"][0]
    assert error["code"] == UNSUPPORTED and "UC input #2" in error["message"]
    assert "PrivateLayout" not in error["message"] and hashes(candidate) == original
    assert not out.exists()


@pytest.mark.parametrize("mutation", [
    "old", "unknown", "null-policy", "manifest-only", "report-target-only", "without-policy",
    "without-layout", "null-layout", "invalid-order", "other-target", "wrong-schema", "diff",
])
def test_conflicting_or_unexpected_layout_claims_fail_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mutation: str,
) -> None:
    a, b = make_bundle(tmp_path, "a"), make_bundle(tmp_path, "b", "both")
    manifest, report = metadata(b)
    declare(manifest, report)
    mutate_targets(manifest, report, mutation)
    mutate_report(report, mutation)
    repin(b, manifest, report)
    out = tmp_path / "refused"
    error = invoke(capsys, a, b, "--output", out, code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_BUNDLE_INVALID" and "UC input #2" in error["message"]
    assert not out.exists()


def mutate_targets(manifest: dict[str, Any], report: dict[str, Any], mutation: str) -> None:
    for data in (report, manifest):
        if mutation == "without-policy" or (
            mutation == "manifest-only" and data is report
        ) or (mutation == "report-target-only" and data is manifest):
            del data["targets"]["jmeter"][POLICY]
        if mutation in ("null-policy", "unknown"):
            data["targets"]["jmeter"][POLICY] = None if mutation == "null-policy" else "unexpected"
        if mutation == "other-target":
            data["targets"]["loadrunner"][POLICY] = data["targets"]["jmeter"].pop(POLICY)


def mutate_report(report: dict[str, Any], mutation: str) -> None:
    if mutation == "old":
        mark_producer(report, OLD)
    elif mutation == "wrong-schema":
        report["scenario_schema_version"] = "1.5"
    elif mutation == "without-layout":
        del report["jmeter_layout"]
    elif mutation == "null-layout":
        report["jmeter_layout"] = None
    elif mutation == "invalid-order":
        report["jmeter_layout"]["prerequisites"] = ["not-an-exchange"]
    elif mutation == "diff":
        report["diff"]["jmeter_layout"]["after"] = None


@pytest.mark.parametrize("section", ["manifest", "report", "generation", "scenario", "target"])
def test_layout_metadata_in_wrong_envelope_is_not_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], section: str,
) -> None:
    first, candidate = make_bundle(tmp_path, "one"), make_bundle(tmp_path, "two")
    manifest, report = metadata(candidate)
    if section == "target":
        for data in (report, manifest):
            data["targets"]["jmeter"]["jmeter_layout"] = {}
    else:
        sections = {"manifest": manifest, "report": report, "generation": report["generation"],
                    "scenario": report["scenario"]}
        sections[section][POLICY] = DECLARED
    repin(candidate, manifest, report)
    error = invoke(capsys, first, candidate, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_BUNDLE_INVALID"


def declared_bundle(root: Path, scalar: bool, *, pin_initial: bool = False) -> Path:
    app, ws, first, last = setup(root)
    if pin_initial:
        app.generate(ws, output=root / "initial", targets=("jmeter",), host_layout="defaults")
    version = app.store.load(ws).scenario["schema_version"]
    operations: list[dict[str, Any]] = [{"op": "upgrade_jmeter_layout"}] if version == "1.5" else []
    operations.append({"op": "set_jmeter_layout", "layout": layout([first, last])})
    if scalar:
        operations.extend(declarations(first, last))
    app.changes_apply(ws, changes(root, first, operations))
    out = root / "declared"
    app.generate(ws, output=out, targets=("jmeter",), host_layout="defaults")
    return out


@pytest.mark.parametrize("scalar", [False, True])
def test_genuine_declared_bundle_and_stripped_claims_cannot_compose(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], scalar: bool,
) -> None:
    a, b = make_bundle(tmp_path, "ordinary"), declared_bundle(tmp_path, scalar)
    manifest, report = metadata(b)
    assert manifest["targets"]["jmeter"][POLICY] == DECLARED
    assert len(ET.parse(b / ARTIFACT).findall(".//TestFragmentController")) == 1
    assert invoke(capsys, a, b, "--check", code=3)["diagnostics"][0]["code"] == UNSUPPORTED
    for data in (manifest, report):
        del data["targets"]["jmeter"][POLICY]
    del report["jmeter_layout"]
    report["diff"]["jmeter_layout"] = {"before": None, "after": None, "changed": False}
    repin(b, manifest, report)
    out = tmp_path / "blocked"
    error = invoke(capsys, a, b, "--output", out, code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_JMX_INVALID" and not out.exists()


def revised_bundle(root: Path, *, clear: bool, pin_initial: bool = False) -> Path:
    _, previous = metadata(declared_bundle(root, False, pin_initial=pin_initial))
    app, ws, output = Application(), root / "w", root / "revised"
    first = previous["scenario"]["ordered_exchange_ids"][0]
    revised = None if clear else {**previous["jmeter_layout"], "name": "Amended"}
    operations = [{"op": "set_jmeter_layout", "layout": revised}]
    edit = changes(root, first, operations, "revise", previous["scenario_revision"])
    app.changes_apply(ws, edit)
    app.generate(ws, output=output, targets=("jmeter",), host_layout="defaults")
    return output


def test_cleared_layout_is_history_not_current_geometry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    cleared = revised_bundle(tmp_path, clear=True, pin_initial=True)
    _, previous = metadata(tmp_path / "declared")
    manifest, report = metadata(cleared)
    assert POLICY not in manifest["targets"]["jmeter"] and report.get("jmeter_layout") is None
    assert report["diff"]["jmeter_layout"]["before"] == previous["jmeter_layout"]
    pinned = tmp_path / "before-upgrade"
    Application().generate(tmp_path / "w", revision=1, output=pinned, targets=("jmeter",),
                           host_layout="defaults")
    _, historic = metadata(pinned)
    assert historic["scenario_schema_version"] == "1.5" and "jmeter_layout" not in historic["diff"]
    original = hashes(tmp_path / "initial")
    assert hashes(pinned) == original
    invoke(capsys, cleared, pinned, "--check")
    assert hashes(pinned) == original


@pytest.mark.parametrize("mutation", [
    "old", "old-stripped", "old-schema", "changed-false", "changed-int", "no-before", "no-after",
    "no-changed", "extra-key", "bad-before", "wrong-before-order", "no-history", "current-null",
])
def test_rehashed_cleared_layout_must_reconcile_version_and_history(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mutation: str,
) -> None:
    ordinary, cleared = make_bundle(tmp_path, "ordinary"), revised_bundle(tmp_path, clear=True)
    manifest, report = metadata(cleared)
    change_history(report, mutation)
    repin(cleared, manifest, report)
    out = tmp_path / "refused"
    error = invoke(capsys, ordinary, cleared, "--output", out, code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_BUNDLE_INVALID" and "UC input #2" in error["message"]
    assert not out.exists()


def change_history(report: dict[str, Any], mutation: str) -> None:
    history = report["diff"]["jmeter_layout"]
    if mutation.startswith("old"):
        if mutation == "old-schema":
            report["scenario_schema_version"] = "1.5"
        else:
            mark_producer(report, OLD)
    if mutation in ("no-history", "old-stripped"):
        del report["diff"]["jmeter_layout"]
    elif mutation.startswith("no-"):
        del history[mutation.removeprefix("no-")]
    elif mutation == "current-null":
        report["jmeter_layout"] = None
    elif mutation == "wrong-before-order":
        history["before"]["prerequisites"] = ["not-in-this-capture"]
    else:
        history.update({"changed-false": {"changed": False}, "changed-int": {"changed": 1},
                        "extra-key": {"unknown": None}, "bad-before": {"before": []}}
                       .get(mutation, {}))


@pytest.mark.parametrize("mutation", ["changed", "after", "malformed"])
def test_amended_declaration_compares_full_before_after_and_current(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mutation: str,
) -> None:
    ordinary, amended = make_bundle(tmp_path, "ordinary"), revised_bundle(tmp_path, clear=False)
    assert invoke(capsys, ordinary, amended, "--check", code=3)["diagnostics"][0]["code"] == (
        UNSUPPORTED)
    manifest, report = metadata(amended)
    history = report["diff"]["jmeter_layout"]
    if mutation == "changed":
        history["changed"] = False
    elif mutation == "after":
        history["after"]["name"] = "Different"
    else:
        history["after"]["prerequisites"] = report["jmeter_layout"]["prerequisites"] = []
    repin(amended, manifest, report)
    error = invoke(capsys, ordinary, amended, "--check", code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_BUNDLE_INVALID"
