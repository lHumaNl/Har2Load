"""File-first binding review: human-readable JSON, explicit paths, no implicit apply."""

import json
from hashlib import sha256
from pathlib import Path
from typing import cast

from har2load import __version__
from har2load.application import Application
from har2load.bulk_plan import BindingPlan, load_plan, plan_relative
from har2load.bulk_proposal import BindingPreview, current_preview
from har2load.domain import Har2LoadError, JSONValue
from har2load.presentation import envelope
from har2load.private_output import inside_input, publish_new
from har2load.serialization import canonical_bytes
from har2load.workspace import read_limited

type _Row = dict[str, JSONValue]
REPORT_LIMIT = 16 * 1024 * 1024


def _note(text: str, literals: tuple[str, ...]) -> str:
    # Operator-authored explanations are not an excuse to echo the selected scalar.
    return "[see plan]" if any(value in text for value in literals) else text


def _report(plan_path: Path, plan: BindingPlan, preview: BindingPreview, summary: _Row) -> bytes:
    snap = preview.snap
    rules: list[JSONValue] = []
    literals = preview.literals
    for rule in plan.rules:
        group = preview.review_rule(rule.variable_id)
        reasons = {e.site_id: e.reason for e in rule.exclude}
        for site in cast(list[_Row], group["sites"]):
            if reason := reasons.get(cast(str, site["site_id"])):
                site["exclusion_reason"] = _note(reason, literals)
        rules.append({"variable_id": rule.variable_id, "purpose": _note(rule.purpose, literals),
                      **group})
    doc = {"summary": summary, "inputs": {
        "plan_file": plan_path.name, "plan_sha256": plan.sha256, "workspace": plan.workspace_ref,
        "workspace_id": snap.workspace_id, "base_revision": plan.base_revision,
        "capture_sha256": snap.capture_sha256, "model_sha256": sha256(
            canonical_bytes(snap.scenario)).hexdigest(), "preview_pin": preview.pin,
        "allow_partial": plan.allow_partial}, "rules": rules,
        "schema_version": "1.0", "kind": "bulk_binding_review", "producer_version": __version__}
    raw = (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > REPORT_LIMIT:
        raise Har2LoadError("BULK_REPORT_LIMIT", "Report exceeds the output budget.", 3)
    return raw


def _destination(path: Path, workspace: Path, inputs: tuple[Path, ...]) -> None:
    try:
        unsafe = inside_input(path.parent, [workspace]) or inside_input(path, (workspace, *inputs))
    except (RuntimeError, OSError):
        unsafe = True
    if unsafe:
        raise Har2LoadError("BULK_DESTINATION_INVALID", "Choose a new file outside inputs.", 3)


def _recheck_inputs(app: Application, path: Path, plan: BindingPlan, preview: BindingPreview
                    ) -> None:
    # Optimistic recheck after a potentially long scan. Apply independently checks
    # its pins under the workspace writer lock; an output file is not a reservation.
    head = app.store._manifest(plan.workspace)
    if (head.get("workspace_id") != preview.snap.workspace_id
            or head.get("scenario_revision") != plan.base_revision
            or head.get("head_sha256") != preview.snap.head_sha256
            or load_plan(path).sha256 != plan.sha256):
        raise Har2LoadError("BULK_PLAN_STALE", "Inputs changed during check; check again.", 4)


def run_file_plan(app: Application, plan_path: Path, *, report: Path | None = None,
                  review: Path | None = None, output: Path | None = None) -> _Row:
    preparing = review is not None
    if preparing != (output is not None) or preparing and report is not None:
        raise Har2LoadError("BULK_ARGUMENT_INVALID", "Invalid file workflow arguments.", 2)
    review = plan_relative(plan_path, review) if review is not None else None
    report = plan_relative(plan_path, report) if report is not None else None
    output = plan_relative(plan_path, output) if output is not None else None
    plan = load_plan(plan_path)
    preview = current_preview(app, plan.workspace, plan.base_revision, {
        r.variable_id: [e.site_id for e in r.exclude] for r in plan.rules})
    blocker = preview.publication_blocker(plan.allow_partial)
    summary: _Row = {"can_prepare": blocker is None, "blocker": blocker,
                     "rule_count": len(plan.rules), "site_count": len(preview.sites),
                     **preview.counts(), "partial": preview.partial,
                     "change_sha256": (
                         sha256(preview.change).hexdigest() if preview.change else None),
                     "target_readiness": "not_evaluated"}
    data: _Row = {"summary": summary, "workspace_changed": False, "write_performed": False}
    if report is not None or review is not None:
        expected = _report(plan_path, plan, preview, summary)
        if review is not None:
            if read_limited(review, REPORT_LIMIT, private=True) != expected:
                raise Har2LoadError("BULK_REVIEW_MISMATCH",
                                    "Saved report differs from the current check; check again.", 4)
            assert output is not None
            destination, content = output, preview.verified_change(plan.allow_partial)
            _destination(destination, plan.workspace, (plan_path, review))
            data["changeset_path"] = str(destination)
        else:
            assert report is not None
            destination, content = report, expected
            _destination(destination, plan.workspace, (plan_path,))
            data["report_path"] = str(destination)
        _recheck_inputs(app, plan_path, plan, preview)
        publish_new(destination, content, prefix="BULK")
        data.update(report_sha256=sha256(expected).hexdigest(), write_performed=True)
    return envelope("bulk.prepare" if preparing else "bulk.check", data,
                    workspace_id=preview.snap.workspace_id, scenario_revision=plan.base_revision)
