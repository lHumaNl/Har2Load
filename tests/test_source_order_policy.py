"""Workspace format pins grouping across reader versions and subsequent edits."""

import hashlib
import json
from pathlib import Path

import pytest

from har2load.domain import Capture, JSONValue
from har2load.grouping import StepGrouper
from har2load.importer import HarImporter
from har2load.scenario import ChangeSet, ScenarioEditor
from har2load.serialization import canonical_bytes
from har2load.workspace import PRIVACY_WARNING, WorkspaceSnapshot, WorkspaceStore


def source() -> Capture:
    entries = [
        {
            "startedDateTime": f"2026-01-01T00:00:{second:02d}Z", "time": 1000,
            "request": {"method": "GET", "url": f"https://example.invalid/{index}",
                        "queryString": [], "headers": []},
            "response": {"status": 200, "headers": [], "content": {"text": "OK"}},
        }
        for index, second in enumerate((15, 5, 5))
    ]
    return HarImporter().parse(json.dumps({"log": {"entries": entries}}).encode())


def legacy_workspace(path: Path, capture: Capture, version: str) -> dict[str, JSONValue]:
    # Construct the historical layout, independent of the current grouping implementation.
    ids = [capture.exchanges[index].id for index in (1, 2, 0)]
    model = ScenarioEditor().initial(capture, StepGrouper().group(capture),
                                     schema_version="1.0" if version == "1.0" else "1.5")
    model["ordered_exchange_ids"] = list(ids)
    model["groups"] = [
        {"id": f"grp_{members[0]}", "exchange_ids": list(members), "name": name,
         "origin": "timing_heuristic", "boundary_reason": reason}
        for members, name, reason in [(ids[:2], "Step_001", "capture_start"),
                                      (ids[2:], "Step_002", "idle_gap")]
    ]
    encoded = canonical_bytes(model)
    path.mkdir()
    (path / "capture.har").write_bytes(capture.raw_bytes)
    (path / "scenario.json").write_bytes(encoded)
    write_historical_manifest(path, version, capture.sha256, hashlib.sha256(encoded).hexdigest())
    return model


def write_historical_manifest(path: Path, version: str, digest: str, model_digest: str) -> None:
    manifest: dict[str, JSONValue] = {
        "schema_version": version, "workspace_id": f"ws_{digest}", "scenario_revision": 1,
        "capture_sha256": digest, "scenario_sha256": model_digest, "redaction": "off",
        "producer_version": "0.1.0a1" if version == "1.0" else "0.16.0a1",
        "privacy_warning": PRIVACY_WARNING, "contains_sensitive_data": True,
    }
    if version == "2.0":
        manifest.update(initial_scenario_sha256=model_digest, head_sha256=None)
    (path / "manifest.json").write_bytes(canonical_bytes(manifest))


def test_new_workspace_records_source_order_format(tmp_path: Path) -> None:
    capture = source()
    grouping = StepGrouper().group(capture)
    path = tmp_path / "new"
    snapshot = WorkspaceStore().create(
        path, capture.raw_bytes, ScenarioEditor().initial(capture, grouping),
    )
    assert snapshot.workspace_schema_version == "2.1"
    loaded = WorkspaceStore().load(path)
    assert loaded.grouping_policy == snapshot.grouping_policy
    reconstructed = StepGrouper().group(capture, policy=loaded.grouping_policy)
    assert reconstructed == grouping
    assert reconstructed.ordered_exchange_ids == tuple(item.id for item in capture.exchanges)


@pytest.mark.parametrize("version", ["1.0", "2.0"])
def test_historical_formats_reconstruct_legacy_order_without_writes(
    tmp_path: Path, version: str,
) -> None:
    path, capture = tmp_path / "old", source()
    original = legacy_workspace(path, capture, version)
    before = {item.name: item.read_bytes() for item in path.iterdir()}
    snapshot = WorkspaceStore().load(path)
    grouping = StepGrouper().group(capture, policy=snapshot.grouping_policy)
    assert list(grouping.ordered_exchange_ids) == original["ordered_exchange_ids"]
    ScenarioEditor().validate(original, capture, grouping)
    assert {item.name: item.read_bytes() for item in path.iterdir()} == before


def test_legacy_edit_preserves_import_format_and_pinned_baseline(tmp_path: Path) -> None:
    path, capture = tmp_path / "legacy", source()
    original = legacy_workspace(path, capture, "2.0")
    first = capture.exchanges[1].id
    change = ChangeSet.parse({
        "schema_version": "1.0", "change_id": "rename", "base_revision": 1,
        "author": "author", "rationale": "Rename original group",
        "evidence": [{"exchange_id": first, "location": ""}],
        "operations": [{"op": "rename_group", "name": "First", "group_id": f"grp_{first}"}],
    })

    def apply(snapshot: WorkspaceSnapshot) -> dict[str, JSONValue]:
        grouping = StepGrouper().group(capture, policy=snapshot.grouping_policy)
        return ScenarioEditor().apply(snapshot.scenario, capture, grouping, change)

    edited = WorkspaceStore().transact(path, change.document, apply).snapshot
    pinned = WorkspaceStore().load(path, revision=1)
    assert edited.workspace_schema_version == pinned.workspace_schema_version == "2.0"
    assert edited.grouping_policy == pinned.grouping_policy
    assert pinned.scenario == original
    assert edited.scenario["ordered_exchange_ids"] == original["ordered_exchange_ids"]
