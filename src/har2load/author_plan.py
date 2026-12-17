"""Compile an editable, pinned recipe to regular changesets. No workspace writes."""

import json
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import cast

from har2load import binding_audit, extractor_chain, generation, polling
from har2load.application import Application
from har2load.author_layout import Row, candidates, exchange, require, rows, setup_operations
from har2load.author_variables import check_copied_forms, compile_variables
from har2load.binding_locations import SourceViews
from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.full_view import publish_view
from har2load.http1_render import check_json_budget
from har2load.jmeter_native_runtime import ENCODING_UNSUPPORTED
from har2load.presentation import envelope, record
from har2load.private_output import inside_input, publish_new
from har2load.reporting import ReportPublisher
from har2load.runtime_planning import GenerationPlanner
from har2load.scenario import _MAX_EVIDENCE, _MAX_OPERATIONS, ChangeSet
from har2load.serialization import canonical_bytes, metadata_object
from har2load.workspace import MAX_REVISIONS, history_budget, read_limited, revision_event

_LIMIT = 1024 * 1024
_KEYS = {"schema_version", "base_revision", "base_capture_sha256", "base_model_sha256",
         "index_base", "author", "rationale", "evidence"}
_EXTRA = {"layout", "group_names", "variables", "resolve", "resolve_json_text", "notes"}


def _pins(capture: Capture, model: Row) -> Row:
    return {"base_revision": model["revision"], "base_capture_sha256": capture.sha256,
            "base_model_sha256": sha256(canonical_bytes(model)).hexdigest()}


def _eligible(model: Row, capture: Capture, grouping: Grouping) -> None:
    require(model["schema_version"] in ("1.5", "1.6") and
            grouping.ordered_exchange_ids == tuple(e.id for e in capture.exchanges),
            "Author plans require scenario 1.5 or 1.6 in HAR order.")


def init_plan(app: Application, workspace: Path, revision: int, output: Path) -> Row:
    snapshot, capture, grouping = app._load(workspace, revision)
    if snapshot.latest_revision != revision:
        raise Har2LoadError("REVISION_CONFLICT", "Use the current HEAD for authoring.", 4)
    _eligible(snapshot.scenario, capture, grouping)
    require(not inside_input(output, (workspace,)), "Create the draft outside the workspace.")
    pins = _pins(capture, snapshot.scenario)
    draft = {**pins, "schema_version": "1.0", "index_base": 0, "author": "", "rationale": "",
             "notes": "", "evidence": [], "resolve_json_text": [], "resolve": [],
             "group_names": [], "layout": None, "variables": []}
    raw = (json.dumps(draft, indent=2) + "\n").encode()
    eligible = candidates(snapshot.scenario, capture)
    publish_new(output, raw, prefix="AUTHOR")
    return envelope("author.init", {
        **pins, **app._conflict_counts(capture, snapshot.scenario),
        "exchange_count": len(capture.exchanges), "group_count": len(grouping.groups),
        "json_text_candidates": list(eligible[:1024]), "candidate_count": len(eligible),
        "candidates_truncated": len(eligible) > 1024,
        "draft_sha256": sha256(raw).hexdigest(), "workspace_changed": False,
        "write_performed": True,
    }, workspace_id=snapshot.workspace_id, scenario_revision=revision)


def _read(plan: Path, pin: str | None) -> tuple[Row, str]:
    raw = read_limited(plan, _LIMIT, private=True)
    digest = sha256(raw).hexdigest()
    if pin is not None and pin != digest:
        raise Har2LoadError("AUTHOR_PLAN_CHANGED", "Plan bytes changed; run author check again.", 4)
    try:
        check_json_budget(raw)
        doc = metadata_object(raw)
    except Har2LoadError:
        raise Har2LoadError("AUTHOR_PLAN_INVALID", "Expected a bounded strict JSON object.", 3
                            ) from None
    require(_KEYS <= doc.keys() <= _KEYS | _EXTRA and doc["schema_version"] == "1.0"
            and type(doc["index_base"]) is int and doc["index_base"] == 0
            and type(doc["base_revision"]) is int and isinstance(doc.get("notes", ""), str),
            "Invalid author plan schema, keys or index base.")
    for key, limit in (("author", 128), ("rationale", 4096)):
        text = doc[key]
        require(isinstance(text, str) and bool(text.strip()) and len(text) <= limit,
                f"Provide nonblank {key} up to {limit} characters.", "/" + key)
    return doc, digest


def _evidence(doc: Row, capture: Capture) -> list[JSONValue]:
    items = rows(doc["evidence"], "/evidence")
    require(1 <= len(items) <= _MAX_EVIDENCE,
            f"evidence: got {len(items)}; expected 1..{_MAX_EVIDENCE}.", "/evidence")
    result: list[JSONValue] = []
    for item in items:
        require(item.keys() == {"exchange", "location"}, "Expected exchange and HAR location.")
        result.append({"exchange_id": exchange(capture, item["exchange"]),
                       "location": item["location"]})
    return result


def _units(operations: list[Row]) -> list[list[Row]]:
    """Keep each producer pair together and place parents before dependent batches."""
    variables: dict[str, list[Row]] = {}
    needs: dict[str, set[str]] = {}
    key = ""
    for op in operations:
        if "variable" in op:
            var = cast(Row, op["variable"])
            key = cast(str, var["id"])
            variables[key] = [op]
            needs[key] = set()
        elif "extractor" in op:
            ext = cast(Row, op["extractor"])
            require(key in variables and len(variables[key]) == 1, "Invalid producer pair.")
            variables[key].append(op)
            needs[key].update(extractor_chain.dependencies(cast(Row, ext["selector"])))
    result: list[list[Row]] = []
    while needs:
        ready = [key for key, parents in needs.items() if not parents.intersection(needs)]
        require(bool(ready), "Cyclic producer declarations.", "/variables")
        for key in ready:
            result.append(variables[key])
            del needs[key]
    return result


@dataclass
class _Proposal:
    app: Application
    capture: Capture
    grouping: Grouping
    model: Row
    digest: str
    common: Row
    history_bytes: int
    parent: str | None
    files: dict[str, bytes] = field(default_factory=dict)
    changes: list[JSONValue] = field(default_factory=list)

    def batch(self, operations: list[Row]) -> None:
        if not operations:
            return
        number = len(self.files) + 1
        change_id = f"author-{self.digest[:48]}-{number}"
        data: Row = {**self.common, **_pins(self.capture, self.model), "change_id": change_id,
                     "operations": cast(JSONValue, operations)}
        raw = canonical_bytes(data)
        if len(raw) > _LIMIT:
            # Never split an extractor from its variable. Large mixed batches
            # also need producer dependency order before an intermediate save.
            if any("variable" in op for op in operations):
                units = _units(operations) + [[op] for op in operations if "binding" in op]
            else:
                units = [[op] for op in operations]
            require(len(units) > 1, "One indivisible operation group exceeds 1 MiB.")
            mid = len(units) // 2
            for group in (units[:mid], units[mid:]):
                self.batch([op for unit in group for op in unit])
            return
        require(cast(int, self.model["revision"]) < MAX_REVISIONS, "Workspace history limit.")
        self.model = self.app.editor.apply(self.model, self.capture, self.grouping,
                                           ChangeSet.parse(data))
        # Timestamps and parent hashes have fixed widths. Do not write a trial history.
        event = revision_event(self.parent, self.model, data, "2000-01-01T00:00:00.000000Z")
        self.history_bytes = history_budget(self.history_bytes, canonical_bytes(event))
        self.parent = "0" * 64
        name = f"change-{number:03d}.json"
        self.files[name] = raw
        self.changes.append({"file": name, "sha256": sha256(raw).hexdigest(),
                             "operation_count": len(operations),
                             "base_revision": data["base_revision"]})

    def compile(self, doc: Row) -> None:
        setup = setup_operations(doc, self.capture, self.model)
        require(len(setup) <= 1024, "At most 1024 setup operations; split the plan.")
        for i in range(0, len(setup), _MAX_OPERATIONS):
            self.batch(setup[i:i + _MAX_OPERATIONS])
        views = SourceViews(self.capture, cast(list[JSONValue],
                                               self.model["representation_selections"]))
        ops = compile_variables(doc.get("variables", []), views)
        if len(ops) <= _MAX_OPERATIONS:
            self.batch(ops)
        else:
            batch: list[Row] = []
            for unit in _units(ops):
                if len(batch) + len(unit) > _MAX_OPERATIONS:
                    self.batch(batch)
                    batch = []
                batch.extend(unit)
            self.batch(batch)
            self.batch([op for op in ops if "binding" in op])
        require(bool(self.files), "No changes proposed.")
        check_copied_forms(doc.get("variables", []), views, self.app._parameters(self.model))

    def _explain(self, diagnostic: Row) -> Row:
        if diagnostic["code"] == ENCODING_UNSUPPORTED:
            for binding in cast(list[Row], self.app._parameters(self.model)["bindings"]):
                if binding["id"] == diagnostic["entity_id"]:
                    index = next(e.index for e in self.capture.exchanges
                                 if e.id == binding["exchange_id"])
                    diagnostic.update(exchange=index, destination=binding["location"],
                                      variable_id=binding["variable_id"],
                                      hint="Check the destination encoding and producer type. "
                                      "Native JSON string slots have no live escaping; require "
                                      "a supported safe source, not a raw external string.")
                    break
        return diagnostic

    def preview(self) -> tuple[Row, Row]:
        checks = self.app._extraction_checks(self.model, self.capture)
        audit = binding_audit._rows(self.app, self.model, self.capture)
        polls = polling.reviewed_checks(self.model, self.capture, audit)
        evidence = binding_audit._data(audit, 0, len(audit))
        plan = GenerationPlanner().build(self.capture, self.grouping, self.model)
        if not any(d.severity == "error" for d in plan.diagnostics):
            plan = replace(generation._environment_plan(plan, self.capture, self.model),
                           jmeter_ineligible_exports=generation._ineligible_exports(checks, plan),
                           jmeter_verified_pools=generation._verified_pools(checks))
        target = generation._target("jmeter", plan, self.model, None, False, "editable", True,
                                    None, "native")
        summary: Row = {
            "plan_sha256": self.digest, "workspace_changed": False,
            "proposed_revision": self.model["revision"],
            "proposed_model_sha256": sha256(canonical_bytes(self.model)).hexdigest(),
            "change_count": len(self.changes), "changes": self.changes,
            "operation_count": sum(cast(int, c["operation_count"]) for c in
                                   cast(list[Row], self.changes)),
            **self.app._conflict_counts(self.capture, self.model),
            **self.app._parameter_counts(self.model), "jmeter_preview": target.status,
            "row_loop_count": target.metadata.get("row_loop_count", 0),
            "polling_loop_count": target.metadata.get("polling_loop_count", 0),
            "polling_review_count": sum(len(cast(list[int], cast(Row, p)["review_slots"]))
                                        for p in polls),
            "preview_options": "editable_default_services_no_seeds",
            "diagnostic_codes": cast(JSONValue, sorted({d.code for d in target.diagnostics})),
            "partial_checks": sum(c["status"] == "partial" for c in cast(list[Row], checks)),
            "counts": evidence["counts"], "timing_counts": evidence["timing_counts"],
            "native_validation": "not_run", "execution": "not_run",
        }
        return summary, {**summary, "checks": checks, "audit": evidence,
                         "polling_checks": polls,
                         "diagnostics": [self._explain(record(d)) for d in target.diagnostics],
                         "proposed_model": self.model}

    def publish(self, output: Path, summary: Row) -> None:
        manifest: Row = {**summary, "schema_version": "1.0", "status": "complete",
                         "contains_sensitive_data": True}
        try:
            output.mkdir(mode=0o700)
            for name, raw in self.files.items():
                ReportPublisher.write_file(output / name, raw)
            ReportPublisher.write_file(output / "manifest.json", canonical_bytes(manifest))
        except FileExistsError:
            raise Har2LoadError("AUTHOR_DESTINATION_EXISTS", "Use a new directory.", 4) from None
        except OSError:
            raise Har2LoadError("AUTHOR_WRITE_FAILED", "Keep partial output; retry elsewhere.", 5
                                ) from None


def compile_plan(app: Application, workspace: Path, plan: Path, *, report: Path | None = None,
                 output: Path | None = None, pin: str | None = None) -> Row:
    require((output is None) == (pin is None) and not (output and report),
            "Prepare requires the reviewed plan SHA-256 and a new directory.")
    doc, digest = _read(plan, pin)
    snap, capture, grouping = app._load(workspace)
    if any(doc[k] != v for k, v in _pins(capture, snap.scenario).items()):
        raise Har2LoadError("AUTHOR_BASE_MISMATCH", "Recheck capture, HEAD and model pins.", 4)
    _eligible(snap.scenario, capture, grouping)
    common: Row = {"schema_version": "1.0", "author": doc["author"],
                   "rationale": doc["rationale"], "evidence": _evidence(doc, capture)}
    proposal = _Proposal(app, capture, grouping, snap.scenario, digest, common,
                         app.store.history_size(workspace, snap), snap.head_sha256)
    proposal.compile(doc)
    summary, details = proposal.preview()
    summary.update(_pins(capture, snap.scenario))
    operation = "author.prepare" if output else "author.check"
    if report:
        return publish_view(operation, workspace, snap, report, details, summary,
                            other_inputs=(plan,))
    if output:
        require(not inside_input(output, (workspace, plan)), "Use a new directory outside inputs.")
        proposal.publish(output, summary)
    return envelope(operation, {**summary, "write_performed": output is not None},
                    workspace_id=snap.workspace_id, scenario_revision=snap.scenario_revision)
