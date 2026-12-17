"""Read-only hypotheses about adjacent repeated request cycles, not replay instructions."""

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import cast

from har2load.application import Application
from har2load.binding_locations import SourceViews
from har2load.domain import Body, Capture, Exchange, Har2LoadError, JSONValue
from har2load.full_view import publish_view
from har2load.polling import DEFAULT_ATTEMPTS, MAX_DELAY_MS, MAX_WIDTH, recorded_status
from har2load.presentation import envelope
from har2load.values import check_text, parse_json_text

type Row = dict[str, JSONValue]
type Pairs = tuple[tuple[str, str], ...]
type Signature = tuple[str, str, Pairs | None, Pairs, str | None, str | None]

_OP = "suggest.polling"
_PREVIEW = 20
_MAX_EXCHANGES = 1000
_MAX_CANDIDATES = 128
_MAX_COMPARISONS = 100_000
_MAX_BYTES = 16 * 1024 * 1024
_MAX_PAIRS = 256
_MAX_FIELDS = 64
_IGNORE = {"connection", "content-length", "cookie"}
_PARENTS = {"data", "result", "task", "job", "operation", "progress"}
_FIELDS = {"status", "state", "result", "phase", "ready", "done", "success", "completed",
           "finished", "isDone", "isReady", "isComplete", "isCompleted", "isFinished"}
_STATES = {"ok", "success", "successful", "succeeded", "done", "ready", "complete",
           "completed", "finished"}


class _Limit(Exception):
    pass


@dataclass
class _Budget:
    compared: int = 0
    size: int = 0
    skipped: Counter[str] = field(default_factory=Counter)

    def compare(self) -> None:
        self.compared += 1
        if self.compared > _MAX_COMPARISONS:
            raise _Limit

    def text(self, value: JSONValue) -> str:
        if not isinstance(value, str):
            raise Har2LoadError("POLL_REQUEST_INVALID", "Expected recorded text.", 3)
        self.size += check_text(value)
        if self.size > _MAX_BYTES:
            raise _Limit
        return value


def _pairs(value: JSONValue, budget: _Budget) -> Pairs:
    if not isinstance(value, list) or len(value) > _MAX_PAIRS:
        raise Har2LoadError("POLL_PAIRS_UNAVAILABLE", "Expected bounded name/value pairs.", 3)
    pairs = []
    for pair in value:
        if not isinstance(pair, dict):
            raise Har2LoadError("POLL_REQUEST_INVALID", "Invalid name/value pair.", 3)
        pairs.append((budget.text(pair.get("name")), budget.text(pair.get("value"))))
    return tuple(pairs)


def _selected(views: SourceViews, entry: Exchange, side: str, budget: _Budget) -> Body:
    # Explicit selections can cause SourceViews to re-import a projected body.
    # Bound that work before decoding, separately from the resulting text.
    key = "postData" if side == "request" else "content"
    parent = f"/{side}/{key}"
    choice = views.selection(entry.id, parent + "/params")
    mime = views.selection(entry.id, parent + "/mimeType")
    if choice or mime:
        section = entry.raw.get(side) if isinstance(entry.raw, dict) else None
        data = section.get(key) if isinstance(section, dict) else None
        if isinstance(data, dict):
            use_params = choice and choice["representation"] == "params"
            if not use_params and "text" in data:
                budget.text(data["text"])
            if (not choice or use_params) and "params" in data:
                _pairs(data["params"], budget)
    return views.body(entry.id, side)


def _body(views: SourceViews, entry: Exchange, req: Row, headers: Pairs,
          budget: _Budget) -> tuple[str | None, str | None]:
    if "postData" not in req:
        size = req.get("bodySize", -1)
        unknown = size != 0 and req["method"] in ("POST", "PUT", "PATCH")
        if type(size) is not int or size not in (-1, 0) or unknown or any(
                k == "transfer-encoding" or k == "content-length" and v != "0"
                for k, v in headers):
            raise Har2LoadError("POLL_BODY_UNAVAILABLE", "Missing request body.", 3)
        return None, None
    body = _selected(views, entry, "request", budget)
    if body.view_status != "available" or body.text is None:
        raise Har2LoadError("POLL_BODY_UNAVAILABLE", "Unsupported request body.", 3)
    return budget.text(body.mime_type or ""), budget.text(body.text)


def _signature(views: SourceViews, entry: Exchange, budget: _Budget) -> Signature:
    req = entry.raw.get("request") if isinstance(entry.raw, dict) else None
    if not isinstance(req, dict) or any(d.location == "/request/url" for d in entry.diagnostics):
        raise Har2LoadError("POLL_REQUEST_INVALID", "Invalid recorded request.", 3)
    method, url = budget.text(req.get("method")), budget.text(req.get("url"))
    if not method or not url:
        raise Har2LoadError("POLL_REQUEST_INVALID", "Missing method or URL.", 3)
    selection = views.selection(entry.id, "/request/queryString")
    query = None
    if selection and selection["representation"] == "queryString":
        query = _pairs(req.get("queryString"), budget)
        url = url.partition("?")[0]
    url = url.partition("#")[0]
    headers = tuple((k.lower(), v) for k, v in _pairs(req.get("headers", []), budget))
    # Header order across names is irrelevant; retain order within each repeated name.
    kept = tuple(sorted((p for p in headers if p[0] not in _IGNORE), key=lambda p: p[0]))
    mime, text = _body(views, entry, req, headers, budget)
    return method, url, query, kept, mime, text


@dataclass
class _Search:
    views: SourceViews
    first: int
    budget: _Budget = field(default_factory=_Budget)
    cache: dict[int, int | None] = field(default_factory=dict)
    signatures: dict[Signature, int] = field(default_factory=dict)

    def request(self, index: int) -> int | None:
        if index - self.first >= _MAX_EXCHANGES:
            raise _Limit
        if index not in self.cache:
            try:
                key = _signature(self.views, self.views.capture.exchanges[index], self.budget)
                # Intern exact tuples once; rejected widths compare only small integers.
                self.cache[index] = self.signatures.setdefault(key, len(self.signatures))
            except Har2LoadError as exc:
                self.budget.skipped[exc.code] += 1
                self.cache[index] = None
        return self.cache[index]

    def run(self, start: int, width: int) -> int:
        stop = len(self.views.capture.exchanges)
        length = width
        while start + length < stop:
            self.budget.compare()
            expected = self.request(start + length % width)
            if expected is None or expected != self.request(start + length):
                break
            length += 1
        return length - length % width

    def longest(self, start: int) -> range | None:
        # Prefer the smallest period on ties. A short repeat inside a larger cycle
        # (A A B A A B) must not preempt the complete repeated sequence.
        remaining = len(self.views.capture.exchanges) - start
        best = None
        length = 0
        for width in range(1, min(MAX_WIDTH, remaining // 2) + 1):
            size = self.run(start, width)
            if size > width and size > length:
                length = size
                best = range(start, start + size, width)
        return best


def _scalars(value: JSONValue, prefix: str = "$") -> Row:
    fields: Row = {}
    if not isinstance(value, dict):
        return fields
    if len(value) > _MAX_FIELDS:
        raise Har2LoadError("POLL_FIELD_LIMIT", "Too many response fields.", 3)
    for name, child in value.items():
        if not name.isascii() or not name.isidentifier():
            continue
        path = f"{prefix}.{name}"
        if prefix == "$" and name in _PARENTS and isinstance(child, dict):
            fields.update(_scalars(child, path))
        elif not isinstance(child, (list, dict)):
            fields[path] = child
    if len(fields) > _MAX_FIELDS:
        raise Har2LoadError("POLL_FIELD_LIMIT", "Too many response fields.", 3)
    return fields


def _response(search: _Search, entry: Exchange) -> Row | None:
    try:
        body = _selected(search.views, entry, "response", search.budget)
        if body.view_status != "available" or not body.text:
            return None
        text = search.budget.text(body.text)
        if not text.lstrip().startswith(("{", '"', "null", "true", "false")):
            return None
        value = parse_json_text(text)
        return _scalars(value) if isinstance(value, dict) else {"$": value}
    except Har2LoadError as exc:
        search.budget.skipped[exc.code] += 1
        return None


def _safe(path: str, value: JSONValue) -> bool:
    # Never echo arbitrary identifiers, keys, strings or numeric JSON values.
    if path != "$" and path.rsplit(".", 1)[-1] not in _FIELDS:
        return False
    return isinstance(value, bool) or (
        isinstance(value, str) and value.isascii() and value.lower() in _STATES)


def _changes(search: _Search, entries: list[Exchange]) -> tuple[Row, bool]:
    # Only the last request in an attempt can supply the condition. Keep fields
    # present throughout and different on the final attempt from *every* prior one.
    final = _response(search, entries[-1])
    if final is None:
        return {}, False
    for entry in entries[:-1]:
        previous = _response(search, entry)
        if previous is None:
            return {}, False
        for key in list(final):
            search.budget.compare()
            if key not in previous or (type(previous[key]) is type(final[key])
                                       and previous[key] == final[key]):
                del final[key]
    return final, True


def _terminal(search: _Search, entries: list[Exchange]) -> tuple[Row, Row | None]:
    codes = [recorded_status(entry) for entry in entries]
    changed = None not in codes and codes[-1] not in codes[:-1]
    fields, available = _changes(search, entries)
    safe = [(key, value) for key, value in fields.items() if _safe(key, value)]
    evidence: Row = {"response_code_changed": changed, "json_available": available,
                     "changed_scalar_count": len(fields), "safe_state_count": len(safe)}
    if any(code is None or not 200 <= code < 400 for code in codes):
        return evidence, None
    if len(safe) == 1:
        path, value = safe[0]
        return evidence, {"source": "response_json", "path": path,
                          "operator": "equals", "value": value}
    if changed:
        return evidence, {"source": "response_code", "operator": "equals", "value": codes[-1]}
    return evidence, None


def _gap(capture: Capture, index: int) -> int | None:
    end = capture.exchanges[index - 1].end_time
    start = capture.exchanges[index].start_time
    if end is None or start is None:
        return None
    return round((Decimal(str(start)) - Decimal(str(end))) * 1000)


def _timing(capture: Capture, cycle: range) -> tuple[Row, int | None]:
    gaps = [_gap(capture, i) for i in cycle]
    positive = sorted(g for g in gaps if g is not None and 0 < g <= MAX_DELAY_MS)
    missing = gaps.count(None)
    evidence: Row = {"positive_gaps": len(positive), "missing_gaps": missing,
                     "unusable_gaps": len(gaps) - missing - len(positive)}
    if not positive:
        return evidence, None
    middle = len(positive) // 2
    return evidence, (positive[middle] + positive[(len(positive) - 1) // 2]) // 2


def _uncertainty(cycle: range, timing: Row, until: Row | None) -> list[JSONValue]:
    uncertainty: list[JSONValue] = ["possible_periodic_background", "manual_review_required"]
    if timing["missing_gaps"]:
        uncertainty.append("missing_timing")
    if not timing["positive_gaps"] or timing["unusable_gaps"]:
        uncertainty.append("check_delay")
    if until is None:
        uncertainty.append("choose_terminal_condition")
    if len(cycle) > DEFAULT_ATTEMPTS:
        uncertainty.append("check_max_attempts")
    return uncertainty


def _candidate(search: _Search, cycle: range) -> Row:
    capture = search.views.capture
    entries = [capture.exchanges[i + cycle.step - 1] for i in cycle]
    terminal, until = _terminal(search, entries)
    codes = [recorded_status(e) for e in entries]
    span = capture.exchanges[cycle.start - 1:cycle.stop]
    terminal["http_span_ok"] = all(200 <= (recorded_status(e) or 0) < 400 for e in span)
    if not terminal["http_span_ok"]:
        until = None
    timing, delay = _timing(capture, cycle)
    name = f"poll{cycle.start}"
    shape: Row = {"start": cycle.start, "end": cycle.stop - 1,
                  "requests_per_attempt": cycle.step, "delay_ms": delay}
    hypothesis: Row = {**shape, "name": name,
                       "max_attempts": DEFAULT_ATTEMPTS, "until": until}
    uncertainty = _uncertainty(cycle, timing, until)
    if any(code is not None and 400 <= code < 500 for code in codes):
        uncertainty.append("confirm_http_codes")
    return {**shape, "attempts": len(cycle), "evidence": {**terminal, **timing},
            "decision_http_codes": list(codes), "uncertainty": uncertainty,
            "hypothesis": hypothesis}


def _scan(search: _Search, targeted: bool) -> tuple[list[Row], bool]:
    candidates: list[Row] = []
    start = search.first
    try:
        while start + 1 < len(search.views.capture.exchanges):
            cycle = search.longest(start)
            if cycle:
                if len(candidates) >= _MAX_CANDIDATES:
                    raise _Limit
                candidates.append(_candidate(search, cycle))
            if targeted:
                break
            start = cycle.stop if cycle else start + 1
    except _Limit:
        return candidates, True
    return candidates, False


def _summary(search: _Search, candidates: list[Row], limited: bool) -> Row:
    preview: list[JSONValue] = [{k: v for k, v in row.items()
                                 if k not in ("hypothesis", "decision_http_codes")}
                                for row in candidates[:_PREVIEW]]
    limits: Row = {"exchanges": _MAX_EXCHANGES, "comparisons": _MAX_COMPARISONS,
                   "text_bytes": _MAX_BYTES, "candidates": _MAX_CANDIDATES,
                   "requests_per_attempt": MAX_WIDTH, "pairs": _MAX_PAIRS,
                   "scalar_fields": _MAX_FIELDS, "delay_ms": MAX_DELAY_MS}
    skipped = search.budget.skipped
    return {"candidate_count": len(candidates), "preview": preview,
            "preview_truncated": len(preview) < len(candidates), "skipped": dict(skipped),
            "partial": limited or bool(skipped), "limit_reached": limited, "limits": limits,
            "scope": "adjacent_polling_hypotheses", "index_base": 0,
            "workspace_changed": False, "execution": "not_run"}


def suggest_polling(app: Application, workspace: Path, revision: int, *, index: int | None = None,
                    output: Path | None = None) -> Row:
    if type(revision) is not int or revision < 1:
        raise Har2LoadError("REVISION_REQUIRED", "Specify a positive pinned revision.")
    snapshot, capture, grouping = app._load(workspace, revision)
    if index is not None and (type(index) is not int or not 0 < index < len(capture.exchanges)):
        raise Har2LoadError("EXCHANGE_NOT_FOUND", "Select a poll start after its anchor.")
    if grouping.ordered_exchange_ids != tuple(e.id for e in capture.exchanges):
        raise Har2LoadError("POLL_ORDER", "Reimport in HAR order before poll discovery.", 3)
    selections = cast(list[JSONValue], snapshot.scenario.get("representation_selections", []))
    search = _Search(SourceViews(capture, selections), index or 1)
    candidates, limited = _scan(search, index is not None)
    summary = _summary(search, candidates, limited)
    if output is not None:
        return publish_view(_OP, workspace, snapshot, output,
                            {**summary, "candidates": cast(JSONValue, candidates)}, summary)
    return envelope(_OP, {**summary, "write_performed": False},
                    workspace_id=snapshot.workspace_id, scenario_revision=revision)
