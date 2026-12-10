"""Verify manifest and XML gates independently, without storing or running script bodies."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from har2load.jmeter import ARTIFACT
from tests.test_compose_application import digest, hashes, invoke, make_bundle, repin
from tests.test_parameter_application import changes, declarations, setup


def test_genuine_native_extractor_is_not_dropped_to_make_an_input_static(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    first = make_bundle(tmp_path, "static")
    app, ws, producer, consumer = setup(tmp_path)
    app.changes_apply(ws, changes(tmp_path, producer, declarations(producer, consumer)))
    other, out = tmp_path / "native", tmp_path / "combined"
    app.generate(ws, output=other, targets=("jmeter",))
    tree = ET.parse(other / ARTIFACT)
    assert tree.find(".//JSONPostProcessor") is not None
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
    err = invoke(capsys, first, other, "--output", out, code=3)["diagnostics"][0]
    assert err["code"] == "COMPOSE_PROFILE_UNSUPPORTED" and not out.exists()


@pytest.mark.parametrize("profile,version", [
    ("scalar_runtime_v1", "5"), ("authored_scalar_runtime_v1", "4"),
])
@pytest.mark.parametrize("producer", ["0.11.0a1", "0.21.0a4", "0.22.0a1"])
def test_runtime_profile_rejected_even_with_script_free_xml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], profile: str, version: str, producer: str,
) -> None:
    first, other = (make_bundle(tmp_path, name) for name in ("first", "other"))
    manifest = json.loads((other / "manifest.json").read_bytes())
    report = json.loads((other / "report.json").read_bytes())
    manifest.update(profile=profile, kind="generated_runtime_artifacts")
    report.update(producer_version=producer, report_schema_version="1.7")
    report["generation"].update(profile=profile, profile_version=version, producer_version=producer)
    for metadata in (manifest, report):
        metadata["targets"]["jmeter"].update(profile=profile, profile_version=version)
    repin(other, manifest, report)
    out = tmp_path / "combined"
    original = hashes(other)
    err = invoke(capsys, first, other, "--output", out, code=3)["diagnostics"][0]
    assert err["code"] == "COMPOSE_PROFILE_UNSUPPORTED" and "UC input #2" in err["message"]
    assert not out.exists() and hashes(other) == original


@pytest.mark.parametrize("layout", ["auto", "literal", "defaults"])
def test_rehashed_static_bundle_with_inert_script_node_is_not_composed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], layout: str,
) -> None:
    eligible, candidate = (make_bundle(tmp_path, name) for name in ("eligible", "candidate"))
    add_inert_processor(candidate)
    out = tmp_path / "combined"
    err = invoke(capsys, eligible, candidate, "--host-layout", layout, "--output", out, code=3)
    assert err["diagnostics"][0]["code"] == "COMPOSE_JMX_INVALID" and not out.exists()


def add_inert_processor(candidate: Path) -> None:
    manifest = json.loads((candidate / "manifest.json").read_bytes())
    report = json.loads((candidate / "report.json").read_bytes())
    path = candidate / ARTIFACT
    tree = ET.parse(path)
    parent = tree.find(".//HTTPSamplerProxy/../hashTree")
    assert parent is not None
    ET.SubElement(parent, "JSR223PreProcessor", enabled="false", testname="PRIVATE_component")
    ET.SubElement(parent, "hashTree")
    tree.write(path, encoding="utf-8")
    sha = manifest["files"][ARTIFACT] = digest(path.read_bytes())
    report["generation"]["native_artifact_digests"][ARTIFACT] = sha
    for row in report["source_map"]:
        if row.get("artifact") == ARTIFACT:
            row["artifact_sha256"] = sha
    repin(candidate, manifest, report)
