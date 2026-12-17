"""Verify an existing local bundle, optionally publishing a full private exchange review."""

import hashlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from har2load import composition, extractor_chain, jmeter_composition
from har2load.application import Application
from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.exchange_review_native import CHAIN_PRODUCERS, NATIVE_PRODUCERS, verify_native
from har2load.exchange_review_rows import rows
from har2load.exchange_review_xml import _objects
from har2load.full_view import publish_view
from har2load.generation_types import MAX_GENERATED_BYTES
from har2load.har_selection import verified_indices
from har2load.http1_convert import verify_http1_derivation
from har2load.jmeter import ARTIFACT
from har2load.presentation import envelope, validate_range
from har2load.private_output import inside_input
from har2load.serialization import canonical_bytes, metadata_object
from har2load.workspace import MAX_CAPTURE_BYTES, WorkspaceSnapshot, read_limited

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


def _check_features(report: _Row, scenario: _Row) -> None:
    version = report["producer_version"]
    if version in ("0.30.0a3", "0.30.0a4"):
        return
    layout = scenario.get("jmeter_layout")
    if version in ("0.30.0a1", "0.30.0a2"):
        for poll in _objects(layout.get("polling_loops", []) if isinstance(layout, dict) else []):
            codes = poll.get("allowed_http_codes", [])
            if "counter" not in poll or (isinstance(codes, list) and codes and codes[0] != "2xx"):
                raise _bad()
            if version == "0.30.0a1" and ("assert_outcome" in poll or "allowed_http_codes" in poll):
                raise _bad()
        return
    if isinstance(layout, dict) and "polling_loops" in layout:
        raise _bad()
    if version == "0.29.0a1":
        return
    if version == "0.28.0a1":
        if isinstance(layout, dict) and any(
            "requests" in loop or "counter" in loop
            for loop in _objects(layout.get("row_loops", []))
        ):
            raise _bad()
        return
    if isinstance(layout, dict) and "row_loops" in layout:
        raise _bad()
    if version in ("0.26.0a1", "0.26.0a2", "0.27.0a1"):
        return
    target = _obj(_obj(report["targets"])["jmeter"])
    model = _obj(scenario.get("parameters", {}))
    bindings = model.get("bindings", [])
    extractors = model.get("extractors", [])
    variables = model.get("variables", [])
    if not (isinstance(bindings, list) and isinstance(extractors, list)
            and isinstance(variables, list)):
        raise _bad()
    if ("inner_json_policy" in target or "native_jmespath_extractor_count" in target
            or any("inner_pointer" in _obj(_obj(b)["location"]) for b in bindings)):
        raise _bad()
    if version not in CHAIN_PRODUCERS and (
            target.get("url_binding_policy") == "explicit_unreserved_v1"
            or "embedded_origin_references" in target or "extractor_chain_policy" in target
            or any("url_encoding" in _obj(b) for b in bindings)):
        raise _bad()
    nonstrings = {_obj(_obj(v)["source"]).get("extractor_id") for v in variables
                  if _obj(v)["value_type"] != "string"}
    for item in extractors:
        selector = _obj(_obj(item)["selector"])
        where = selector.get("where", [])
        if (selector["dialect"] == extractor_chain.JMES
                or selector["dialect"] == extractor_chain.JSON and (
                    _obj(item)["id"] in nonstrings
                    or len(extractor_chain.dependencies(selector)) > 1
                    or isinstance(where, list) and any("operand" in _obj(c) for c in where))):
            raise _bad()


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


@dataclass(frozen=True)
class VerifiedReview:
    bundle: _Bundle
    snapshot: WorkspaceSnapshot
    capture: Capture
    pins: _Row
    page: list[JSONValue]


def _read_bundle(directory: Path) -> _Bundle:
    try:
        return _load(directory)
    except Har2LoadError as exc:
        if exc.code.startswith("REVIEW_"):
            raise
        raise _bad() from None
    except (KeyError, TypeError, ValueError, RecursionError, ExpatError, OSError):
        raise _bad() from None


def _provenance(capture: Capture, source: Path | None, selection: Path | None,
                before_http1: Path | None) -> tuple[list[int] | None, _Row]:
    derived = capture.raw_bytes
    before_sha = source_sha = map_sha = None
    indices = None
    if before_http1 is not None:
        derived = read_limited(before_http1, MAX_CAPTURE_BYTES, private=True)
        verify_http1_derivation(derived, capture.raw_bytes)
        before_sha = _sha(derived)
        indices = list(range(len(capture.exchanges)))
    if selection is not None:
        if source is None:
            raise Har2LoadError("REVIEW_ARGUMENT_INVALID", "Selection requires the source HAR.")
        indices, source_sha, map_sha = verified_indices(source, selection, derived)
    elif source is not None:
        if read_limited(source, MAX_CAPTURE_BYTES, private=True) != derived:
            raise Har2LoadError("REVIEW_SOURCE_MISMATCH", "Source HAR bytes differ.", 3)
        source_sha, indices = _sha(derived), list(range(len(capture.exchanges)))
    return indices, {"source_sha256": source_sha, "map_sha256": map_sha,
                     "before_http1_sha256": before_sha}


def _pins(bundle: _Bundle, snapshot: WorkspaceSnapshot, provenance: _Row,
          review_pin: str | None) -> _Row:
    manifest = bundle.manifest
    if (manifest["workspace_id"] != snapshot.workspace_id
            or manifest["capture_sha256"] != snapshot.capture_sha256
            or manifest["model_sha256"] != _sha(canonical_bytes(snapshot.scenario))):
        raise Har2LoadError("REVIEW_WORKSPACE_MISMATCH", "Workspace and generation differ.", 3)
    # Preserve the pin for the original paged review without an HTTP/1 conversion.
    parts: list[JSONValue] = [bundle.digest, provenance["map_sha256"]]
    if provenance["before_http1_sha256"] or (provenance["source_sha256"] and not parts[1]):
        parts.append(provenance)
    pin = _sha(canonical_bytes(parts))
    if review_pin is not None and review_pin != pin:
        raise Har2LoadError("REVIEW_PIN_MISMATCH", "Review inputs changed.", 3)
    return {**provenance, "capture_sha256": snapshot.capture_sha256, "review_pin": pin,
            "manifest_sha256": bundle.digest, "model_sha256": manifest["model_sha256"],
            "report_sha256": manifest["report_sha256"],
            "jmx_sha256": _obj(manifest["files"])[ARTIFACT]}


def _check_layout(bundle: _Bundle, snapshot: WorkspaceSnapshot) -> None:
    geometry = snapshot.scenario.get("jmeter_layout")
    _check_features(bundle.report, snapshot.scenario)
    if canonical_bytes(bundle.report.get("jmeter_layout")) != canonical_bytes(geometry):
        raise _bad()
    if (isinstance(geometry, dict) and "fragments" in geometry
            and bundle.report.get("producer_version") not in ("0.22.0a2", "0.23.0a1",
                                                              "0.23.0a2", "0.24.0a1",
                                                              "0.24.0a2", *CHAIN_PRODUCERS)):
        raise _bad()


def _verify_model(app: Application, workspace: Path, bundle: _Bundle, snapshot: WorkspaceSnapshot,
                  capture: Capture, grouping: Grouping) -> bool:
    _check_layout(bundle, snapshot)
    if bundle.report.get("producer_version") not in NATIVE_PRODUCERS:
        checks = app._extraction_checks(snapshot.scenario, capture)
        if canonical_bytes(bundle.report.get("extraction_checks")) != canonical_bytes(checks):
            raise _bad()
        return False
    baseline = app._load(workspace, bundle.revision - 1)[0] if bundle.revision > 1 else None
    base = app._report_artifact(snapshot, capture, grouping, baseline)
    if canonical_bytes(bundle.report.get("extraction_checks")) != canonical_bytes(
            base.document["extraction_checks"]):
        raise _bad()
    verify_native(snapshot, capture, grouping, base.document, bundle.report, bundle.root)
    return True


def verified_review(app: Application, workspace: Path, directory: Path, *, source: Path | None,
                    selection: Path | None, before_http1: Path | None, full: bool,
                    revision: int | None = None, offset: int = 0, limit: int = 1,
                    review_pin: str | None = None) -> VerifiedReview:
    """Verify every exchange once, retaining either one interactive page or the full export."""
    bundle = _read_bundle(directory)
    if revision is not None and revision != bundle.revision:
        raise Har2LoadError("REVIEW_REVISION_MISMATCH", "Bundle revision differs from pin.", 3)
    snapshot, capture, grouping = app._load(workspace, bundle.revision)
    indices, provenance = _provenance(capture, source, selection, before_http1)
    pins = _pins(bundle, snapshot, provenance, review_pin)
    try:
        native = _verify_model(app, workspace, bundle, snapshot, capture, grouping)
        page = rows(capture, snapshot.scenario, bundle.report, bundle.root, indices, offset, limit,
                    native_maps_verified=native, full=full)
        if not native:
            from har2load.exchange_review_fields import verify_fields

            verify_fields(capture, grouping, snapshot.scenario, bundle.report, bundle.root)
    except (KeyError, TypeError, IndexError, ValueError, AttributeError, RecursionError):
        raise _bad() from None
    return VerifiedReview(bundle, snapshot, capture, pins, page)


def publish_review(operation: str, review: VerifiedReview, workspace: Path, output: Path,
                   inputs: tuple[Path | None, ...], summary: _Row, details: _Row) -> _Row:
    paths = [path for path in inputs if path is not None]
    try:
        if not inside_input(output.parent, (workspace, *paths)):
            data: _Row = {**summary, **details, "redaction": "off", "rows": review.page}
            return publish_view(operation, workspace, review.snapshot, output, data, summary,
                                other_inputs=tuple(paths))
    except (RuntimeError, ValueError, OSError):
        raise Har2LoadError("VIEW_OUTPUT_UNSAFE", "Cannot verify output destination.", 3) from None
    raise Har2LoadError("VIEW_OUTPUT_UNSAFE", "Choose a new file outside inputs.", 3)


def review_exchanges(app: Application, workspace: Path, directory: Path, *,
                     source: Path | None, selection: Path | None, offset: int, limit: int,
                     review_pin: str | None, before_http1: Path | None = None,
                     output: Path | None = None) -> _Row:
    validate_range(offset, limit, 20)
    if (source is None) != (selection is None) or (offset and not review_pin):
        raise Har2LoadError("REVIEW_ARGUMENT_INVALID",
                            "Pair source and selection; continuations require --review-pin.")
    if output is not None and (offset or review_pin is not None):
        raise Har2LoadError("REVIEW_ARGUMENT_INVALID", "Full output does not take a continuation.")
    review = verified_review(app, workspace, directory, source=source, selection=selection,
                             before_http1=before_http1, full=output is not None,
                             offset=offset, limit=limit, review_pin=review_pin)
    inputs = (directory, source, selection, before_http1)
    return _result(review, workspace, output, inputs, offset, limit)


def _result(review: VerifiedReview, workspace: Path, output: Path | None,
            inputs: tuple[Path | None, ...], offset: int, limit: int) -> _Row:
    total = len(review.capture.exchanges)
    data: _Row = {**review.pins, "index_base": 0, "total": total, "contains_sensitive_data": True,
                  "scope": "generated_structure_not_wire"}
    continuation: JSONValue = None
    if output is not None:
        return publish_review("review.exchanges", review, workspace, output, inputs, data, {})
    if not review.page and offset < total:
        raise Har2LoadError("REVIEW_ROW_LIMIT", "One review row exceeds output budget.", 3)
    data.update(rows=review.page, write_performed=False)
    end = offset + len(review.page)
    if end < total:
        continuation = {"offset": end, "limit": limit, "review_pin": data["review_pin"]}
    return envelope("review.exchanges", data, workspace_id=review.snapshot.workspace_id,
                    scenario_revision=review.bundle.revision, continuation=continuation)
