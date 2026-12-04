"""Composition requires verified historical host layouts, regardless of output layout."""

import json
from pathlib import Path

import pytest

from har2load.application import Application
from tests.test_compose_application import hashes, invoke, make_bundle, repin


@pytest.mark.parametrize("layout", ["defaults", "literal"])
def test_grouped_default_requires_regeneration_of_the_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], layout: str,
) -> None:
    app = Application()
    eligible = make_bundle(tmp_path, "first")
    ws, grouped, out = tmp_path / "first-ws", tmp_path / "grouped", tmp_path / "composed"
    data = app.generate(ws, revision=1, output=grouped, targets=("jmeter",))["data"]
    assert data["targets"]["jmeter"]["host_layout"] == "grouped_udv"
    original = hashes(grouped)
    error = invoke(capsys, eligible, grouped, "--host-layout", layout,
                   "--output", out, code=3)["diagnostics"][0]
    assert error["code"] == "COMPOSE_ENVIRONMENT_UNSUPPORTED"
    assert all(term in error["message"] for term in (
        "UC input #2", "source UC", "--host-layout defaults", "--host-layout literal"))
    assert not out.exists() and hashes(grouped) == original
    fresh = tmp_path / "regenerated"
    app.generate(ws, revision=1, output=fresh, targets=("jmeter",), host_layout=layout)
    invoke(capsys, eligible, fresh, "--output", out)
    sources = json.loads((out / "composition.json").read_bytes())["sources"]
    assert sources[1]["source_host_layout"] == layout and hashes(grouped) == original


@pytest.mark.parametrize("claim,code", [
    ("environment", "COMPOSE_ENVIRONMENT_UNSUPPORTED"),
    ("literal", "COMPOSE_JMX_INVALID"), ("defaults", "COMPOSE_JMX_INVALID"),
])
def test_relabeling_grouped_source_never_admits_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], claim: str, code: str,
) -> None:
    eligible = make_bundle(tmp_path, "first")
    candidate = tmp_path / "grouped"
    Application().generate(tmp_path / "first-ws", output=candidate, targets=("jmeter",))
    manifest = json.loads((candidate / "manifest.json").read_bytes())
    report = json.loads((candidate / "report.json").read_bytes())
    for metadata in (manifest, report):
        metadata["targets"]["jmeter"]["host_layout"] = claim
    repin(candidate, manifest, report)
    error = invoke(capsys, eligible, candidate, "--check", code=3)["diagnostics"][0]
    assert error["code"] == code and "UC input #2" in error["message"]
