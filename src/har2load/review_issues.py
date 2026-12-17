"""Compact recorded evidence, not a validation verdict or a replay."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import cast

from har2load import binding_audit, polling
from har2load.application import Application
from har2load.binding_locations import SourceViews
from har2load.bulk_scan import _body_presence, _framing_gap
from har2load.domain import Capture, Exchange, Har2LoadError, JSONValue
from har2load.exchange_review import verified_review
from har2load.exchange_review_xml import _obj, _objects
from har2load.full_view import publish_view
from har2load.http1_body import body_issues
from har2load.materialization import _Request
from har2load.presentation import envelope
from har2load.row_loop_model import templates
from har2load.serialization import canonical_bytes
from har2load.workspace import WorkspaceSnapshot

type _Row = dict[str, JSONValue]
_OPERATION = "review.issues"
_PREVIEW = 32
_KINDS = (
    "binding_different", "binding_unverified", "timing_overlap", "timing_unknown",
    "extraction_failed", "extraction_unverified", "representation_unresolved",
    "capture_error", "http_error", "request_body_gap", "response_body_gap",
    "response_body_conflict", "generation_warning", "generation_error",
    "polling_timeout", "polling_failed", "polling_http_error", "polling_correlation_review",
)
_NON_EXTRACTED = ("external", "literal", "generated", "agent_code")
# A digest pins the report, but additional diagnostic text and codes can be arbitrary.
_PUBLIC_CODES = (
    "CAPTURED_CHAIN_PARTIAL", "GENERATION_COOKIE_AUTH_UNVERIFIED", "EXTENSION_CODE_UNVERIFIED",
    "LOADRUNNER_DUPLICATE_HEADER_UNSUPPORTED", "LOADRUNNER_METASYNTAX_UNSUPPORTED",
    "LOADRUNNER_TEXT_UNSUPPORTED", "LOADRUNNER_NATIVE_INPUT_REPRESENTATION_UNSUPPORTED",
)


@dataclass(frozen=True)
class _Evidence:
    snapshot: WorkspaceSnapshot
    capture: Capture
    pins: _Row
    checks: list[JSONValue]
    source_indices: list[int] | None = None
    generation_status: JSONValue = "not_supplied"
    diagnostics: JSONValue = None


def _standalone(app: Application, workspace: Path, revision: int) -> _Evidence:
    snapshot, capture, _ = app._load(workspace, revision)
    pins: _Row = {"capture_sha256": capture.sha256,
                  "model_sha256": sha256(canonical_bytes(snapshot.scenario)).hexdigest()}
    return _Evidence(snapshot, capture, pins, app._extraction_checks(snapshot.scenario, capture))


def _load(app: Application, workspace: Path, revision: int, bundle: Path | None,
          source: Path | None, selection: Path | None, before_http1: Path | None) -> _Evidence:
    if type(revision) is not int or revision < 1:
        raise Har2LoadError("ARGUMENT_INVALID", "Specify an explicit positive revision.")
    provenance = any(p is not None for p in (source, selection, before_http1))
    if bundle is None:
        if provenance:
            raise Har2LoadError("REVIEW_ARGUMENT_INVALID", "Source evidence requires a bundle.")
        return _standalone(app, workspace, revision)
    if selection is not None and source is None:
        raise Har2LoadError("REVIEW_ARGUMENT_INVALID", "Selection requires the source HAR.")
    review = verified_review(app, workspace, bundle, revision=revision, full=provenance,
                             source=source, selection=selection, before_http1=before_http1)
    indices = [cast(int, r["source_index"]) for r in _objects(review.page)] if provenance else None
    report = review.bundle.report
    return _Evidence(review.snapshot, review.capture, review.pins,
                     cast(list[JSONValue], report["extraction_checks"]), indices,
                     review.bundle.manifest["generation_status"],
                     _obj(report["generation"]).get("diagnostics"))


class _Issues:
    """Count all findings even when retaining only the stdout preview."""

    def __init__(self, evidence: _Evidence, full: bool) -> None:
        self.full = full
        self.indices = {ex.id: ex.index for ex in evidence.capture.exchanges}
        self.sources = evidence.source_indices
        self.counts: Counter[str] = Counter()
        self.excluded: Counter[str] = Counter()
        self.rows: list[JSONValue] = []
        self.allowed_http: dict[str, _Row] = {}
        layout = evidence.snapshot.scenario.get("jmeter_layout")
        if isinstance(layout, dict):
            for poll in _objects(layout.get("polling_loops", [])):
                width = cast(int, poll["requests_per_attempt"])
                ids = cast(list[str], poll["exchange_ids"])
                self.allowed_http.update(dict.fromkeys(ids[width - 1::width], poll))

    def coordinates(self, entity: JSONValue, prefix: str = "") -> _Row:
        index = self.indices.get(entity) if isinstance(entity, str) else None
        result: _Row = {prefix + "import_index": index}
        if self.sources is not None and index is not None:
            result[prefix + "source_index"] = self.sources[index]
        return result

    def add(self, kind: str, entity: JSONValue, **details: JSONValue) -> None:
        self.counts[kind] += 1
        if self.full or len(self.rows) < _PREVIEW:
            self.rows.append({"kind": kind, **self.coordinates(entity), **details})

    def binding(self, row: _Row) -> None:
        if row["source_kind"] != "extracted":
            self.excluded[cast(str, row["source_kind"])] += 1
            return
        consumer = row["consumer_exchange_id"]
        details = self.coordinates(row["producer_exchange_id"], "producer_")
        details["binding_index"] = row["binding_index"]
        if row["status"] == "different":
            self.add("binding_different", consumer, **details)
        elif row["status"] == "unverified":
            self.add("binding_unverified", consumer, reason=row["reason"], **details)
        if row["timing"] in ("overlap", "unknown"):
            self.add(f"timing_{row['timing']}", consumer, **details)


def _polls(issues: _Issues, evidence: _Evidence, bindings: list[_Row]) -> None:
    checks = polling.reviewed_checks(evidence.snapshot.scenario, evidence.capture, bindings)
    for i, check in enumerate(_objects(checks)):
        for slot in cast(list[int], check["review_slots"]):
            first = cast(int, check["start"]) + slot - 1
            issues.add("polling_correlation_review", evidence.capture.exchanges[first].id,
                       polling_index=i, request_slot=slot)
        if check["outcome"] != "complete":
            end = cast(int, check["end"])
            issues.add("polling_" + str(check["outcome"]), evidence.capture.exchanges[end].id,
                       polling_index=i, ordinal=check["attempts"])


def _model(issues: _Issues, app: Application, evidence: _Evidence) -> None:
    for index, check in enumerate(_objects(evidence.checks)):
        status = check["status"]
        if status != "matched":
            unverified = status in ("partial", "unavailable", "limit_exceeded")
            kind = "extraction_unverified" if unverified else "extraction_failed"
            issues.add(kind, _obj(check["evidence"])["exchange_id"],
                       check_index=index, status=status)
    conflicts = app.editor.conflicts(evidence.snapshot.scenario, evidence.capture)
    for index, conflict in enumerate(_objects(conflicts)):
        if conflict["status"] == "unresolved":
            issues.add("representation_unresolved", conflict["exchange_id"], conflict_index=index)


def _loop_timing(issues: _Issues, evidence: _Evidence, views: SourceViews) -> None:
    layout = evidence.snapshot.scenario.get("jmeter_layout")
    if not isinstance(layout, dict) or not layout.get("row_loops"):
        return
    for i, loop in enumerate(_objects(layout["row_loops"])):
        producer = cast(str, loop["producer_id"])
        width = len(templates(loop))
        for offset, consumer in enumerate(cast(list[str], loop["exchange_ids"])):
            timing = binding_audit._timing(views, producer, consumer)
            if timing in ("overlap", "unknown"):
                row, slot = divmod(offset, width)
                issues.add("timing_" + timing, consumer, loop_index=i, ordinal=row + 1,
                           request_slot=slot + 1, **issues.coordinates(producer, "producer_"))


def _object(value: JSONValue) -> _Row:
    # Invalid HAR fields are themselves evidence, not a malformed review bundle.
    return value if isinstance(value, dict) else {}


def _request_gap(views: SourceViews, exchange: Exchange) -> str | None:
    try:
        request = _Request(views, exchange, [], {}, [])
        presence = _body_presence(request)
        if presence == "absent":
            return None
        if presence != "present":
            return presence.removeprefix("unscanned_")
        body = views.body(exchange.id, "request")
        if body.availability == "empty" or body.text == "":
            if gap := _framing_gap(request.request):
                return gap.removeprefix("unscanned_")
    except Har2LoadError as exc:
        # An unresolved representation is reported separately, not as lost content.
        return None if exc.code == "BINDING_REPRESENTATION_CONFLICT" else "invalid"
    availability = body.availability
    return availability if availability in ("unavailable", "invalid") else None


def _capture(issues: _Issues, views: SourceViews, exchange: Exchange) -> None:
    entry = _object(exchange.raw)
    request, response = _object(entry.get("request")), _object(entry.get("response"))
    status = response.get("status")
    if (type(status) is int and 400 <= status <= 599
            and not polling.accepts(issues.allowed_http.get(exchange.id, {}), status)):
        issues.add("http_error", exchange.id, code="HTTP_4XX" if status < 500 else "HTTP_5XX")
    diagnostics = (*exchange.diagnostics, *exchange.request_body.diagnostics,
                   *exchange.response_body.diagnostics)
    if any(d.code == "HAR_INVALID_FIELD" for d in diagnostics):
        issues.add("capture_error", exchange.id, code="HAR_INVALID_FIELD")
    if gap := _request_gap(views, exchange):
        issues.add("request_body_gap", exchange.id, status=gap)
    for code in body_issues(entry, request, response):
        if code in ("FAILED_REQUEST", "STATUS_UNKNOWN"):
            issues.add("capture_error", exchange.id, code=code)
        elif code.endswith("_CONFLICT") or code == "INVALID_SIZE":
            issues.add("response_body_conflict", exchange.id, code=code)
        elif code != "SIZE_UNKNOWN":  # Unknown length alone is not a gap in embedded text.
            issues.add("response_body_gap", exchange.id, code=code)


def _generation(issues: _Issues, diagnostics: JSONValue) -> None:
    for index, row in enumerate(_objects(diagnostics)):
        severity, target, code = row.get("severity"), row.get("target"), row.get("code")
        if severity == "info":
            continue
        if severity not in ("warning", "error") or target not in ("jmeter", "loadrunner", None):
            raise Har2LoadError("REVIEW_BUNDLE_INVALID", "Invalid generation diagnostic.", 3)
        issues.add(f"generation_{severity}", row.get("entity_id"), diagnostic_index=index,
                   target=target, code=code if code in _PUBLIC_CODES else "OTHER")


def _summary(app: Application, evidence: _Evidence, issues: _Issues, binding_count: int) -> _Row:
    scenario = evidence.snapshot.scenario
    return {
        **evidence.pins, "generation_status": evidence.generation_status,
        "index_base": 0, "exchange_count": len(evidence.capture.exchanges),
        "binding_count": binding_count, "check_count": len(evidence.checks),
        "external_input_count": app._parameter_counts(scenario)["external_input_count"],
        "non_extracted_bindings": {k: issues.excluded[k] for k in _NON_EXTRACTED},
        "total": issues.counts.total(), "counts": {k: issues.counts[k] for k in _KINDS},
        "scope": "recorded_evidence_not_causality", "target_readiness": "not_evaluated",
        "native_validation": "not_run", "execution": "not_run",
    }


def _collect(app: Application, evidence: _Evidence, full: bool) -> tuple[_Row, list[JSONValue]]:
    issues = _Issues(evidence, full)
    bindings = binding_audit._rows(app, evidence.snapshot.scenario, evidence.capture)
    for row in bindings:
        issues.binding(row)
    views = SourceViews(evidence.capture, cast(list[JSONValue],
                        evidence.snapshot.scenario.get("representation_selections", [])))
    _loop_timing(issues, evidence, views)
    _polls(issues, evidence, bindings)
    _model(issues, app, evidence)
    if evidence.generation_status != "not_supplied":
        _generation(issues, evidence.diagnostics)
    for exchange in evidence.capture.exchanges:
        _capture(issues, views, exchange)
    return _summary(app, evidence, issues, len(bindings)), issues.rows


def _publish(workspace: Path, snapshot: WorkspaceSnapshot, output: Path, data: _Row,
             summary: _Row, inputs: tuple[Path, ...]) -> _Row:
    try:
        return publish_view(_OPERATION, workspace, snapshot, output, data, summary,
                            other_inputs=inputs)
    except (RuntimeError, ValueError, OSError):
        raise Har2LoadError("VIEW_OUTPUT_UNSAFE", "Cannot verify output destination.", 3) from None


def review_issues(app: Application, workspace: Path, revision: int, *, bundle: Path | None = None,
                  source: Path | None = None, selection: Path | None = None,
                  before_http1: Path | None = None, output: Path | None = None) -> _Row:
    """Return bounded issue coordinates or publish the complete private issue table."""
    evidence = _load(app, workspace, revision, bundle, source, selection, before_http1)
    summary, rows = _collect(app, evidence, output is not None)
    truncated = len(rows) < cast(int, summary["total"])
    data: _Row = {**summary, "rows": rows, "rows_truncated": truncated}
    if output is not None:
        inputs = tuple(p for p in (bundle, source, selection, before_http1) if p is not None)
        return _publish(workspace, evidence.snapshot, output, data, summary, inputs)
    result = envelope(_OPERATION, {**data, "write_performed": False},
                      workspace_id=evidence.snapshot.workspace_id, scenario_revision=revision)
    # There is no paging token: repeat this exact review with --output for all rows.
    result["truncated"] = truncated
    return result
