"""Join a verified ordinary bundle to its pinned capture. Never evaluate JMX properties."""

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import cast
from urllib.parse import urlsplit

from har2load import jmeter
from har2load.domain import Capture, Exchange, Har2LoadError, JSONValue
from har2load.exchange_review_xml import (
    _SAMPLER,
    _emitted_body,
    _id,
    _invalid,
    _native_headers,
    _obj,
    _objects,
    _prop,
    _representation,
    _request_maps,
    _require,
    _Sampler,
    _samplers,
    _text,
    _texts,
)
from har2load.full_view import MAX_VIEW_BYTES
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.presentation import MAX_PAGE_ENTRIES, validate_range
from har2load.serialization import canonical_bytes

type _Row = dict[str, JSONValue]
_ITEM_LIMIT = 12
_ROW_BUDGET = 60 * 1024
_DISPLAY_PATH = re.compile(r"/[A-Za-z0-9._~/{}-]{0,255}")


@dataclass
class _Facts:
    group: str
    step: int
    decisions: dict[int, _Row] = field(default_factory=dict)
    selections: dict[str, _Row] = field(default_factory=dict)
    path_slots: set[int] = field(default_factory=set)
    header_slots: set[int] = field(default_factory=set)
    producers: list[JSONValue] = field(default_factory=list)
    consumers: list[JSONValue] = field(default_factory=list)
    extractors: list[JSONValue] = field(default_factory=list)
    recorded_checks: list[JSONValue] = field(default_factory=list)
    placeholder: bool = False
    layout: _Row | None = None


def _groups(capture: Capture, scenario: _Row) -> dict[str, _Facts]:
    ids = [e.id for e in capture.exchanges]
    _require(scenario.get("ordered_exchange_ids") == ids and 0 < len(ids) <= jmeter.MAX_REQUESTS)
    facts: dict[str, _Facts] = {}
    for step, group in enumerate(_objects(scenario.get("groups")), 1):
        members = _texts(group.get("exchange_ids"))
        _require(bool(members) and group.get("id") == "grp_" + members[0])
        for member in members:
            _require(member not in facts)
            facts[member] = _Facts("grp_" + members[0], step)
    _require(list(facts) == ids)
    return facts


def _decisions(facts: dict[str, _Facts], report: _Row, scenario: _Row) -> None:
    for row in _objects(_obj(report.get("generation")).get("decisions")):
        kind = row.get("kind")
        if kind in ("managed_header_omitted", "native_cookie_header_omitted"):
            decisions = facts[_text(row.get("exchange_id"))].decisions
            i = row.get("index")
            _require(type(i) is int and i >= 0 and i not in decisions)
            decisions[cast(int, i)] = row
        elif kind == "empty_get_placeholder_omitted":
            fact = facts[_text(row.get("exchange_id"))]
            _require(not fact.placeholder)
            fact.placeholder = True
    for selection in _objects(scenario.get("representation_selections", [])):
        facts[_text(selection.get("exchange_id"))].selections[_text(selection.get("location"))] = (
            selection)


def _layout(facts: dict[str, _Facts], value: JSONValue) -> None:
    if value is None:
        return
    layout = _obj(value)
    for member in _texts(layout.get("prerequisites")):
        facts[member].layout = {"role": "prerequisite"}
    for step in _objects(layout.get("steps")):
        identifier = _id(step.get("id"))
        for member in _texts(step.get("exchange_ids")):
            facts[member].layout = {"role": "business", "step_id": identifier}
        for sub in _objects(step.get("substeps")):
            sub_id = _id(sub.get("id"))
            for member in _texts(sub.get("exchange_ids")):
                facts[member].layout = {"role": "business", "step_id": identifier,
                                        "substep_id": sub_id}
    if "fragments" in layout:
        steps = {_id(s["id"]): _texts(s["exchange_ids"]) for s in _objects(layout["steps"])}
        for fragment in _objects(layout["fragments"]):
            ids = (_texts(fragment["prerequisites"]) if "prerequisites" in fragment else
                   [eid for step in _texts(fragment["steps"]) for eid in steps[step]])
            for eid in ids:
                _obj(facts[eid].layout)["fragment"] = _text(fragment["name"])
            for step in _objects(fragment.get("prerequisite_steps", [])):
                for eid in _texts(step["exchange_ids"]):
                    _obj(facts[eid].layout)["step_id"] = _id(step["id"])


def _source(variable: _Row) -> _Row:
    source = _obj(variable.get("source"))
    kind = source.get("kind")
    _require(kind in ("generated", "literal", "extracted", "external", "agent_code"))
    result: _Row = {"variable_id": _id(variable.get("id")), "source_kind": kind}
    for key in ("extractor_id", "behavior_id"):
        if key in source:
            result[key] = _id(source[key])
    return result


def _parameters(facts: dict[str, _Facts], parameters: _Row, *, runtime: bool) -> None:
    sources: dict[str, _Row] = {}
    for variable in _objects(parameters.get("variables", [])):
        source = _source(variable)
        sources[_id(variable.get("id"))] = source
        event = _obj(variable.get("initialize"))
        if "exchange_id" in event:
            facts[_text(event["exchange_id"])].producers.append(source)
    for extractor in _objects(parameters.get("extractors", [])):
        facts[_text(extractor.get("exchange_id"))].extractors.append(_id(extractor.get("id")))
    for binding in _objects(parameters.get("bindings", [])):
        _consumer(facts[_text(binding.get("exchange_id"))], binding,
                  sources[_id(binding.get("variable_id"))], runtime=runtime)


def _recorded_checks(facts: dict[str, _Facts], report: _Row) -> None:
    for row in _objects(report.get("extraction_checks")):
        owner = _text(_obj(row.get("evidence")).get("exchange_id"))
        status = row.get("status")
        _require(status in ("matched", "missing", "multiple", "empty", "limit_exceeded",
                            "invalid", "unavailable", "type_mismatch", "partial"))
        facts[owner].recorded_checks.append({"extractor_id": _id(row.get("extractor_id")),
            "variable_id": _id(row["variable_id"]) if row.get("variable_id") else None,
            "status": status, **({"selection_policy": row["selection_policy"],
                                  "value_selected": False, "match_count": row["match_count"]}
                                 if row.get("selection_policy") in (
                                     "random_one", "all_concat", "pool_dependent")
                                 else {})})


def _static_maps(parameters: _Row, report: _Row, samplers: list[_Sampler]) -> None:
    _require(_obj(report["generation"])["profile"] == "static_literals_v1")
    by_id = {_prop(s.element, EXCHANGE_PROPERTY): s for s in samplers}
    expected = {(kind, _id(r["id"])): r for kind in ("variable", "binding")
                for r in _objects(parameters.get(kind + "s", []))}
    for row in _objects(report["source_map"]):
        if row["target"] != "jmeter" or row.get("disposition") == "removed":
            continue
        if row["kind"] not in ("variable", "binding"):
            continue
        item = expected.pop((_text(row["kind"]), _id(row["entity_id"])))
        if row["kind"] == "variable":
            _require(row["status"] == "not_emitted" and row["disposition"] in (
                "constant_folded", "unused"))
            continue
        loc = _obj(row["locator"])
        eid = _text(item["exchange_id"])
        _require(row["status"] == "generated" and row["disposition"] == "constant_materialized"
                 and loc["request_exchange_id"] == eid and loc["element_type"] == _SAMPLER
                 and loc["component_path"] == list(by_id[eid].path)
                 and canonical_bytes(row["binding_location"]) == canonical_bytes(item["location"]))
    _require(not expected)


def _consumer(fact: _Facts, binding: _Row, source: _Row, *, runtime: bool) -> None:
    location = _obj(binding.get("location"))
    area = location.get("area")
    _require(area in ("request_header", "request_path", "request_json", "request_form",
                      "request_text", "request_query"))
    if area in ("request_header", "request_path"):
        i = location.get("index")
        _require(type(i) is int and i >= 0)
        slots = fact.header_slots if area == "request_header" else fact.path_slots
        slots.add(cast(int, i))
    fact.consumers.append({**source, "binding_id": _id(binding.get("id")), "area": area,
                           "implementation": "runtime_reference" if runtime else "folded_literal"})


def _summary(items: list[JSONValue]) -> _Row:
    return {"count": len(items), "items": items}


def _preview(row: _Row) -> int:
    # Only interactive pages abbreviate lists. Private exports must never silently truncate.
    for key in ("headers", "producers", "consumers", "extractors", "recorded_extraction_checks"):
        summary = _obj(row[key])
        summary["items"] = cast(list[JSONValue], summary["items"])[:_ITEM_LIMIT]
    return len(json.dumps(row, ensure_ascii=True)) + 2


def _omitted(name: str, i: int, fact: _Facts, nominated: set[str]) -> bool:
    key = name.lower()
    decision = fact.decisions.get(i)
    if key == "cookie":
        _require(decision is not None and decision.get("kind") == "native_cookie_header_omitted")
        return True
    if key in jmeter.MANAGED_HEADERS or key in nominated:
        _require(decision is not None and decision.get("kind") == "managed_header_omitted"
                 and decision.get("name") == name)
        _require((cast(_Row, decision).get("connection_nominated", False) is True)
                 == (key in nominated))
        if key == "host":
            target = _obj(cast(_Row, decision).get("target_disposition"))
            expected = "connection_nominated_omitted" if key in nominated else "environment_header"
            _require(target.get("jmeter") == expected)
        return key != "host" or key in nominated
    _require(decision is None)
    choice = fact.selections.get("/request/postData/mimeType")
    return key == "content-type" and choice is not None and (
        choice.get("representation") != "header" or choice.get("header_index") != i)


def _header_row(name: str, index: int | None, disposition: str) -> _Row:
    safe = re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name)
    return {"name": name if safe else None, "index": index, "disposition": disposition}


def _disposition(name: str, original: str, value: str, bound: bool) -> str:
    if bound:
        return "bound"
    if name.lower() == "user-agent":
        _require(re.fullmatch(r"\$\{userAgent[0-9]*\}", value) is not None)
    elif name.lower() == "host":
        _require(re.fullmatch(r"\$\{([A-Za-z][A-Za-z0-9_]{0,63})Host\}\$\{\1PortSuffix\}",
                              value) is not None)
    elif original == value:
        return "retained"
    else:
        # Ordinary non-binding header rewriting replaces only recognized service URL origins.
        _require("://" in original and "}://${" in value)
    return "rewritten"


def _header_rows(request: _Row, fact: _Facts, emitted: Iterator[tuple[str, str]]
                 ) -> tuple[list[JSONValue], bool]:
    source = list(_objects(request.get("headers", [])))
    nominated = {s.strip().lower() for h in source if _text(h.get("name")).lower() == "connection"
                 for s in _text(h.get("value")).split(",")}
    result: list[JSONValue] = []
    has_type = False
    _require(all(i < len(source) for i in fact.decisions))
    for i, header in enumerate(source):
        name = _text(header.get("name"))
        disposition = "omitted"
        if not _omitted(name, i, fact, nominated):
            native_name, value = next(emitted, ("", ""))
            _require(native_name == name and bool(name))
            has_type |= name.lower() == "content-type"
            disposition = _disposition(name, _text(header.get("value")), value,
                                       i in fact.header_slots)
        result.append(_header_row(name, i, disposition))
    return result, has_type


def _media_kind(value: str | None) -> str:
    media = (value or "").partition(";")[0].strip().lower()
    if media == "application/json" or media.endswith("+json"):
        return "json"
    if media == "application/x-www-form-urlencoded":
        return "form"
    return "text" if media.startswith("text/") else "other_or_unknown"


def _headers(request: _Row, children: ET.Element, fact: _Facts, has_body: bool) -> _Row:
    native = _native_headers(children)
    emitted = iter(native)
    result, has_type = _header_rows(request, fact, emitted)
    if has_body and not has_type:
        _require(next(emitted, ("", ""))[0] == "Content-Type")
        result.append(_header_row("Content-Type", None, "added"))
    _require(next(emitted, None) is None)
    counts: dict[str, JSONValue] = {}
    for row in result:
        key = _text(_obj(row)["disposition"])
        counts[key] = cast(int, counts.get(key, 0)) + 1
    kind = _media_kind(next((v for n, v in native if n.lower() == "content-type"), None))
    return {"headers": {**_summary(result), "dispositions": counts},
            "emitted_body_kind": kind if has_body else "none"}


def _safe_path(path: str) -> str | None:
    # Fail closed on ambiguous delimiters, encoded/nested URLs and oversized paths.
    return path if _DISPLAY_PATH.fullmatch(path) and "//" not in path else None


def _paths(url: str, native: str, slots: set[int]) -> _Row:
    source = urlsplit(url)
    _require(source.scheme in ("https", "http") and bool(source.hostname)
             and source.username is None and source.password is None)
    path, emitted = source.path or "/", native.partition("?")[0]
    _require(emitted.startswith("/") and "#" not in native)
    changed = path != emitted
    if slots:
        original, actual = path.split("/"), emitted.split("/")
        _require(len(original) == len(actual) and all(i + 1 < len(original) for i in slots))
        _require(all(s == t or i - 1 in slots
                     for i, (s, t) in enumerate(zip(original, actual, strict=True))))
        for i in slots:
            original[i + 1] = "{bound}"
            actual[i + 1] = "{runtime}" if actual[i + 1].startswith("${") else "{bound}"
        path, emitted = "/".join(original), "/".join(actual)
    else:
        _require(not changed)
    return {"source_path": _safe_path(path), "emitted_path": _safe_path(emitted),
            "path_changed": changed}


def _body(exchange: Exchange, fact: _Facts, request: _Row, emitted: str, method: str) -> _Row:
    _require(not fact.placeholder or method == "GET" and request.get("bodySize") == 0
             and request.get("postData") == {"mimeType": "", "text": ""})
    _require((emitted != "none") == ("postData" in request and not fact.placeholder))
    source = exchange.request_body.representation
    selected = fact.selections.get("/request/postData/params", {}).get("representation", source)
    _require(selected in ("none", "text", "params"))
    return {"source_body": source, "selected_body": selected, "emitted_body": emitted,
            "source_body_kind": _media_kind(exchange.request_body.mime_type)
            if "postData" in request else "none"}


def _row(exchange: Exchange, fact: _Facts, sampler: _Sampler, mapping: _Row, index: int | None
         ) -> _Row:
    rep = _representation(exchange.id, sampler, mapping)
    if fact.layout and "fragment" in fact.layout:
        _require(len(sampler.path) > 2 and sampler.path[1].startswith("TF_"))
        if fact.layout["fragment"] != sampler.path[1]:
            fact.layout["declared_fragment"] = fact.layout["fragment"]
            fact.layout["fragment"] = sampler.path[1]
    request = _obj(_obj(exchange.raw).get("request"))
    method = _prop(sampler.element, "HTTPSampler.method")
    _require(method in jmeter.METHODS and method == request.get("method"))
    paths = _paths(_text(request.get("url")), _prop(sampler.element, "HTTPSampler.path"),
                   fact.path_slots)
    emitted = _emitted_body(sampler.element, method, rep)
    locator = _obj(mapping["locator"])
    return {"exchange_id": exchange.id, "import_index": exchange.index, "source_index": index,
            **({"row_loop": locator["row_loop"]} if "row_loop" in locator else {}),
            **({"polling_loop": locator["polling_loop"]} if "polling_loop" in locator else {}),
            "step_ordinal": fact.step, "group_id": fact.group, "method": method, **paths,
            **({"layout": fact.layout} if fact.layout else {}),
            **_body(exchange, fact, request, emitted, method),
            "argument_representation": rep,
            **_headers(request, sampler.children, fact, emitted != "none"),
            "producers": _summary(fact.producers), "consumers": _summary(fact.consumers),
            "extractors": _summary(fact.extractors),
            "recorded_extraction_checks": _summary(fact.recorded_checks)}


def _page(capture: Capture, facts: dict[str, _Facts], maps: list[_Row], samplers: list[_Sampler],
          indices: list[int] | None, offset: int, limit: int, full: bool) -> list[JSONValue]:
    _require(len(capture.exchanges) == len(maps) == len(samplers))
    result: list[JSONValue] = []
    remaining = MAX_VIEW_BYTES if full else _ROW_BUDGET
    joined = zip(capture.exchanges, maps, samplers, strict=True)
    for i, (exchange, mapping, sampler) in enumerate(joined):
        _require(exchange.index == i)
        row = _row(exchange, facts[exchange.id], sampler, mapping, indices[i] if indices else None)
        if not full and (not offset <= i < offset + limit or remaining <= 0):
            continue
        remaining -= len(canonical_bytes(row)) + 1 if full else _preview(row)
        if remaining < 0 and full:
            raise Har2LoadError("VIEW_OUTPUT_LIMIT", "Review exceeds the output budget.", 3)
        if remaining >= 0:
            result.append(row)
    return result


def _logical_samplers(maps: list[_Row], samplers: list[_Sampler], verified: bool
                      ) -> list[_Sampler]:
    # Never infer aliases from repeated labels. The regenerated source map is
    # the authority for many-to-one joins, including the recorded row number.
    result: list[_Sampler] = []
    position = 0
    by_template: dict[str, _Sampler] = {}
    for row in maps:
        loc = _obj(row["locator"])
        loop = loc.get("row_loop", loc.get("polling_loop"))
        if loop is not None:
            _require(verified)
        if loop is None or _obj(loop)["ordinal"] == 1:
            _require(position < len(samplers))
            sampler = samplers[position]
            position += 1
            if loop is not None:
                by_template[_text(row["entity_id"])] = sampler
        else:
            sampler = by_template[_text(_obj(loop)["template_exchange_id"])]
        result.append(sampler)
    _require(position == len(samplers))
    return result


def rows(capture: Capture, scenario: _Row, report: _Row, root: ET.Element,
         source_indices: list[int] | None, offset: int, limit: int, *,
         native_maps_verified: bool = False, full: bool = False) -> list[JSONValue]:
    """Validate all joins; return every item in full mode, or one bounded preview page.
    Caller verifies hashes, XML bounds, pinned model and source indices against both HARs."""
    validate_range(offset, limit, MAX_PAGE_ENTRIES)
    if source_indices is not None:
        _require(len(source_indices) == len(capture.exchanges)
                 and all(type(i) is int and i >= 0 for i in source_indices)
                 and all(a < b for a, b in pairwise(source_indices)))
    try:
        facts = _groups(capture, scenario)
        _layout(facts, scenario.get("jmeter_layout"))
        _decisions(facts, report, scenario)
        parameters = _obj(scenario.get("parameters", {}))
        samplers = _samplers(root)
        _parameters(facts, parameters,
                    runtime=_obj(report.get("generation")).get("profile") != "static_literals_v1")
        _recorded_checks(facts, report)
        if not native_maps_verified:
            _static_maps(parameters, report, samplers)
        maps = _request_maps(report)
        logical = _logical_samplers(maps, samplers, native_maps_verified)
        return _page(capture, facts, maps, logical,
                     source_indices, offset, limit, full)
    except (KeyError, ValueError):
        raise _invalid() from None
