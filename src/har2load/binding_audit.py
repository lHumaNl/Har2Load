"""Compare declared request slots to recorded responses, never to runtime inputs."""

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit

from har2load.application import Application
from har2load.binding_locations import (
    BindingLocations,
    JsonTargets,
    SourceViews,
    _form,
    _object,
    _pairs,
)
from har2load.change_diagnostics import public_record_id
from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.full_view import check_file_args, publish_view
from har2load.presentation import envelope, validate_range
from har2load.serialization import canonical_bytes
from har2load.values import matches_type

type _Row = dict[str, JSONValue]
type _Reader = Callable[[_Row], JSONValue]
_MAX_PAGE = 50
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_STATUSES = ("equal", "different", "unverified")
_TIMINGS = ("ordered", "overlap", "unknown", "not_applicable")


def _timing(views: SourceViews, producer: str | None, consumer: str) -> str:
    if producer is None:
        return "not_applicable"
    end = views.exchange(producer).end_time
    start = views.exchange(consumer).start_time
    if end is None or start is None:
        return "unknown"
    return "overlap" if end > start else "ordered"


def _indexed(views: SourceViews, entity: str, area: str) -> list[str]:
    request = _object(_object(views.exchange(entity).raw).get("request"))
    if area == "request_header":
        return [value for _, value in _pairs(request.get("headers"))]
    if area == "request_query":
        choice = views.selection(entity, "/request/queryString")
        # HAR array values are already decoded; only raw URL fields use form decoding.
        if choice and choice["representation"] == "queryString":
            return [value for _, value in _pairs(request.get("queryString"))]
        return [value for _, value in _form(urlsplit(BindingLocations._url(request)).query)]
    if area == "request_path":
        path = urlsplit(BindingLocations._url(request)).path
        return path.removeprefix("/").split("/") if path else []
    raise Har2LoadError("BINDING_TARGET_INVALID", "Unsupported binding area.", 3)


def _reader(views: SourceViews, entity: str, area: str) -> _Reader:
    """_load already validated media, indices, spans and pointer types on these views."""
    if area == "request_json":
        return JsonTargets(views, entity).resolve
    if area in ("request_text", "request_form"):
        text = views.body(entity, "request").text
        if text is None:
            raise Har2LoadError("BINDING_TARGET_INVALID", "Request body unavailable.", 3)
        if area == "request_text":
            return lambda loc: text[cast(int, loc["start"]):cast(int, loc["end"])]
        values = [value for _, value in _form(text)]
    else:
        values = _indexed(views, entity, area)
    return lambda loc: values[BindingLocations._index(loc, len(values))]


def _reason(source: _Row, check: _Row | None) -> str | None:
    if source["kind"] != "extracted":
        return "not_extracted"
    if check is None or "value" not in check:
        return "missing_check"
    if check.get("selection_policy") is not None:
        return cast(str, check["selection_policy"])
    if check["status"] != "matched":
        return "extraction_not_matched"
    return None


def _row(index: int, binding: _Row, variable: _Row, check: _Row | None, views: SourceViews) -> _Row:
    source = cast(_Row, variable["source"])
    producer = (cast(str, cast(_Row, variable["initialize"])["exchange_id"])
                if source["kind"] == "extracted" else None)
    consumer = cast(str, binding["exchange_id"])
    return {
        "binding_index": index, "binding_id": public_record_id("binding", binding["id"]),
        "variable_id": public_record_id("variable", variable["id"]),
        "extractor_id": public_record_id("extractor", source.get("extractor_id")),
        "source_kind": source["kind"], "value_type": variable["value_type"],
        "producer_exchange_id": producer, "consumer_exchange_id": consumer,
        "area": cast(_Row, binding["location"])["area"],
        "timing": _timing(views, producer, consumer),
        "extraction_status": check["status"] if check else None,
        "status": "unverified", "reason": _reason(source, check),
    }


def _compare(row: _Row, actual: JSONValue, expected: JSONValue) -> None:
    if row["area"] == "request_path":
        segment = cast(str, actual)
        if _BAD_ESCAPE.search(segment):
            row["reason"] = "invalid_encoding"
            return
        try:
            actual = unquote(segment, errors="strict")
        except UnicodeError:
            row["reason"] = "invalid_encoding"
            return
    if row["area"] == "request_json" and not matches_type(actual, cast(str, row["value_type"])):
        row["reason"] = "incompatible_type"
        return
    row["status"] = "equal" if actual == expected else "different"


def _expected(area: str, identifier: str, value: JSONValue,
              scalar_text: dict[str, str]) -> JSONValue:
    if area == "request_json" or isinstance(value, str):
        return value
    # Use the model's scalar spelling, not Python's True/False or float rounding.
    if identifier not in scalar_text:
        scalar_text[identifier] = canonical_bytes(value).decode("utf-8")
    return scalar_text[identifier]


def _compare_groups(views: SourceViews, rows: list[_Row], bindings: list[_Row],
                    checks: dict[str, _Row]) -> None:
    groups: dict[tuple[str, str], list[tuple[_Row, _Row, JSONValue]]] = defaultdict(list)
    scalar_text: dict[str, str] = {}
    for row, binding in zip(rows, bindings, strict=True):
        if row["reason"] is not None:
            continue
        key, area = cast(str, binding["variable_id"]), cast(str, row["area"])
        expected = _expected(area, key, checks[key]["value"], scalar_text)
        group = groups[cast(str, binding["exchange_id"]), area]
        group.append((row, cast(_Row, binding["location"]), expected))
    # Parse each selected projection once, irrespective of binding order or page size.
    for group_key, items in groups.items():
        read = _reader(views, *group_key)
        for row, location, expected in items:
            _compare(row, read(location), expected)


def _rows(app: Application, scenario: _Row, capture: Capture) -> list[_Row]:
    selections = cast(list[JSONValue], scenario.get("representation_selections", []))
    views = SourceViews(capture, selections)
    parameters = app._parameters(scenario)
    bindings = cast(list[_Row], parameters["bindings"])
    variables = {v["id"]: v for v in cast(list[_Row], parameters["variables"])}
    evidence = cast(list[_Row], app._extraction_checks(scenario, capture))
    checks = {cast(str, c["variable_id"]): c for c in evidence if c["check_kind"] == "variable"}
    rows: list[_Row] = []
    for index, binding in enumerate(bindings):
        key = cast(str, binding["variable_id"])
        rows.append(_row(index, binding, variables[key], checks.get(key), views))
    _compare_groups(views, rows, bindings, checks)
    return rows


def _data(rows: list[_Row], offset: int, limit: int) -> _Row:
    counts = Counter(row["status"] for row in rows)
    timing = Counter(row["timing"] for row in rows)
    return {
        "total": len(rows), "offset": offset, "limit": limit,
        "rows": cast(JSONValue, rows[offset:offset + limit]),
        "counts": {key: counts[key] for key in _STATUSES},
        "timing_counts": {key: timing[key] for key in _TIMINGS},
        "model_contract": "valid", "verification": "recorded_bindings_only",
        "timing_scope": "recorded_order_not_causality",
        "target_readiness": "not_evaluated", "native_validation": "not_run",
        "execution": "not_run",
    }


def audit_bindings(app: Application, workspace: Path, revision: int, *, offset: int,
                   limit: int, output: Path | None = None) -> dict[str, JSONValue]:
    """Report evidence, not a validation verdict: differences may be intentional."""
    validate_range(offset, limit, _MAX_PAGE)
    check_file_args(output, revision, offset)
    if type(revision) is not int or revision < 1:
        raise Har2LoadError("ARGUMENT_INVALID", "Specify an explicit positive revision.")
    snapshot, capture, _ = app._load(workspace, revision)
    rows = _rows(app, snapshot.scenario, capture)
    if output is not None:
        data = _data(rows, 0, len(rows))
        return publish_view("audit.bindings", workspace, snapshot, output, data,
                            {k: data[k] for k in ("total", "counts", "timing_counts")})
    end = offset + limit
    return envelope(
        "audit.bindings", _data(rows, offset, limit), workspace_id=snapshot.workspace_id,
        scenario_revision=snapshot.scenario_revision,
        continuation={"offset": end, "limit": limit, "revision": revision}
        if end < len(rows) else None,
    )
