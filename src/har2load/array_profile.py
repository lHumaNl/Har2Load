"""Private recorded array evidence. No values, inferred joins or model operations."""

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from har2load.application import Application
from har2load.binding_locations import BindingLocations, SourceViews, _form, _pairs
from har2load.bulk_scan import _body_presence, _framing_gap
from har2load.candidates import _key, _temporal
from har2load.domain import Exchange, Har2LoadError, JSONValue
from har2load.full_view import check_file_args, publish_view
from har2load.json_shape import _select, _shape, _validate
from har2load.materialization import MAX_FIELDS, _Request
from har2load.parameters import MAX_LOCATION_LENGTH
from har2load.presentation import envelope
from har2load.serialization import canonical_bytes
from har2load.values import MAX_TEXT_BYTES, check_text, parse_json_text
from har2load.workspace import PRIVACY_WARNING

type _Row = dict[str, JSONValue]
type _Key = tuple[str, object]
_OPERATION = "inspect-array"
_MAX_ROWS = 20_000
_MAX_FIELDS = 512
_MAX_CELLS = 250_000  # Includes missing cells: bound sparse arrays before expansion.
_MAX_GROUPS = 50_000
_MAX_REQUESTS = 10_000
_MAX_NODES = 100_000
_MAX_MATCHES = 20_000
_MAX_SCAN_BYTES = 16 * MAX_TEXT_BYTES
_MAX_MATCH_BYTES = 8 * MAX_TEXT_BYTES
_PREVIEW_BYTES = 48 * 1024
_PREVIEW_INDICES = 20
_FORM_MEDIA = "application/x-www-form-urlencoded"
_LIMITATIONS = [
    "Immediate object fields only; a null key denotes a non-object row itself.",
    "Recorded required means present in every row, including null; not a live schema.",
    "Typed scalar equality includes null. Containers are counted, not compared.",
    "Later final HAR indices only; equality and order do not prove causality or availability.",
    "Selected JSON leaves and query/form string values only; no embedded JSON decoding.",
    "In the full file, join matches to all fields' scalar_groups by document-local group_id.",
    "Matches include ambiguous sources. No automatic inference, binding or replay.",
    "Partial request coverage cannot establish absence of other matches.",
]


@dataclass(eq=False)
class _Group:
    """Local identity shared by equal cells; never expand sources x request positions."""

    identifier: int
    kind: str
    sources: int = 0
    hits: int = 0

    def evidence(self, indices: list[int]) -> _Row:
        return {"group_id": self.identifier, "type": self.kind, "row_indices": list(indices),
                "match_count": self.hits, "source_count": self.sources}


@dataclass
class _Column:
    key: str | None
    present: set[int] = field(default_factory=set)
    nulls: list[int] = field(default_factory=list)
    types: Counter[str] = field(default_factory=Counter)
    groups: dict[_Group, list[int]] = field(default_factory=dict)

    def add(self, index: int, value: JSONValue, groups: dict[_Key, _Group]) -> None:
        self.present.add(index)
        self.types[cast(str, _shape(value)["type"])] += 1
        if isinstance(value, (list, dict)):
            return
        if value is None:
            self.nulls.append(index)
        key = _key(value)
        group = groups.setdefault(key, _Group(len(groups), key[0]))
        group.sources += 1
        self.groups.setdefault(group, []).append(index)

    def summary(self, count: int) -> _Row:
        scalars = sum(map(len, self.groups.values()))
        ambiguous = sum(len(rows) for g, rows in self.groups.items() if g.hits and g.sources > 1)
        return {
            "key": self.key, "types": dict(self.types), "present_count": len(self.present),
            "recorded_presence": "required" if len(self.present) == count else "optional",
            "scalar_count": scalars, "distinct_scalar_count": len(self.groups),
            "duplicate_scalar_count": scalars - len(self.groups),
            "match_count": sum(group.hits for group in self.groups),
            "ambiguous_matched_row_count": ambiguous,
        }

    def describe(self, count: int, full: bool) -> _Row:
        missing = [i for i in range(count) if i not in self.present]
        matched = sorted(i for group, rows in self.groups.items() if group.hits for i in rows)
        row = self.summary(count)
        indices = {"missing": missing, "null": self.nulls, "matched_row": matched}
        limit = count if full else _PREVIEW_INDICES
        for name, items in indices.items():
            row[name + "_count"] = len(items)
            row[name + "_indices"] = list(items[:limit])
        row["indices_truncated"] = any(len(items) > limit for items in indices.values())
        if full:
            row["scalar_groups"] = [g.evidence(rows) for g, rows in self.groups.items()]
        return row


def _check_size(condition: bool) -> None:
    if not condition:
        raise Har2LoadError("ARRAY_PROFILE_LIMIT", "Array exceeds exact profiling limits.", 3)


def _columns(rows: list[JSONValue], groups: dict[_Key, _Group]) -> list[_Column]:
    _check_size(len(rows) <= _MAX_ROWS)
    columns: dict[str | None, _Column] = {}
    for index, row in enumerate(rows):
        items = row.items() if isinstance(row, dict) else [(None, row)]
        for key, value in items:
            if key not in columns:
                columns[key] = _Column(key)
                _check_size(len(columns) <= _MAX_FIELDS and len(columns) * len(rows) <= _MAX_CELLS)
            columns[key].add(index, value, groups)
            _check_size(len(groups) <= _MAX_GROUPS)
    return list(columns.values())


def _fields(columns: list[_Column], count: int, full: bool) -> list[JSONValue]:
    fields: list[JSONValue] = []
    remaining = _PREVIEW_BYTES
    for column in columns:
        row = column.describe(count, full)
        if not full:
            remaining -= len(canonical_bytes(row)) + 1
            if remaining < 0:
                break
        fields.append(row)
    return fields


class _Stop(Exception):
    """Stop the request scan at an explicit global budget, preserving its prefix."""


@dataclass
class _Scan:
    source: Exchange
    groups: dict[_Key, _Group] = field(default_factory=dict)
    matches: list[JSONValue] = field(default_factory=list)
    skipped: list[JSONValue] = field(default_factory=list)
    compared: Counter[str] = field(default_factory=Counter)
    reasons: Counter[str] = field(default_factory=Counter)
    started: int = 0
    nodes: int = 0
    scan_bytes: int = 0
    match_bytes: int = 0
    stopped: str | None = None

    def skip(self, exchange: Exchange, area: str, reason: str) -> None:
        self.reasons[reason] += 1
        self.skipped.append({"index": exchange.index, "area": area, "reason": reason})

    def visit(self) -> None:
        if self.nodes >= _MAX_NODES:
            raise _Stop("node_limit")
        self.nodes += 1

    def spend(self, text: str) -> None:
        self.scan_bytes += check_text(text)
        if self.scan_bytes > _MAX_SCAN_BYTES:
            raise _Stop("text_limit")

    def compare(self, exchange: Exchange, value: JSONValue, area: str,
                **address: JSONValue) -> None:
        group = self.groups.get(_key(value))
        if group is not None:
            match: _Row = {"index": exchange.index, "exchange_id": exchange.id,
                           "location": {"area": area, **address}, "group_id": group.identifier,
                           "ambiguous": group.sources > 1, "source_count": group.sources,
                           "temporal_status": _temporal(self.source, exchange)}
            self.match_bytes += len(canonical_bytes(match))
            if len(self.matches) >= _MAX_MATCHES or self.match_bytes > _MAX_MATCH_BYTES:
                raise _Stop("match_limit")
            group.hits += 1
            self.matches.append(match)
        self.compared[area] += 1

    def walk(self, exchange: Exchange, value: JSONValue, pointer: str) -> None:
        self.visit()
        if not isinstance(value, (list, dict)):
            self.compare(exchange, value, "request_json", pointer=pointer)
            return
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, child in items:
            path = pointer + "/" + str(key).replace("~", "~0").replace("/", "~1")
            if len(path) > MAX_LOCATION_LENGTH:
                self.visit()
                self.skip(exchange, "request_json", "LOCATION_TOO_LONG")
                continue
            self.walk(exchange, child, path)

    def parameters(self, exchange: Exchange, area: str, pairs: list[tuple[str, str]]) -> None:
        for index, (_, value) in enumerate(pairs):
            self.visit()
            self.compare(exchange, value, area, index=index)

    def query(self, request: _Request) -> None:
        choice = request.views.selection(request.exchange.id, "/request/queryString")
        if choice and choice["representation"] == "queryString":
            selected = request.request.get("queryString")
            if isinstance(selected, list) and len(selected) > MAX_FIELDS:
                raise Har2LoadError("QUERY_LIMIT", "Too many selected query fields.")
            pairs = _pairs(selected)
            for name, value in pairs:
                self.spend(name)
                self.spend(value)
        else:
            query = urlsplit(BindingLocations._url(request.request)).query
            self.spend(query)
            pairs = _encoded(query)
        self.parameters(request.exchange, "request_query", pairs)

    def selected_body(self, exchange: Exchange, media: str, text: str) -> None:
        self.spend(text)
        if media == _FORM_MEDIA:
            self.parameters(exchange, "request_form", _encoded(text))
        elif media == "application/json" or media.endswith("+json"):
            self.walk(exchange, parse_json_text(text), "")
        else:
            self.skip(exchange, "request_body", "UNSUPPORTED_MEDIA")

    def body(self, request: _Request) -> None:
        exchange = request.exchange
        presence = _body_presence(request)
        if presence == "absent":
            return
        if presence != "present":
            self.skip(exchange, "request_body", presence)
            return
        body = request.views.body(exchange.id, "request")
        if body.view_status != "available" or body.text is None:
            self.skip(exchange, "request_body", "BODY_" + body.view_status.upper())
        elif not body.text and (gap := _framing_gap(request.request)):
            self.skip(exchange, "request_body", gap)
        else:
            self.selected_body(exchange, request.views.media(exchange.id), body.text)

    def run(self, views: SourceViews) -> None:
        for exchange in views.capture.exchanges:
            if exchange.index <= self.source.index:
                continue
            if self.started >= _MAX_REQUESTS:
                self.stopped = "request_limit"
                return
            self.started += 1
            for area, inspect in (("request_query", self.query), ("request_body", self.body)):
                try:
                    inspect(_Request(views, exchange, [], {}, []))
                except Har2LoadError as error:
                    self.skip(exchange, area, error.code)
                except _Stop as stop:
                    self.stopped = str(stop)
                    self.skip(exchange, area, self.stopped)
                    return

    def coverage(self, total: int) -> _Row:
        return {
            "status": "partial" if self.skipped or self.stopped else "complete",
            "areas": ["request_query", "request_json", "request_form"],
            "later_requests": total, "requests_started": self.started,
            "compared": dict(self.compared), "skipped_count": len(self.skipped),
            "skip_reasons": dict(self.reasons), "stop_reason": self.stopped,
            "unknown_remainder": self.stopped is not None,
            "match_count": len(self.matches),
            "ambiguous_match_count": sum(g.hits for g in self.groups.values() if g.sources > 1),
        }


def _encoded(text: str) -> list[tuple[str, str]]:
    if text.count("&") >= MAX_FIELDS:
        raise Har2LoadError("PARAMETER_LIMIT", "Too many encoded fields.")
    return _form(text)


def _limits() -> _Row:
    return {
        "rows": _MAX_ROWS, "fields": _MAX_FIELDS, "cells": _MAX_CELLS,
        "scalar_groups": _MAX_GROUPS, "requests": _MAX_REQUESTS, "nodes": _MAX_NODES,
        "matches": _MAX_MATCHES, "scan_bytes": _MAX_SCAN_BYTES, "match_bytes": _MAX_MATCH_BYTES,
        "parameter_fields": MAX_FIELDS, "pointer_characters": MAX_LOCATION_LENGTH,
        "preview_field_bytes": _PREVIEW_BYTES, "preview_indices": _PREVIEW_INDICES,
    }


def _response(views: SourceViews, index: int, pointer: str) -> tuple[Exchange, list[JSONValue]]:
    exchanges = views.capture.exchanges
    if type(index) is not int or not 0 <= index < len(exchanges):
        raise Har2LoadError("EXCHANGE_NOT_FOUND", "Specify a valid final HAR entry index.")
    source = exchanges[index]
    rows = _select(views.body(source.id, "response"), pointer, False)
    if not isinstance(rows, list):
        raise Har2LoadError("JSON_ARRAY_REQUIRED", "Select an array in the response.")
    return source, rows


def _profile(views: SourceViews, index: int, pointer: str, full: bool) -> tuple[_Row, _Row]:
    source, rows = _response(views, index, pointer)
    scan = _Scan(source)
    columns = _columns(rows, scan.groups)
    scan.run(views)
    fields = _fields(columns, len(rows), full)
    summary: _Row = {"index": index, "row_count": len(rows), "field_count": len(columns),
                     "coverage": scan.coverage(len(views.capture.exchanges) - index - 1)}
    data: _Row = {**summary, "exchange_id": source.id, "pointer": pointer, "fields": fields,
                  "fields_omitted": len(columns) - len(fields), "limitations": list(_LIMITATIONS),
                  "contains_sensitive_data": True, "redaction": "off",
                  "privacy_warning": PRIVACY_WARNING, "limits": _limits()}
    if full:
        data.update(matches=scan.matches, skipped=scan.skipped)
    return data, summary


def profile_array(app: Application, workspace: Path, revision: int, index: int, pointer: str,
                  *, output: Path | None = None) -> dict[str, JSONValue]:
    """Profile one pinned response and index later request equalities in final HAR order."""
    check_file_args(output, revision, 0)
    _validate(revision, "response", pointer, False)
    snapshot, capture, _ = app._load(workspace, revision)
    selections = cast(list[JSONValue], snapshot.scenario.get("representation_selections", []))
    data, summary = _profile(SourceViews(capture, selections), index, pointer, output is not None)
    if output is not None:
        return publish_view(_OPERATION, workspace, snapshot, output, data, summary)
    data["capture_sha256"] = snapshot.capture_sha256
    result = envelope(_OPERATION, data, workspace_id=snapshot.workspace_id,
                      scenario_revision=snapshot.scenario_revision)
    result["truncated"] = bool(data["fields_omitted"]) or any(
        field["indices_truncated"] for field in cast(list[_Row], data["fields"]))
    return result
