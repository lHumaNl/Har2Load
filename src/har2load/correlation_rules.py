"""Read-only named JSON path-to-path hypotheses, scoped to explicit producer exchanges.

Like the CorrelationRecorder rule pipeline, inspect the request against *previous*
extractions before considering the current response. Unlike that recorder, never
rewrite a sampler, coerce types, mine arbitrary fields, or choose a winning source.
"""

import hashlib
import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import cast

from har2load.binding_locations import SourceViews
from har2load.domain import Capture, Exchange, Grouping, Har2LoadError, JSONValue
from har2load.extraction import parse_json_path
from har2load.media import mime_signature
from har2load.precision import timing_number
from har2load.values import MAX_TEXT_BYTES, check_text, parse_json_text

type Tokens = tuple[str | int, ...]
type Scalar = str | Decimal | bool | None
_MISSING = object()
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_EXCHANGE = re.compile(r"ex_[0-9a-f]{64}_[0-9]{6,12}")
_LIMITS = {
    "file_bytes": 64 * 1024, "rules": 64, "exchanges": 50_000, "metadata_rows": 500_000,
    "body_bytes": MAX_TEXT_BYTES, "scan_bytes": 8 * MAX_TEXT_BYTES, "path_probes": 65_536,
    "candidates": 1000, "links": 4096, "projection_rows": 1024, "projection_rows_total": 65_536,
    "mime_bytes": 4096,
}
_COUNTERS = ("request_views", "response_views", "scan_bytes", "path_probes", "links",
             "projection_rows_total", "out_of_scope", "unrecorded_requests",
             "missing_or_nonscalar", "unresolved_sources", "unavailable",
             "invalid", "conflicts", "limited_views", "truncated")
_LIMITATIONS = ("Only declared JSON paths in named responses and later request bodies are covered.",
                "Alternatives are observed equalities, not proof of origin or proposed edits.")


def _invalid() -> Har2LoadError:
    return Har2LoadError("CORRELATION_RULES_INVALID", "Invalid correlation rules or source IDs.")


def _file_bytes(path: Path) -> bytes:
    def opener(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0))

    try:
        with open(path, "rb", opener=opener) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise _invalid()
            data = stream.read(_LIMITS["file_bytes"] + 1)
    except (ValueError, OSError):
        raise Har2LoadError("CORRELATION_RULES_READ", "Cannot read correlation rules.") from None
    if len(data) > _LIMITS["file_bytes"]:
        raise Har2LoadError("CORRELATION_RULES_LIMIT", "Correlation rules exceed the file limit.")
    return data


@dataclass(frozen=True)
class _Rule:
    id: str
    exchange: str
    source: Tokens
    request: Tokens


def _rule(row: JSONValue) -> _Rule:
    if not isinstance(row, dict) or set(row) != {"id", "source_exchange_id", "source_path",
                                                 "request_path"}:
        raise _invalid()
    if not all(isinstance(v, str) for v in row.values()):
        raise _invalid()
    data = cast(dict[str, str], row)
    if not _ID.fullmatch(data["id"]) or not _EXCHANGE.fullmatch(data["source_exchange_id"]):
        raise _invalid()
    return _Rule(data["id"], data["source_exchange_id"], parse_json_path(data["source_path"]),
                 parse_json_path(data["request_path"]))


def _rules(data: bytes) -> list[_Rule]:
    try:
        doc = parse_json_text(data.decode("utf-8"))
        if not isinstance(doc, dict) or set(doc) != {"schema_version", "rules"}:
            raise _invalid()
        rows = doc["rules"]
        if doc["schema_version"] != "1.0" or not isinstance(rows, list):
            raise _invalid()
        if not 1 <= len(rows) <= _LIMITS["rules"]:
            raise _invalid()
        rules = [_rule(row) for row in rows]
    except (Har2LoadError, UnicodeError):
        raise _invalid() from None
    if (len({r.id for r in rules}) != len(rules)
            or len({(r.exchange, r.source, r.request) for r in rules}) != len(rules)):
        raise _invalid()
    return rules


def _pointer(tokens: Tokens) -> str:
    return "".join("/" + str(t).replace("~", "~0").replace("/", "~1") for t in tokens)


def _scalar(root: JSONValue, tokens: Tokens) -> object:
    for token in tokens:
        if isinstance(token, str) and isinstance(root, dict) and token in root:
            root = root[token]
        elif isinstance(token, int) and isinstance(root, list) and token < len(root):
            root = root[token]
        else:
            return _MISSING
    return _MISSING if isinstance(root, (dict, list)) else root


def _temporal(source: Exchange, target: Exchange) -> str:
    response = source.raw.get("response") if isinstance(source.raw, dict) else None
    status = response.get("status") if isinstance(response, dict) else None
    start, end = timing_number(source.start_time), timing_number(source.end_time)
    target_start = timing_number(target.start_time)
    if (type(status) is not int or not 200 <= status <= 599 or start is None or end is None
            or target_start is None or end < start or target_start < start):
        return "unknown"
    return "available_before_request" if end <= target_start else "overlap"


class _Stop(Exception):
    """Global budget exhausted; retain only complete consumer occurrences."""


@dataclass
class _Scan:
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(_COUNTERS, 0))
    candidates: list[JSONValue] = field(default_factory=list)
    active: dict[Tokens, dict[tuple[type, Scalar], list[tuple[_Rule, Exchange]]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list)))

    def spend(self, name: str, amount: int = 1) -> None:
        if self.counts[name] + amount > _LIMITS[name]:
            raise _Stop
        self.counts[name] += amount

    def error(self, error: Har2LoadError) -> None:
        counter = ("limited_views" if "LIMIT" in error.code else
                   "conflicts" if "CONFLICT" in error.code else "invalid")
        self.counts[counter] += 1

    def project_budget(self, section: dict[str, JSONValue], field_name: str) -> None:
        data = section.get(field_name)
        if not isinstance(data, dict):
            return
        for key in ("mimeType", "encoding", "text", "comment"):
            if isinstance(text := data.get(key), str):
                self.spend("scan_bytes", check_text(text))
        self.rows_budget(data.get("params", []), ("name", "value", "fileName",
                                                  "contentType", "comment"))
        self.rows_budget(section.get("headers", []), ("name",))

    def rows_budget(self, rows: JSONValue, fields: tuple[str, ...]) -> None:
        if not isinstance(rows, list):
            return
        if len(rows) > _LIMITS["projection_rows"]:
            raise Har2LoadError("VIEW_LIMIT", "Body metadata exceeds the projection limit.")
        self.spend("projection_rows_total", len(rows))
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in fields:
                if isinstance(text := row.get(key), str):
                    self.spend("scan_bytes", max(1, check_text(text)))
            name = row.get("name")
            if fields == ("name",) and isinstance(name, str) and name.lower() == "content-type":
                if isinstance(mime := row.get("value"), str):
                    self.spend("scan_bytes", check_text(mime, _LIMITS["mime_bytes"]))

    def check_representation(self, ex: Exchange, side: str, views: SourceViews,
                             section: dict[str, JSONValue], field_name: str) -> None:
        base = f"/{side}/{field_name}"
        choices = [views.selection(ex.id, base + suffix) for suffix in ("/mimeType", "/params")]
        if any(d.location == f"/{side}/headers" and d.code == "HAR_INVALID_FIELD"
               for d in ex.diagnostics):
            raise Har2LoadError("INVALID", "Invalid recorded headers.")
        if any(choices):
            self.project_budget(section, field_name)

    def selected_body(self, ex: Exchange, side: str, views: SourceViews) -> tuple[JSONValue] | None:
        section = ex.raw.get(side) if isinstance(ex.raw, dict) else None
        field_name = "postData" if side == "request" else "content"
        if not isinstance(section, dict):
            raise Har2LoadError("INVALID", "Invalid recorded section.")
        if field_name not in section and side == "request":
            self.counts["unrecorded_requests"] += 1
            return None
        self.check_representation(ex, side, views, section, field_name)
        body = views.body(ex.id, side)
        if body.view_status != "available" or body.text is None:
            self.counts[_view_counter(body.view_status)] += 1
            return None
        return self.parse_body(body.mime_type, body.text)

    def parse_body(self, mime: str | None, text: str) -> tuple[JSONValue] | None:
        if mime is None:
            self.counts["unavailable"] += 1
            return None
        self.spend("scan_bytes", check_text(mime, _LIMITS["mime_bytes"]))
        signature = mime_signature(mime)
        if signature is None:
            raise Har2LoadError("INVALID", "Invalid body media type.")
        if signature[0] != "application/json" and not signature[0].endswith("+json"):
            self.counts["out_of_scope"] += 1
            return None
        if any(k == "charset" and v not in {"utf-8", "utf8"} for k, v in signature[1]):
            self.counts["unavailable"] += 1
            return None
        self.spend("scan_bytes", check_text(text, _LIMITS["body_bytes"]))
        return (parse_json_text(text),)

    def document(self, ex: Exchange, side: str, views: SourceViews) -> tuple[JSONValue] | None:
        self.counts[side + "_views"] += 1
        try:
            return self.selected_body(ex, side, views)
        except Har2LoadError as error:
            self.error(error)
            return None

    def produce(self, ex: Exchange, rules: list[_Rule], views: SourceViews) -> None:
        doc = self.document(ex, "response", views)
        for rule in rules:
            self.spend("path_probes")
            value = _MISSING if doc is None else _scalar(doc[0], rule.source)
            if value is _MISSING:
                self.counts["unresolved_sources"] += 1
                continue
            self.active[rule.request][type(value), cast(Scalar, value)].append((rule, ex))

    def consume(self, ex: Exchange, views: SourceViews) -> None:
        doc = self.document(ex, "request", views)
        if doc is None:
            return
        for path, index in self.active.items():
            self.spend("path_probes")
            value = _scalar(doc[0], path)
            if value is _MISSING:
                self.counts["missing_or_nonscalar"] += 1
                continue
            if sources := index.get((type(value), cast(Scalar, value))):
                self.publish(ex, path, sources)

    def publish(self, ex: Exchange, path: Tokens, sources: list[tuple[_Rule, Exchange]]) -> None:
        if len(self.candidates) >= _LIMITS["candidates"]:
            raise _Stop
        self.spend("links", len(sources))
        alternatives: list[JSONValue] = [
            {"rule_id": rule.id, "exchange_id": producer.id,
             "location": {"area": "response_json", "decoded_body_pointer": _pointer(rule.source)},
             "temporal_status": _temporal(producer, ex)} for rule, producer in sources]
        self.candidates.append({
            "consumer": {"exchange_id": ex.id, "location": {
                "area": "request_json", "pointer": _pointer(path)}},
            "alternatives": alternatives, "ambiguity": len(sources) > 1,
            "actionable": False, "knowledge_status": "heuristic_candidate",
        })

    def coverage(self) -> dict[str, JSONValue]:
        partial = any(self.counts[k] for k in ("unresolved_sources", "unrecorded_requests",
                                               "unavailable", "invalid", "conflicts",
                                               "limited_views", "truncated"))
        return {**self.counts, "status": "partial" if partial else "complete",
                "unknown_remainder": bool(self.counts["truncated"] or self.counts["limited_views"]),
                "scope": "named_response_json_to_later_request_json_v1",
                "limitations": list(_LIMITATIONS), "limits": dict(_LIMITS)}


def _view_counter(status: str) -> str:
    return {"limit_exceeded": "limited_views", "invalid": "invalid"}.get(status, "unavailable")


def _views(capture: Capture, grouping: Grouping, scenario: dict[str, JSONValue]) -> SourceViews:
    selections = scenario.get("representation_selections", [])
    if not isinstance(selections, list):
        raise _invalid()
    if (max(len(capture.exchanges), len(grouping.ordered_exchange_ids)) > _LIMITS["exchanges"]
            or len(capture.diagnostics) + len(selections) > _LIMITS["metadata_rows"]):
        raise _Stop
    views = SourceViews(capture, selections)
    order = grouping.ordered_exchange_ids
    if (len(order) != len(views.exchanges) or len(order) != len(capture.exchanges)
            or set(order) != views.exchanges.keys()):
        raise _invalid()
    return views


def _run(scan: _Scan, capture: Capture, grouping: Grouping, scenario: dict[str, JSONValue],
         rules: list[_Rule]) -> None:
    views = _views(capture, grouping, scenario)
    by_source: dict[str, list[_Rule]] = defaultdict(list)
    for rule in rules:
        if rule.exchange not in views.exchanges:
            raise _invalid()
        by_source[rule.exchange].append(rule)
    for entity in grouping.ordered_exchange_ids:
        ex = views.exchange(entity)
        if scan.active:
            scan.consume(ex, views)
        if entity in by_source:
            scan.produce(ex, by_source[entity], views)


def analyze_rules(capture: Capture, grouping: Grouping, scenario: dict[str, JSONValue],
                  path: Path, *, expected_digest: str | None = None) -> dict[str, JSONValue]:
    """Analyze a validated revision and a local rule file; no writes or runtime operations."""
    data = _file_bytes(path)
    digest = hashlib.sha256(data).hexdigest()
    if expected_digest is not None and digest != expected_digest:
        raise Har2LoadError("RULES_DIGEST_MISMATCH", "Rule file differs from the pinned bytes.", 3)
    rules, scan = _rules(data), _Scan()
    try:
        _run(scan, capture, grouping, scenario, rules)
    except _Stop:
        scan.counts["truncated"] += 1
    return {"rule_count": len(rules), "rules_sha256": digest,
            "candidates": scan.candidates, "coverage": scan.coverage()}
