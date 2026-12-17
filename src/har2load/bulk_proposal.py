"""Propose ordinary bindings from recorded scalar evidence; never edit a workspace."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import cast

from har2load.application import Application
from har2load.binding_locations import SourceViews
from har2load.bulk_scan import scan_exchange
from har2load.domain import Capture, Exchange, Grouping, Har2LoadError, JSONValue
from har2load.parameters import MAX_BINDINGS, MAX_LITERAL_LENGTH
from har2load.presentation import envelope, validate_range
from har2load.private_output import inside_input, publish_new
from har2load.scenario import ChangeSet
from har2load.serialization import canonical_bytes
from har2load.workspace import WorkspaceSnapshot

type _Row = dict[str, JSONValue]
_VERSION = "bulk_bindings_v1"
_MAX_RULES = 16
_MAX_ROWS = 4096
_MAX_SCAN_CALLS = 16384
_MAX_SCAN_BYTES = 256 * 1024 * 1024
_MAX_CHANGE_BYTES = 1024 * 1024
_MAX_PAGE_BYTES = 64 * 1024
_MAX_PAGE = 20
_STATUSES = ("selected", "satisfied", "excluded", "conflict", "unsupported", "unscanned")


def _require(ok: bool, code: str, message: str) -> None:
    if not ok:
        raise Har2LoadError("BULK_" + code, message, 3)


def _digest(value: JSONValue) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


def _records(parameters: _Row, name: str) -> list[_Row]:
    return cast(list[_Row], parameters.get(name, []))


@dataclass(frozen=True)
class _Rule:
    variable: str
    producer: str
    kind: str
    literal: str


def _literal(value: JSONValue, kind: JSONValue) -> str:
    if kind == "string" and isinstance(value, str) and value:
        _require(len(value.encode("utf-8")) <= MAX_LITERAL_LENGTH, "LIMIT",
                 "Recorded string exceeds the proposal budget.")
        return value
    if kind == "integer" and isinstance(value, (Decimal, int)) and not isinstance(value, bool):
        number = Decimal(value)
        if number.is_finite() and number == number.to_integral_value():
            if not number:
                return "0"
            _require(number.adjusted() + 2 <= MAX_LITERAL_LENGTH, "LIMIT",
                     "Recorded integer exceeds the proposal budget.")
            return format(number.to_integral_value(), "f")
    raise Har2LoadError("BULK_SOURCE_INVALID", "Expected a matched, nonempty string or integer.", 3)


def _selected(app: Application, scenario: _Row, ids: list[str]) -> _Row:
    # Evaluate only requested checks on the already audited model. Unrelated
    # extractors (including user-authored selectors) cannot contribute evidence here.
    parameters = app._parameters(scenario)
    variables = [v for v in _records(parameters, "variables") if v["id"] in ids]
    ext_ids = {cast(_Row, v["source"]).get("extractor_id") for v in variables}
    extractors = [e for e in _records(parameters, "extractors") if e["id"] in ext_ids]
    _require(len(variables) == len(ids) and None not in ext_ids and all(
        v["value_type"] in ("string", "integer") for v in variables) and all(
        e["cardinality"] in ("exactly_one", "occurrence") for e in extractors),
        "SOURCE_INVALID", "Select declared single-scalar extracted strings or integers.")
    return {"variables": cast(JSONValue, variables), "extractors": cast(JSONValue, extractors),
            "bindings": []}


def _rules(app: Application, snap: WorkspaceSnapshot, capture: Capture, ids: list[str]
           ) -> list[_Rule]:
    selected = _selected(app, snap.scenario, ids)
    scoped = {**snap.scenario, "parameters": selected}
    variables = {v["id"]: v for v in _records(selected, "variables")}
    checks = {c["variable_id"]: c for c in cast(list[_Row],
              app._extraction_checks(scoped, capture)) if c["check_kind"] == "variable"}
    result: list[_Rule] = []
    for identifier in sorted(ids):
        v, c = variables.get(identifier), checks.get(identifier)
        if not v or not c or c["status"] != "matched" or c.get("selection_policy") is not None:
            raise Har2LoadError("BULK_SOURCE_INVALID",
                                "Select a declared variable with one recorded scalar result.", 3)
        producer = cast(str, cast(_Row, c["evidence"])["exchange_id"])
        result.append(_Rule(identifier, producer, cast(str, v["value_type"]),
                            _literal(c["value"], v["value_type"])))
    return result


@dataclass
class _Site:
    entity: str
    variable: str
    location: _Row
    site_id: str
    binding_id: str
    status: str
    reason: str
    timing: str

    def row(self) -> _Row:
        return {"site_id": self.site_id, "exchange_id": self.entity, "variable_id": self.variable,
                "location": self.location, "status": self.status, "reason": self.reason,
                "timing": self.timing}

    def binding(self) -> _Row:
        return {"id": self.binding_id, "variable_id": self.variable, "exchange_id": self.entity,
                "location": self.location}


def _site(scope: str, entity: str, variable: str, location: _Row, reason: str,
          timing: str) -> _Site:
    # Binding identity survives revisions. Review/exclusion identity must not.
    binding_id = "bulk_" + _digest([_VERSION, entity, variable, location])[:48]
    site_id = "site_" + _digest([scope, binding_id, reason])[:48]
    status = ("selected" if reason == "eligible" else
              "unscanned" if reason.startswith("unscanned_") else "unsupported")
    return _Site(entity, variable, location, site_id, binding_id, status, reason, timing)


def _timing(producer: Exchange, consumer: Exchange) -> str:
    if producer.end_time is None or consumer.start_time is None:
        return "unknown"
    return "overlap" if producer.end_time > consumer.start_time else "ordered"


def _scan(views: SourceViews, rules: list[_Rule], scope: str) -> list[_Site]:
    exchanges = views.exchanges
    calls = [len(exchanges) - exchanges[r.producer].index - 1 for r in rules]
    work = len(views.capture.raw_bytes) * len(rules) + sum(
        n * len(r.literal.encode("utf-8")) for n, r in zip(calls, rules, strict=True))
    _require(sum(calls) <= _MAX_SCAN_CALLS and work <= _MAX_SCAN_BYTES, "LIMIT",
             "Proposal scan exceeds its work budget.")
    sites: list[_Site] = []
    for exchange in views.capture.exchanges:
        for rule in rules:
            producer = exchanges[rule.producer]
            if exchange.index <= producer.index:
                continue
            matches = scan_exchange(views, exchange.id, rule.literal, rule.kind)
            _require(len(sites) + len(matches) <= _MAX_ROWS, "LIMIT",
                     "Proposal exceeds its site budget; narrow the rules.")
            timing = _timing(producer, exchange)
            sites.extend(_site(scope, exchange.id, rule.variable, loc, reason, timing)
                         for loc, reason in matches)
    return sites


@dataclass
class _Destination:
    location: _Row
    existing: _Row | None
    sites: list[_Site]

    def mark(self, reason: str) -> None:
        for site in self.sites:
            if site.status == "selected":
                site.status, site.reason = "conflict", reason

    def classify(self) -> None:
        if self.existing is not None:
            for site in self.sites:
                if site.variable == self.existing["variable_id"] and site.status == "selected":
                    site.status, site.reason = "satisfied", "existing_identical"
            self.mark("existing_binding_overlap")
        elif len(self.sites) > 1:
            self.mark("rule_overlap")


def _collide(left: _Destination, right: _Destination) -> None:
    left.mark("existing_binding_overlap" if right.existing else "rule_overlap")
    right.mark("existing_binding_overlap" if left.existing else "rule_overlap")


def _text_overlaps(destinations: list[_Destination]) -> None:
    # In start order only the furthest preceding end is needed: any other earlier
    # intersecting interval already collided with it. Equal starts include empty ranges.
    furthest: _Destination | None = None
    for dest in sorted(destinations, key=lambda d: cast(int, d.location["start"])):
        if furthest:
            start = cast(int, dest.location["start"])
            if start == furthest.location["start"] or start < cast(int, furthest.location["end"]):
                _collide(furthest, dest)
        if (furthest is None
                or cast(int, dest.location["end"]) >= cast(int, furthest.location["end"])):
            furthest = dest


def _json_overlaps(destinations: list[_Destination]) -> None:
    # Bulk sites never descend into strings. Existing inner bindings occupy
    # their entire outer scalar for this scan, not one another's fields.
    by_pointer: dict[str, _Destination] = {}
    for dest in destinations:
        pointer = cast(str, dest.location["pointer"])
        other = by_pointer.setdefault(pointer, dest)
        if other is not dest and ("inner_pointer" not in other.location
                                  or "inner_pointer" not in dest.location):
            _collide(other, dest)
    for pointer, dest in by_pointer.items():
        # RFC 6901 escapes embedded slashes; only literal '/' separates ancestors.
        for i, char in enumerate(pointer):
            if char == "/" and (parent := by_pointer.get(pointer[:i])) is not None:
                _collide(parent, dest)


def _overlaps(destinations: list[_Destination]) -> None:
    by_area: dict[str, list[_Destination]] = defaultdict(list)
    for dest in destinations:
        dest.classify()
        by_area[cast(str, dest.location["area"])].append(dest)
    body = [by_area[a] for a in ("request_text", "request_json", "request_form") if a in by_area]
    if len(body) > 1:
        for group in body:
            for dest in group:
                dest.mark("body_representation_overlap")
    _text_overlaps(by_area["request_text"])
    _json_overlaps(by_area["request_json"])


def _destinations(parameters: _Row, sites: list[_Site]) -> None:
    buckets: dict[str, dict[bytes, _Destination]] = defaultdict(dict)
    occupied = {r["id"]: r for k in ("variables", "extractors", "bindings")
                for r in _records(parameters, k)}
    for binding in _records(parameters, "bindings"):
        loc = cast(_Row, binding["location"])
        buckets[cast(str, binding["exchange_id"])][canonical_bytes(loc)] = (
            _Destination(loc, binding, []))
    for site in sites:
        if site.status != "selected":
            continue
        bucket = buckets[site.entity]
        dest = bucket.setdefault(canonical_bytes(site.location),
                                 _Destination(site.location, None, []))
        existing = occupied.get(site.binding_id)
        if existing and existing is not dest.existing:
            site.status, site.reason = "conflict", "binding_id_collision"
        dest.sites.append(site)
    for bucket in buckets.values():
        _overlaps(list(bucket.values()))


def _exclude(sites: list[_Site], excluded: set[str]) -> None:
    seen: set[str] = set()
    for site in sites:
        _require(site.site_id not in seen, "SITE_AMBIGUOUS", "Duplicate scanner site identity.")
        seen.add(site.site_id)
        if site.site_id in excluded:
            _require(site.status == "selected", "EXCLUSION_INVALID",
                     "Only an eligible site can be excluded.")
            site.status, site.reason = "excluded", "explicit_exclusion"
    _require(excluded <= seen, "EXCLUSION_INVALID", "Unknown or stale exclusion.")


def _change(snap: WorkspaceSnapshot, rules: list[_Rule], sites: list[_Site], model: str,
            pin: str) -> _Row:
    return {"schema_version": "1.0", "change_id": "bulk-" + pin[:48],
            "base_revision": snap.scenario_revision, "base_capture_sha256": snap.capture_sha256,
            "base_model_sha256": model, "author": "har2load-bulk-proposal",
            "rationale": f"Proposed exact-address recorded scalar bindings; preview {pin}.",
            "evidence": [{"exchange_id": entity, "location": "/response"}
                         for entity in sorted({r.producer for r in rules})],
            "operations": [{"op": "upsert_binding", "binding": s.binding()}
                           for s in sites if s.status == "selected"]}


def _blocker(sites: list[_Site], parameters: _Row) -> str | None:
    # A truncated scan may hide a competing text interval for a retained site.
    # Unlike opaque regions, incomplete enumeration cannot be waived.
    if any(s.reason == "unscanned_limit" for s in sites):
        return "BULK_SCAN_LIMIT"
    counts = Counter(s.status for s in sites)
    if counts["conflict"]:
        return "BULK_CONFLICT"
    if not counts["selected"]:
        return "BULK_NO_SELECTION"
    if len(_records(parameters, "bindings")) + counts["selected"] > MAX_BINDINGS:
        return "BULK_BINDING_LIMIT"
    return None


def _counts(sites: list[_Site]) -> _Row:
    counts = Counter(s.status for s in sites)
    timing = Counter(s.timing for s in sites)
    areas: dict[str, Counter[str]] = defaultdict(Counter)
    for s in sites:
        areas[cast(str, s.location["area"])][s.status] += 1
    return {"counts": {k: counts[k] for k in _STATUSES},
            "selected_request_count": len({s.entity for s in sites if s.status == "selected"}),
            "timing_counts": {k: timing[k] for k in ("unknown", "overlap", "ordered")},
            "area_counts": {area: dict(c) for area, c in areas.items()}}


@dataclass
class BindingPreview:
    snap: WorkspaceSnapshot
    sites: list[_Site]
    pin: str
    partial: bool
    blocker: str | None
    change: bytes | None
    rules: tuple[_Rule, ...]

    @property
    def literals(self) -> tuple[str, ...]:
        return tuple(rule.literal for rule in self.rules)

    def publication_blocker(self, allow_partial: bool) -> str | None:
        return self.blocker or ("BULK_PARTIAL_REQUIRED" if self.partial and not allow_partial
                                else None)

    def verified_change(self, allow_partial: bool) -> bytes:
        if blocker := self.publication_blocker(allow_partial):
            raise Har2LoadError(blocker, "No publishable selection; review the preview.", 3)
        assert self.change is not None
        return self.change

    def counts(self) -> _Row:
        return _counts(self.sites)

    def review_rule(self, variable: str) -> _Row:
        rule = next(rule for rule in self.rules if rule.variable == variable)
        sites = [s for s in self.sites if s.variable == variable]
        literals = self.literals
        return {"variable_id": variable, "producer_exchange_id": rule.producer,
                **_counts(sites), "sites": [_review_row(s, literals) for s in sites]}


def _review_scope(snap: WorkspaceSnapshot) -> tuple[str, str]:
    model = _digest(snap.scenario)
    return model, _digest([_VERSION, snap.workspace_id, snap.capture_sha256,
                           snap.scenario_revision, model])


def _build(app: Application, snap: WorkspaceSnapshot, capture: Capture, grouping: Grouping,
           variables: list[str], exclude: list[str], *, report_oversize: bool = False
           ) -> BindingPreview:
    _require(len(capture.raw_bytes) * len(variables) <= _MAX_SCAN_BYTES, "LIMIT",
             "Proposal scan exceeds its work budget.")
    _require(grouping.ordered_exchange_ids == tuple(e.id for e in capture.exchanges),
             "ORDER_CONFLICT", "Historical scenario order differs from HAR order.")
    model, scope = _review_scope(snap)
    rules = _rules(app, snap, capture, variables)
    views = SourceViews(capture, cast(list[JSONValue], snap.scenario["representation_selections"]))
    sites = _scan(views, rules, scope)
    _exclude(sites, set(exclude))
    parameters = app._parameters(snap.scenario)
    _destinations(parameters, sites)
    pin = _digest([scope, cast(JSONValue, sorted(variables)), cast(JSONValue, sorted(exclude)),
                   [s.row() for s in sites]])
    partial = any(s.status in {"unsupported", "unscanned"} for s in sites)
    blocker = _blocker(sites, parameters)
    data = None
    if blocker is None:
        change = _change(snap, rules, sites, model, pin)
        candidate = canonical_bytes(change)
        if report_oversize and len(candidate) > _MAX_CHANGE_BYTES:
            blocker = "BULK_CHANGE_SIZE_LIMIT"
        else:
            _require(len(candidate) <= _MAX_CHANGE_BYTES, "LIMIT",
                     "Changeset exceeds its byte budget.")
            app.editor.apply(snap.scenario, capture, grouping, ChangeSet.parse(change))
            data = candidate
    return BindingPreview(snap, sites, pin, partial, blocker, data, tuple(rules))


def _review_row(site: _Site, literals: tuple[str, ...]) -> _Row:
    row = site.row()
    pointer = site.location.get("pointer")
    if not isinstance(pointer, str):
        return row
    # Only the bounded page is sanitized. Pinning, conflict detection and the
    # private changeset always retain exact RFC 6901 addresses.
    tokens = [p.replace("~1", "/").replace("~0", "~") for p in pointer.split("/")[1:]]
    if any(lit in pointer or any(lit in p for p in tokens) for lit in literals):
        row["location"] = {"area": site.location["area"], "pointer_redacted": True}
    return row


def _response(plan: BindingPreview, offset: int, limit: int, writing: bool) -> _Row:
    rows = [_review_row(s, plan.literals) for s in plan.sites[offset:offset + limit]]
    while True:
        end = offset + len(rows)
        more = end < len(plan.sites)
        result = envelope("bulk.bindings", {
            "proposal_version": _VERSION, "preview_pin": plan.pin, "total": len(plan.sites),
            "rows": cast(JSONValue, rows), **_counts(plan.sites), "partial": plan.partial,
            "blocker": plan.blocker, "change_sha256": (
                sha256(plan.change).hexdigest() if plan.change is not None else None),
            "contains_sensitive_data": True, "write_performed": writing,
            "timing_scope": "recorded_order_not_causality", "workspace_changed": False,
            "target_readiness": "not_evaluated",
        }, workspace_id=plan.snap.workspace_id, scenario_revision=plan.snap.scenario_revision,
            continuation={"offset": end, "limit": limit, "preview_pin": plan.pin} if more else None)
        if len(canonical_bytes(result)) <= _MAX_PAGE_BYTES:
            return result
        _require(len(rows) > 1, "LIMIT", "One preview row exceeds its output budget.")
        rows.pop()


def _arguments(revision: int, variables: list[str], exclude: list[str], offset: int, limit: int,
               preview_pin: str | None, output: Path | None) -> None:
    validate_range(offset, limit, _MAX_PAGE)
    _require(type(revision) is int and revision >= 1, "ARGUMENT_INVALID",
             "Specify an explicit positive revision.")
    _require(1 <= len(variables) <= _MAX_RULES and len(set(variables)) == len(variables),
             "ARGUMENT_INVALID", "Specify one to sixteen distinct variable IDs.")
    _require(len(exclude) <= _MAX_ROWS and len(set(exclude)) == len(exclude),
             "EXCLUSION_INVALID", "Specify distinct exclusion IDs within the site budget.")
    _require(preview_pin is not None or not offset and output is None, "PIN_REQUIRED",
             "Publication and continuation require the matching preview pin.")


def propose(app: Application, workspace: Path, revision: int, variables: list[str], *,
            exclude: list[str], offset: int, limit: int, preview_pin: str | None,
            allow_partial: bool, output: Path | None) -> _Row:
    _arguments(revision, variables, exclude, offset, limit, preview_pin, output)
    plan = _build(app, *app._load(workspace, revision), variables, exclude)
    _require(preview_pin is None or preview_pin == plan.pin, "PIN_MISMATCH",
             "Preview does not match the pinned proposal inputs.")
    result = _response(plan, offset, limit, output is not None)
    if output is not None:
        change = plan.verified_change(allow_partial)
        _require(not inside_input(output.parent, [workspace])
                 and not inside_input(output, [workspace]), "DESTINATION_INVALID",
                 "Choose a new file outside the workspace.")
        publish_new(output, change, prefix="BULK")
    return result


def current_preview(app: Application, workspace: Path, revision: int,
                    exclusions: dict[str, list[str]]) -> BindingPreview:
    """Evaluate the plan once against current HEAD; a site cannot move between rules."""
    snapshot, capture, grouping = app._load(workspace)
    if snapshot.scenario_revision != revision:
        raise Har2LoadError("BULK_PLAN_STALE", "Plan base revision differs from workspace HEAD.", 4)
    excluded = [site for ids in exclusions.values() for site in ids]
    plan = _build(app, snapshot, capture, grouping, list(exclusions), excluded,
                  report_oversize=True)
    owners = {s.site_id: s.variable for s in plan.sites}
    _require(all(owners.get(site) == variable for variable, ids in exclusions.items()
                 for site in ids), "EXCLUSION_INVALID", "Exclusion belongs to a different rule.")
    return plan
