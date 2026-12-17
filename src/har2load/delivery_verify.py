"""Offline evidence for one pinned JMeter bundle and its exact SAZ review copy."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import cast
from xml.etree import ElementTree as ET

from har2load import binding_audit, polling
from har2load.application import Application
from har2load.cookies import COOKIE_POLICY
from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.exchange_review import VerifiedReview, publish_review, verified_review
from har2load.exchange_review_native import NATIVE_PRODUCERS
from har2load.exchange_review_xml import _obj, _objects
from har2load.presentation import envelope
from har2load.saz_export import MAX_ENTRIES, MAX_MEMBER_TOTAL, export_saz
from har2load.serialization import canonical_bytes
from har2load.workspace import read_limited

type _Row = dict[str, JSONValue]
_OPERATION = "verify.delivery"
# The exporter limits expanded payloads; allow bounded ZIP overhead for three files/session.
_MAX_ARCHIVE_BYTES = MAX_MEMBER_TOTAL + MAX_ENTRIES * 1024
_MANIFEST_KEYS = {
    "schema_version", "kind", "status", "workspace_id", "scenario_revision", "capture_sha256",
    "model_sha256", "report_sha256", "profile", "targets", "generation_status", "files",
    "redaction", "contains_sensitive_data", "cookie_policy", "initial_cookie_count",
    "native_validation", "execution",
}
_COMPONENTS = (
    "HTTPSamplerProxy", "TestFragmentController", "ModuleController", "TransactionController",
    "GenericController", "LoopController", "CounterConfig", "ThreadGroup", "Arguments",
    "CookieManager", "CacheManager", "WhileController", "ConstantTimer", "ResponseAssertion",
    "IfController", "UserParameters",
    "JSONPostProcessor", "JMESPathExtractor", "BoundaryExtractor", "RegexExtractor",
    "JSR223PreProcessor", "JSR223PostProcessor",
)


def _invalid() -> Har2LoadError:
    return Har2LoadError("DELIVERY_MANIFEST_INVALID", "Expected an exact generated bundle.", 3)


def _inventory(directory: Path, files: _Row) -> None:
    # Inspect only the parents of already allowlisted files; never descend into extra entries.
    expected: dict[Path, set[str]] = {directory: {"manifest.json"}}
    for name in files:
        parent = directory
        for part in name.split("/"):
            expected.setdefault(parent, set()).add(part)
            parent /= part
    try:
        for parent, names in expected.items():
            for entry in parent.iterdir():
                if entry.name not in names:
                    raise _invalid()
                names.remove(entry.name)
            if names:
                raise _invalid()
    except OSError:
        raise _invalid() from None


def _manifest(review: VerifiedReview, directory: Path) -> None:
    bundle = review.bundle
    meta = bundle.manifest
    gen = _obj(bundle.report["generation"])
    if bundle.report["producer_version"] not in NATIVE_PRODUCERS:
        raise Har2LoadError("DELIVERY_LAYOUT_UNSUPPORTED",
                            "Delivery requires a reproducible native-editable JMeter bundle.", 3)
    if set(meta) != _MANIFEST_KEYS or sha256(canonical_bytes(meta)).hexdigest() != bundle.digest:
        raise _invalid()
    if meta["redaction"] != "off" or meta["contains_sensitive_data"] is not True:
        raise _invalid()
    if not (meta["native_validation"] == gen.get("native_validation") == "not_run"
            and meta["cookie_policy"] == gen.get("cookie_policy") == COOKIE_POLICY
            and type(meta["initial_cookie_count"]) is int
            and meta["initial_cookie_count"] == len(cast(list[JSONValue], gen["initial_cookies"]))):
        raise _invalid()
    _inventory(directory, _obj(meta["files"]))


def _check_report(review: VerifiedReview, parameters: _Row) -> None:
    report = review.bundle.report
    statuses, generation = _obj(report.get("statuses")), _obj(report.get("generation"))
    if (statuses.get("native_validation") != "not_run" or statuses.get("execution") != "not_run"
            or generation.get("wire_parity") != "unverified"
            or generation.get("contains_sensitive_data") is not True
            or canonical_bytes(report.get("parameters")) != canonical_bytes(parameters)
            or _obj(report.get("scenario")).get("ordered_exchange_ids")
            != review.snapshot.scenario.get("ordered_exchange_ids")):
        raise _invalid()


def _comment_count(capture: Capture) -> int:
    labels = (_obj(e.raw).get("comment") for e in capture.exchanges)
    count = sum(isinstance(label, str) and bool(label.strip()) for label in labels)
    if count != len(capture.exchanges):
        raise Har2LoadError("DELIVERY_COMMENT_MISSING",
                            "Every delivered HAR entry requires a nonblank comment.", 3)
    return count


def _saz(workspace: Path, path: Path, capture: Capture, capture_review: bool,
         reconstruct_forms: bool) -> _Row:
    comments = _comment_count(capture)
    # Re-export in memory. Treat the supplied archive solely as an opaque byte stream.
    expected = export_saz(workspace / "capture.har", None, capture_review=capture_review,
                          reconstruct_forms=reconstruct_forms)
    data = _obj(expected["data"])
    digest = sha256(read_limited(path, _MAX_ARCHIVE_BYTES, private=True)).hexdigest()
    if (data["capture_sha256"] != capture.sha256 or data["entry_count"] != comments
            or data["output_sha256"] != digest):
        raise Har2LoadError("DELIVERY_SAZ_MISMATCH",
                            "SAZ differs from the exact export for this capture and options.", 3)
    return {"saz_sha256": digest, "comment_count": comments, "capture_review": capture_review,
            "reconstruct_forms": reconstruct_forms, "saz_status": "exact_reexport",
            "missing_response_count": data.get("missing_response_count", 0),
            "review_issue_entry_count": data.get("review_issue_entry_count", 0),
            **{key: data[key] for key in ("entry_count", "step_count", "reconstructed_form_count",
                                          "missing_response_body_count")}}


def _structure(root: ET.Element) -> _Row:
    counts = Counter(node.tag for node in root.iter())
    return {**{tag: counts[tag] for tag in _COMPONENTS},
            "JSR223": sum(n for tag, n in counts.items() if tag.startswith("JSR223")),
            "variable_scope": sum(node.text == "variable" for node in
                                  root.iter("stringProp") if node.get("name") == "Sample.scope"),
            "scope_variable_references": sum(node.get("name") == "Scope.variable"
                                             for node in root.iter("stringProp"))}


def _warnings(saz: _Row, audit: _Row, checks: _Row, review: VerifiedReview) -> list[JSONValue]:
    # Never echo free-form bundle diagnostics, labels, or author-controlled identifiers.
    flags = {
        "SAZ_RESPONSE_BODY_UNAVAILABLE": saz["missing_response_body_count"],
        "SAZ_CAPTURE_REVIEW": saz["review_issue_entry_count"],
        "SAZ_FORM_RECONSTRUCTED": saz["reconstructed_form_count"],
        "BINDING_DIFFERENT": _obj(audit["counts"])["different"],
        "BINDING_UNVERIFIED": _obj(audit["counts"])["unverified"],
        "BINDING_TIMING_OVERLAP": _obj(audit["timing_counts"])["overlap"],
        "BINDING_TIMING_UNKNOWN": _obj(audit["timing_counts"])["unknown"],
        "EXTRACTION_NOT_MATCHED": any(status != "matched" for status in checks),
        "GENERATION_PARTIAL": review.bundle.manifest["generation_status"] == "partial",
        "GENERATION_WARNINGS": any(
            d.get("severity") == "warning" for d in
            _objects(_obj(review.bundle.report["generation"]).get("diagnostics"))),
    }
    return [code for code, present in flags.items() if present]


def _summary(app: Application, review: VerifiedReview, saz: _Row, audit: _Row) -> _Row:
    records = _objects(review.bundle.report["extraction_checks"])
    checks: _Row = dict(Counter(cast(str, row["status"]) for row in records))
    generation = review.bundle.manifest["generation_status"]
    warnings = _warnings(saz, audit, checks, review)
    return {
        **review.pins, **saz, "index_base": 0, "total": len(review.capture.exchanges),
        **app._parameter_counts(review.snapshot.scenario),
        "row_loop_count": len(review.bundle.root.findall(".//LoopController")),
        "polling_loop_count": len(review.bundle.root.findall(".//WhileController")),
        "bundle_producer_version": review.bundle.report["producer_version"],
        "generation_status": generation, "jmeter_status": "regenerated_and_verified",
        "status": "verified_with_warnings" if warnings else "verified", "warnings": warnings,
        "xml_counts": _structure(review.bundle.root), "extraction_counts": checks,
        "audit": {key: value for key, value in audit.items()
                  if key not in ("rows", "offset", "limit")},
        "scope": "generated_structure_not_wire", "execution": "not_run",
        "native_validation": "not_run", "wire_parity": "unverified",
        "target_readiness": "not_evaluated", "contains_sensitive_data": True,
    }


def _details(parameters: _Row, audit: _Row) -> _Row:
    # Include iteration/session providers which have no owning exchange. Initial values,
    # captured scalar values and executable source are unnecessary for this join.
    providers: list[JSONValue] = [
        {"variable_id": var["id"], "name": var["name"], "initialize": var["initialize"],
         "source_kind": _obj(var["source"])["kind"], "value_type": var["value_type"],
         "extractor_id": _obj(var["source"]).get("extractor_id")}
        for var in _objects(parameters["variables"])]
    return {"audit": audit, "providers": providers, "consumers": parameters["bindings"],
            "extractors": parameters["extractors"]}


def _arguments(revision: int, capture_review: bool, reconstruct_forms: bool) -> None:
    if type(revision) is not int or revision < 1:
        raise Har2LoadError("ARGUMENT_INVALID", "Specify an explicit positive revision.")
    if type(capture_review) is not bool or type(reconstruct_forms) is not bool:
        raise Har2LoadError("ARGUMENT_INVALID", "Expected boolean SAZ options.")


def verify_delivery(app: Application, workspace: Path, bundle: Path, saz: Path, *,
                    revision: int, source: Path | None = None, selection: Path | None = None,
                    before_http1: Path | None = None, capture_review: bool = False,
                    reconstruct_forms: bool = False, output: Path | None = None) -> _Row:
    """Check delivery identity and recorded evidence; this is not live or native validation."""
    _arguments(revision, capture_review, reconstruct_forms)
    review = verified_review(app, workspace, bundle, source=source, selection=selection,
                             before_http1=before_http1, full=output is not None, revision=revision)
    _manifest(review, bundle)
    parameters = app._parameters(review.snapshot.scenario)
    _check_report(review, parameters)
    archive = _saz(workspace, saz, review.capture, capture_review, reconstruct_forms)
    bindings = binding_audit._rows(app, review.snapshot.scenario, review.capture)
    audit = binding_audit._data(bindings, 0, len(bindings))
    summary = _summary(app, review, archive, audit)
    checks = polling.reviewed_checks(review.snapshot.scenario, review.capture, bindings)
    if any(_obj(row)["review_slots"] for row in checks):
        cast(list[JSONValue], summary["warnings"]).append("POLLING_CORRELATION_REVIEW")
        summary["status"] = "verified_with_warnings"
    if any(_obj(row)["outcome"] != "complete" for row in checks):
        cast(list[JSONValue], summary["warnings"]).append("POLLING_NOT_COMPLETED")
        summary["status"] = "verified_with_warnings"
    if output is not None:
        inputs = (bundle, saz, source, selection, before_http1)
        return publish_review(_OPERATION, review, workspace, output, inputs, summary,
                              {**_details(parameters, audit), "polling_checks": checks})
    return envelope(_OPERATION, {**summary, "write_performed": False},
                    workspace_id=review.snapshot.workspace_id, scenario_revision=revision)
