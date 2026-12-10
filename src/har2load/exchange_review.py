"""Verify an existing local generation bundle without publishing or executing artifacts."""

import hashlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from har2load import composition, jmeter_composition
from har2load.application import Application
from har2load.domain import Har2LoadError, JSONValue
from har2load.exchange_review_native import NATIVE_PRODUCERS, verify_native
from har2load.generation_types import MAX_GENERATED_BYTES
from har2load.jmeter import ARTIFACT
from har2load.presentation import envelope, validate_range
from har2load.serialization import canonical_bytes, metadata_object

type _Row = dict[str, JSONValue]
_REQUIRED = {"report.json", "report.md", ARTIFACT}
_PROFILES = {
    "static_literals_v1": ("generated_static_artifacts", "1", "1.3"),
    "scalar_runtime_v1": ("generated_runtime_artifacts", "5", "1.7"),
    "authored_scalar_runtime_v1": ("generated_runtime_artifacts", "4", "1.7"),
}


def _bad() -> Har2LoadError:
    return Har2LoadError("REVIEW_BUNDLE_INVALID", "Expected a consistent generated bundle.", 3)


def _obj(value: JSONValue) -> _Row:
    if not isinstance(value, dict):
        raise _bad()
    return value


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class _Bundle:
    manifest: _Row
    digest: str
    report: _Row
    root: ET.Element
    revision: int


def _load(directory: Path) -> _Bundle:
    if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        raise _bad()
    budget = composition._Budget()
    raw = budget.read(directory, "manifest.json", 1024 * 1024)
    m = metadata_object(raw)
    revision = m.get("scenario_revision")
    files = _obj(m.get("files"))
    if (m.get("status") != "complete" or m.get("schema_version") != "1.0"
            or m.get("kind") not in {"generated_static_artifacts", "generated_runtime_artifacts"}
            or m.get("generation_status") not in ("partial", "generated")
            or type(revision) is not int or revision < 1
            or not {"model_sha256", "workspace_id", "capture_sha256"} <= m.keys()
            or not _REQUIRED <= files.keys() or len(files) > 265):
        raise _bad()
    retained = {}
    for name, digest in files.items():
        if name not in composition._KNOWN and not composition._INPUT_TABLE.fullmatch(name):
            raise _bad()
        data = budget.read(directory, name, MAX_GENERATED_BYTES)
        if _sha(data) != digest:
            raise Har2LoadError("REVIEW_DIGEST_MISMATCH", "Bundle file digest mismatch.", 3)
        if name in {"report.json", ARTIFACT}:
            retained[name] = data
    report = metadata_object(retained["report.json"])
    gen = _obj(report.get("generation"))
    profile = gen.get("profile")
    if (not isinstance(profile, str)
            or _PROFILES.get(profile) != (
                m.get("kind"), gen.get("profile_version"), report.get("report_schema_version"))
            or gen.get("execution") != "not_run" or m.get("execution") != "not_run"):
        raise _bad()
    native = {k: v for k, v in files.items() if k not in ("report.json", "report.md")}
    composition._verify_targets(m, report, gen.get("requested_targets"), native)
    target = _obj(_obj(m.get("targets")).get("jmeter"))
    for name, metadata in _obj(m.get("targets")).items():
        if canonical_bytes(metadata) != canonical_bytes(_obj(report.get("targets")).get(name)):
            raise _bad()
    if (target.get("host_layout") != "grouped_udv"
            or target.get("sampler_field_policy") != "native_editable_v1"):
        raise Har2LoadError("REVIEW_LAYOUT_UNSUPPORTED",
                            "Review requires an ordinary native-editable JMeter bundle.", 3)
    if (report.get("producer_version") not in (
            "0.20.0a4", "0.20.0a5", "0.20.0a6", "0.21.0a1", "0.21.0a2", "0.21.0a3",
            "0.21.0a4", *NATIVE_PRODUCERS)
            or (profile != "static_literals_v1"
                and report["producer_version"] not in NATIVE_PRODUCERS)
            or report["producer_version"] != gen.get("producer_version")):
        raise _bad()
    if (target.get("status") != "generated" or target.get("files") != [ARTIFACT]
            or m.get("report_sha256") != files["report.json"]
            or gen.get("native_artifact_digests") != native
            or gen.get("profile") != m.get("profile")
            or type(report.get("scenario_revision")) is not int
            or any(report.get(k) != m.get(k) for k in (
                "workspace_id", "scenario_revision", "capture_sha256", "model_sha256"))):
        raise _bad()
    maps = report.get("source_map")
    if not isinstance(maps, list):
        raise _bad()
    for record in maps:
        row = _obj(record)
        if row.get("target") == "jmeter" and row.get("status") == "generated":
            if row.get("artifact") != ARTIFACT or row.get("artifact_sha256") != files[ARTIFACT]:
                raise _bad()
    return _Bundle(m, _sha(raw), report, jmeter_composition._parse(retained[ARTIFACT]), revision)


def review_exchanges(app: Application, workspace: Path, directory: Path, *,
                     source: Path | None, selection: Path | None, offset: int, limit: int,
                     review_pin: str | None) -> _Row:
    from har2load.exchange_review_rows import rows

    validate_range(offset, limit, 20)
    if (source is None) != (selection is None) or (offset and not review_pin):
        raise Har2LoadError("REVIEW_ARGUMENT_INVALID",
                            "Pair source and selection; continuations require --review-pin.")
    try:
        bundle = _load(directory)
    except Har2LoadError as exc:
        if exc.code.startswith("REVIEW_"):
            raise
        raise _bad() from None
    except (KeyError, TypeError, ValueError, RecursionError, ExpatError):
        raise _bad() from None
    snapshot, capture, grouping = app._load(workspace, bundle.revision)
    manifest = bundle.manifest
    if (manifest["workspace_id"] != snapshot.workspace_id
            or manifest["capture_sha256"] != capture.sha256
            or manifest["model_sha256"] != _sha(canonical_bytes(snapshot.scenario))):
        raise Har2LoadError("REVIEW_WORKSPACE_MISMATCH", "Workspace and generation differ.", 3)
    indices = source_sha = map_sha = None
    if source is not None and selection is not None:
        from har2load.har_selection import verified_indices

        indices, source_sha, map_sha = verified_indices(source, selection, snapshot.raw_bytes)
    pin = _sha(canonical_bytes([bundle.digest, map_sha]))
    if review_pin is not None and review_pin != pin:
        raise Har2LoadError("REVIEW_PIN_MISMATCH", "Review inputs changed.", 3)
    checks = app._extraction_checks(snapshot.scenario, capture)
    if canonical_bytes(bundle.report.get("extraction_checks")) != canonical_bytes(checks):
        raise _bad()
    try:
        native = bundle.report.get("producer_version") in NATIVE_PRODUCERS
        geometry = snapshot.scenario.get("jmeter_layout")
        if bundle.report.get("jmeter_layout") != geometry:
            raise _bad()
        if (isinstance(geometry, dict) and "fragments" in geometry
                and bundle.report.get("producer_version") not in ("0.22.0a2", "0.23.0a1",
                                                                  "0.23.0a2")):
            raise _bad()
        if native:
            baseline = app._load(workspace, bundle.revision - 1)[0] if bundle.revision > 1 else None
            base = app._report_artifact(snapshot, capture, grouping, baseline)
            verify_native(snapshot, capture, grouping, base.document, bundle.report, bundle.root)
        page = rows(capture, snapshot.scenario, bundle.report, bundle.root, indices, offset, limit,
                    native_maps_verified=native)
        if not native:
            from har2load.exchange_review_fields import verify_fields

            verify_fields(capture, grouping, snapshot.scenario, bundle.report, bundle.root)
    except (KeyError, TypeError, IndexError, ValueError, AttributeError):
        raise _bad() from None
    # rows() reserves 4 KiB for the response envelope, including its continuation.
    if not page and offset < len(capture.exchanges):
        raise Har2LoadError("REVIEW_ROW_LIMIT", "One review row exceeds output budget.", 3)
    next_offset = offset + len(page)
    more = next_offset < len(capture.exchanges)
    return envelope("review.exchanges", {
        "index_base": 0, "total": len(capture.exchanges), "rows": page,
        "capture_sha256": capture.sha256, "source_sha256": source_sha, "map_sha256": map_sha,
        "manifest_sha256": bundle.digest, "review_pin": pin, "contains_sensitive_data": True,
        "scope": "generated_structure_not_wire", "write_performed": False,
    }, workspace_id=snapshot.workspace_id, scenario_revision=bundle.revision,
        continuation={"offset": next_offset, "limit": limit, "review_pin": pin} if more else None)
