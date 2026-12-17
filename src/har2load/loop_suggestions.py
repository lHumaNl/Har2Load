"""Proposal-only search for positional JSON fan-outs. Never sample or apply a layout."""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from har2load.application import Application
from har2load.binding_audit import _timing
from har2load.binding_locations import SourceViews
from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.full_view import publish_view
from har2load.presentation import envelope, resolve_pointer
from har2load.row_loop_model import MAX_REQUESTS_PER_ROW, check_evidence, expand
from har2load.values import parse_json_text

type Row = dict[str, JSONValue]
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,47}")
_OP = "suggest.loops"
_MAX_ARRAYS = 2048
_MAX_CANDIDATES = 128
_MAX_EXCHANGES = 1000
_MAX_RECHECK_BYTES = 16 * 1024 * 1024
_IGNORE = {"content-length", "cookie", "connection"}


class _Limit(Exception):
    pass


@dataclass
class _Budget:
    remaining: int = 1_000_000
    rechecked_bytes: int = 0
    arrays: int = 0
    skipped: Counter[str] = field(default_factory=Counter)

    def charge(self, n: int) -> None:
        self.remaining -= n
        if self.remaining < 0:
            raise _Limit

    def recheck(self, views: SourceViews, start: int, count: int) -> None:
        # Evidence validation rebuilds the capture index and reparses selected JSON.
        # Even rejected alternatives must spend the budget before this happens.
        entries = views.capture.exchanges
        self.charge(len(entries) + len(views.capture.diagnostics) + count)
        for i in range(start, start + count + 1):
            body = views.body(entries[i].id, "response" if i == start else "request")
            self.rechecked_bytes += len((body.text or "").encode("utf-8"))
            if self.rechecked_bytes > _MAX_RECHECK_BYTES:
                raise _Limit


def _arrays(value: JSONValue, path: str, budget: _Budget) -> Iterator[tuple[str, list[Row]]]:
    if isinstance(value, list):
        if budget.arrays >= _MAX_ARRAYS:
            raise _Limit
        budget.arrays += 1
        if 2 <= len(value) <= 1000 and all(isinstance(v, dict) for v in value):
            budget.charge(sum(len(v) for v in cast(list[Row], value)))
            yield path, cast(list[Row], value)
    elif isinstance(value, dict):
        budget.charge(len(value))
        for key, child in value.items():
            if _KEY.fullmatch(key):
                yield from _arrays(child, path + "." + key, budget)
            elif isinstance(child, (dict, list)):
                budget.skipped["unsupported_path"] += 1


def _response(views: SourceViews, index: int, pointer: str | None,
              budget: _Budget) -> Iterator[tuple[str, list[Row]]]:
    key = views.capture.exchanges[index].id
    try:
        body = views.body(key, "response")
        if body.view_status != "available" or not body.text:
            raise Har2LoadError("RESPONSE_UNAVAILABLE", "No selected response text.", 3)
        if pointer is None and not body.text.lstrip().startswith("{"):
            return
        value = parse_json_text(body.text)
    except Har2LoadError as exc:
        if pointer is not None:
            raise
        budget.skipped[exc.code] += 1
        return
    path = "$"
    if pointer is not None:
        value = resolve_pointer(value, pointer)
        if not isinstance(value, list):
            raise Har2LoadError("ARRAY_REQUIRED", "Select an array of response objects.", 3)
        path += pointer.replace("/", ".")
    yield from _arrays(value, path, budget)


@dataclass(frozen=True)
class _Post:
    url: str
    headers: list[JSONValue]
    fields: Row


def _post(views: SourceViews, index: int, budget: _Budget) -> _Post | None:
    entry = views.capture.exchanges[index]
    req = entry.raw.get("request") if isinstance(entry.raw, dict) else None
    if not isinstance(req, dict) or req.get("method") != "POST":
        return None
    url, headers = req.get("url"), req.get("headers", [])
    if not isinstance(url, str) or not isinstance(headers, list):
        return None
    try:
        media = views.media(entry.id)
        if media != "application/json" and not media.endswith("+json"):
            return None
        text = views.body(entry.id, "request").text
        if not text:
            return None
        budget.charge(1 + len(text) // 32 + len(headers))
        fields = parse_json_text(text)
    except Har2LoadError as exc:
        budget.skipped[exc.code] += 1
        return None
    if not isinstance(fields, dict) or not 1 <= len(fields) <= 32 or not all(
            _KEY.fullmatch(k) and isinstance(v, (str, bool)) for k, v in fields.items()):
        return None
    retained: list[JSONValue] = []
    for header in headers:
        if not isinstance(header, dict) or not isinstance(name := header.get("name"), str):
            return None
        if name.lower() not in _IGNORE:
            retained.append(header)
    return _Post(url, retained, fields)


def _infer(rows: list[Row], calls: list[_Post], prefix: str, budget: _Budget) -> Row | None:
    if any(c.url != calls[0].url or c.headers != calls[0].headers for c in calls):
        return None
    targets = sorted({key for call in calls for key in call.fields})
    if len(targets) > 32:
        return None
    constants: Row = {}
    fields: list[JSONValue] = []
    distinguishing = False
    for key in targets:
        first = next(i for i, c in enumerate(calls) if key in c.fields)
        value = calls[first].fields[key]
        if isinstance(value, bool):
            if not all(c.fields.get(key) is value for c in calls):
                return None
            constants[key] = value
            continue
        # Do not let missing and explicit null compare equal, even in a sparse column.
        options = [k for k, v in rows[first].items() if v == value and _KEY.fullmatch(k)]
        budget.charge((len(options) + 1) * len(rows) + len(rows[first]))
        matches = [k for k in options if all(
            (k in row) == (key in call.fields) and row.get(k) == call.fields.get(key)
            for row, call in zip(rows, calls, strict=True))]
        if len(matches) != 1:
            return None
        spec: Row = {"name": prefix + "Field" + str(len(fields) + 1),
                     "source": matches[0], "target": key}
        if any(key not in c.fields for c in calls):
            spec["optional"] = True
        elif any(c.fields[key] != value for c in calls):
            distinguishing = True
        fields.append(spec)
    return {"fields": fields, "constants": constants} if distinguishing else None


def _proposal(producer: int, path: str, rows: list[Row], posts: list[_Post], width: int,
              budget: _Budget) -> Row | None:
    end = len(rows) * width
    if end > len(posts):
        return None
    name = f"rows{producer}"
    requests: list[JSONValue] = []
    for slot in range(width):
        prefix = name if width == 1 else f"{name}Request{slot + 1}"
        spec = _infer(rows, posts[slot:end:width], prefix, budget)
        if spec is None:
            return None
        requests.append(spec)
    plan: Row = {"name": name, "producer": producer, "start": producer + 1,
                 "end": producer + end, "path": path}
    if width == 1:
        plan.update(cast(Row, requests[0]))
    else:
        plan["requests"] = requests
    return plan


def _search(views: SourceViews, model: Row, index: int, pointer: str | None,
            budget: _Budget) -> Iterator[Row]:
    capture = views.capture
    if pointer is None and index + 2 >= len(capture.exchanges):
        return
    posts: list[_Post] = []
    for path, rows in _response(views, index, pointer, budget):
        max_calls = min(1000, len(rows) * MAX_REQUESTS_PER_ROW,
                        len(capture.exchanges) - index - 1)
        while len(posts) < max_calls:
            post = _post(views, index + len(posts) + 1, budget)
            if post is None:
                break
            posts.append(post)
        if len(posts) < len(rows):
            continue
        for width in range(1, max_calls // len(rows) + 1):
            budget.charge(width * len(rows))
            plan = _proposal(index, path, rows, posts, width, budget)
            if plan is None:
                continue
            try:
                budget.recheck(views, index, width * len(rows))
                persistent = expand([plan], capture)
                check_evidence(persistent, capture, model)
            except Har2LoadError as exc:
                budget.skipped[exc.code] += 1
                continue
            first = capture.exchanges[index]
            timing = Counter(_timing(views, first.id, c.id) for c in
                             capture.exchanges[index + 1:cast(int, plan["end"]) + 1])
            yield {"producer": index, "start": plan["start"], "end": plan["end"],
                   "row_count": len(rows), "requests_per_row": width,
                   "timing_counts": dict(timing), "proposal": plan}


def _validate(capture: Capture, index: int | None, pointer: str | None) -> None:
    if index is not None and (type(index) is not int or not 0 <= index < len(capture.exchanges)):
        raise Har2LoadError("EXCHANGE_NOT_FOUND", "Specify a valid zero-based producer index.")
    if pointer is not None and (index is None or not pointer.startswith("/")
                                or len(pointer) > 255 or
                                not all(_KEY.fullmatch(p) for p in pointer[1:].split("/"))):
        raise Har2LoadError("LOCATION_INVALID", "Use --index and a simple /array pointer.")


def suggest_loops(app: Application, workspace: Path, revision: int, *, index: int | None = None,
                  pointer: str | None = None, output: Path | None = None) -> Row:
    snapshot, capture, grouping = app._load(workspace, revision)
    _validate(capture, index, pointer)
    if grouping.ordered_exchange_ids != tuple(e.id for e in capture.exchanges):
        raise Har2LoadError("ROW_LOOP_ORDER", "Reimport in HAR order before loop discovery.", 3)
    model = snapshot.scenario
    views = SourceViews(capture, cast(list[JSONValue], model.get("representation_selections", [])))
    budget = _Budget()
    candidates: list[Row] = []
    limited = False
    indices = range(len(capture.exchanges)) if index is None else range(index, index + 1)
    try:
        for ordinal, producer in enumerate(indices):
            if ordinal >= _MAX_EXCHANGES:
                raise _Limit
            for candidate in _search(views, model, producer, pointer, budget):
                if len(candidates) >= _MAX_CANDIDATES:
                    raise _Limit
                candidates.append(candidate)
    except _Limit:
        limited = True
    preview: list[JSONValue] = [{k: v for k, v in row.items() if k != "proposal"}
                                for row in candidates[:20]]
    summary: Row = {"candidate_count": len(candidates), "preview": preview,
                    "preview_truncated": len(preview) < len(candidates),
                    "arrays_seen": budget.arrays, "skipped": dict(budget.skipped),
                    "partial": limited or bool(budget.skipped), "limit_reached": limited,
                    "scope": "adjacent_json_posts_hypotheses", "index_base": 0,
                    "workspace_changed": False, "execution": "not_run"}
    if output is not None:
        return publish_view(_OP, workspace, snapshot, output,
                            {**summary, "candidates": cast(JSONValue, candidates)}, summary)
    return envelope(_OP, {**summary, "write_performed": False},
                    workspace_id=snapshot.workspace_id, scenario_revision=revision)
