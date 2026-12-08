"""Join a verified ordinary bundle to its pinned capture. Never evaluate JMX properties."""

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import cast
from urllib.parse import urlsplit

from har2load import jmeter
from har2load.domain import Capture, Exchange, Har2LoadError, JSONValue
from har2load.jmeter_json_extractor import POLICY as DIRECT_POLICY
from har2load.jmeter_presentation import EXCHANGE_PROPERTY, PLAN_NAME
from har2load.jmeter_udv_groups import BASE, TARGET
from har2load.presentation import MAX_PAGE_ENTRIES, validate_range
from har2load.serialization import canonical_bytes

type _Row = dict[str, JSONValue]
_SAMPLER = "HTTPSamplerProxy"
_ITEM_LIMIT = 12
_ROW_BUDGET = 60 * 1024
_DISPLAY_PATH = re.compile(r"/[A-Za-z0-9._~/{}-]{0,255}")
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_ARGUMENTS = frozenset({
    "editable", "raw_requested", "raw_not_applicable", "raw_no_parameters", "raw_limit",
    "raw_encoding", "raw_syntax", "raw_unsafe", "raw_node_limit", "raw_noncanonical",
    "raw_media_type", "raw_runtime_template",
})


def _invalid() -> Har2LoadError:
    return Har2LoadError("REVIEW_EXCHANGE_MISMATCH",
                         "Capture, declarations, request maps and samplers do not agree.", 3)


def _require(valid: bool) -> None:
    if not valid:
        raise _invalid()


def _obj(value: JSONValue) -> _Row:
    _require(isinstance(value, dict))
    return cast(_Row, value)


def _texts(value: JSONValue) -> list[str]:
    _require(isinstance(value, list) and all(isinstance(item, str) for item in value))
    return cast(list[str], value)


def _objects(value: JSONValue) -> Iterator[_Row]:
    _require(isinstance(value, list))
    yield from map(_obj, cast(list[JSONValue], value))


def _text(value: JSONValue) -> str:
    _require(isinstance(value, str))
    return cast(str, value)


def _id(value: JSONValue) -> str:
    text = _text(value)
    _require(_ID.fullmatch(text) is not None)
    return text


def _one(node: ET.Element, name: str, tag: str) -> ET.Element:
    matches = node.findall(f"*[@name='{name}']")
    _require(len(matches) == 1 and matches[0].tag == tag)
    return matches[0]


def _prop(node: ET.Element, name: str, tag: str = "stringProp") -> str:
    child = _one(node, name, tag)
    _require(not len(child))
    return child.text or ""


@dataclass(frozen=True)
class _Sampler:
    element: ET.Element
    children: ET.Element
    path: tuple[str, ...]


def _walk(tree: ET.Element, path: tuple[str, ...]) -> Iterator[_Sampler]:
    _require(tree.tag == "hashTree" and len(tree) % 2 == 0)
    for i in range(0, len(tree), 2):
        element, children = tree[i], tree[i + 1]
        name = element.get("testname")
        _require(isinstance(name, str) and element.get("testclass") == element.tag)
        current = (*path, cast(str, name))
        if element.tag == _SAMPLER:
            _require(element.get("enabled") == "true")
            yield _Sampler(element, children, current)
        yield from _walk(children, current)


def _samplers(root: ET.Element) -> list[_Sampler]:
    _require(root.tag == "jmeterTestPlan" and len(root) == 1 and len(root[0]) == 2)
    _require(root[0][0].tag == "TestPlan" and root[0][0].get("testname") == PLAN_NAME)
    branch = root[0][1]
    for label in (BASE, TARGET):
        _require(len(branch.findall(f"Arguments[@testname='UDV {label}']")) == 1)
    _require(len(branch.findall("CacheManager")) == 1)
    result = list(_walk(root[0], ()))
    # A sampler smuggled inside a property or an identity attached to a non-sampler
    # is not a second representation of the same exchange.
    _require(len(result) == sum(1 for _ in root.iter(_SAMPLER)))
    markers = sum(n.get("name") == EXCHANGE_PROPERTY for n in root.iter("stringProp"))
    _require(len(result) == markers)
    return result


def _request_maps(report: _Row) -> list[_Row]:
    target = _obj(_obj(report.get("targets")).get("jmeter"))
    _require(target.get("status") == "generated" and target.get("host_layout") == "grouped_udv"
             and target.get("sampler_field_policy") == "native_editable_v1")
    generation = _obj(report.get("generation"))
    digest = _text(_obj(generation.get("native_artifact_digests")).get(jmeter.ARTIFACT))
    _require(re.fullmatch(r"[a-f0-9]{64}", digest) is not None)
    maps = [m for m in _objects(report.get("source_map"))
            if m.get("kind") == "request" and m.get("target") == "jmeter"]
    _require(all(m.get("artifact") == jmeter.ARTIFACT and m.get("artifact_sha256") == digest
                 and m.get("status") == "generated" for m in maps))
    return maps


def _representation(identifier: str, sampler: _Sampler, mapping: _Row) -> str:
    loc = _obj(mapping.get("locator"))
    _require(mapping.get("entity_id") == loc.get("request_exchange_id") == identifier)
    _require(loc.get("element_type") == _SAMPLER
             and loc.get("component_path") == list(sampler.path))
    _require(_prop(sampler.element, EXCHANGE_PROPERTY) == identifier)
    representation = _text(mapping.get("argument_representation"))
    _require(representation in _ARGUMENTS)
    return representation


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
                            "invalid", "unavailable", "type_mismatch"))
        facts[owner].recorded_checks.append({"extractor_id": _id(row.get("extractor_id")),
            "variable_id": _id(row["variable_id"]) if row.get("variable_id") else None,
            "status": status, **({"selection_policy": row["selection_policy"],
                                  "value_selected": False, "match_count": row["match_count"]}
                                 if row.get("selection_policy") in ("random_one", "all_concat")
                                 else {})})


def _check_parameter_maps(parameters: _Row, report: _Row, samplers: list[_Sampler],
                          root: ET.Element) -> None:
    """Tie declarations attributed to an exchange to the actual local sampler/processor."""
    expected: dict[tuple[str, str], tuple[str | None, _Row]] = {}
    variables = {_id(v["id"]): v for v in _objects(parameters.get("variables", []))}
    for kind in ("binding", "extractor", "variable"):
        for item in _objects(parameters.get(kind + "s", [])):
            owner = _obj(item.get("initialize")) if kind == "variable" else item
            expected[kind, _id(item.get("id"))] = (
                _text(owner["exchange_id"]) if "exchange_id" in owner else None, item)
    runtime = _obj(report.get("generation")).get("profile") != "static_literals_v1"
    by_id = {_prop(s.element, EXCHANGE_PROPERTY): s for s in samplers}
    components = {eid: {(c.tag, c.get("testname")): c for c in s.children[::2]}
                  for eid, s in by_id.items()}
    declarations = {_id(e["id"]): e for e in _objects(parameters.get("extractors", []))}
    owners: dict[str, list[_Row]] = {}
    for var in variables.values():
        if (source := _obj(var["source"])).get("kind") == "extracted":
            owners.setdefault(_id(source["extractor_id"]), []).append(var)
    bound = {_id(b["variable_id"]) for b in _objects(parameters.get("bindings", []))}
    pools = {eid: e["cardinality"] for eid, e in declarations.items()
             if e.get("cardinality") in ("random_one", "all_concat")}
    # For concatenation a third writer with a different reference name can still
    # overwrite an exported _ALL. Track XML nodes, not just base-name counts.
    concat_plan = "all_concat" in pools.values()
    unmapped = ({n for n in root.iter("JSONPostProcessor") if n.get("enabled", "true") == "true"}
                if concat_plan else set())
    if pools:
        target = _obj(_obj(report["targets"])["jmeter"])
        for policy, size in Counter(pools.values()).items():
            count = target.get(f"{policy}_extractor_count")
            _require(type(count) is int and count == size)
        writes = Counter(name.strip() for node in root.iter("JSONPostProcessor")
                         if node.get("enabled", "true") == "true"
                         for name in _prop(node, "JSONPostProcessor.referenceNames").split(";"))
        pool_owners = {_id(src["extractor_id"]): v for v in variables.values()
                       if (src := _obj(v["source"])).get("extractor_id") in pools}
        _require(pool_owners.keys() == pools.keys())
        family_roots = {m[1] for n in writes
                        if (m := re.fullmatch(r"(.+)_(?:matchNr|ALL|[1-9][0-9]*)", n))}
        for ext, owner in pool_owners.items():
            if pools[ext] == "all_concat":
                base = _ref_name(owner, "all_concat")
                _require(base not in family_roots)
                expected["initialize", _id(owner["id"])] = (_text(declarations[ext]["exchange_id"]),
                                                            owner)
                expected["reset", _id(owner["id"])] = (None, owner)
        checks = [r for r in _objects(report.get("extraction_checks"))
                  if r.get("extractor_id") in pools]
        _require(len(checks) == len(pools)
                 and {r.get("extractor_id") for r in checks} == pools.keys()
                 and all(r.get("selection_policy") == pools[_id(r["extractor_id"])]
                         and r.get("status") == "matched"
                         and r.get("value_selected") is False and r.get("value") is None
                         and type(n := r.get("match_count")) is int and n > 0 for r in checks))
    for row in _objects(report.get("source_map")):
        if row.get("target") != "jmeter" or row.get("disposition") == "removed":
            continue
        kind = _text(row.get("kind"))
        if kind in ("initialize", "reset"):
            var = variables.get(_text(row.get("entity_id")), {})
            ext_id = _text(_obj(var.get("source", {})).get("extractor_id", ""))
            if pools.get(ext_id) != "all_concat":
                continue
        elif kind not in ("binding", "extractor", "variable"):
            continue
        key = (kind, _id(row.get("entity_id")))
        _require(key in expected)
        eid, item = expected.pop(key)
        if kind == "reset":
            _require(row.get("status") == "not_emitted"
                     and row.get("disposition") == "no_explicit_reset"
                     and row.get("artifact") is None and row.get("locator") is None)
            continue
        if row.get("status") == "not_emitted":
            _require(not runtime and kind == "variable"
                     and row.get("disposition") in ("constant_folded", "unused"))
            continue
        _require(row.get("disposition") == ("runtime_emitted" if runtime
                                            else "constant_materialized"))
        loc = _obj(row.get("locator"))
        _require(row.get("status") == "generated")
        if eid is None:
            _require(kind == "variable")
            continue
        path = tuple(_texts(loc.get("component_path")))
        sampler = by_id[eid]
        _require(loc.get("request_exchange_id") == eid)
        if kind == "binding":
            _require(path == sampler.path and loc.get("element_type") == _SAMPLER)
            var = variables[_id(item["variable_id"])]
            if pools.get(_text(_obj(var["source"]).get("extractor_id", ""))) == "all_concat":
                _require(_pool_locator(loc, "all_concat", var))
            if not runtime:
                _require(canonical_bytes(row.get("binding_location"))
                         == canonical_bytes(item.get("location")))
        else:
            component_key = (_text(loc.get("element_type")), path[-1])
            _require(path[:-1] == sampler.path and component_key in components[eid])
            if concat_plan and kind == "extractor" and component_key[0] == "JSONPostProcessor":
                actual = components[eid][component_key]
                declared = owners.get(key[1], [])
                _require(actual in unmapped and len(declared) == 1
                         and loc.get("extraction_policy") == DIRECT_POLICY
                         and item.get("area") == "response_body")
                _check_direct(actual, declared[0], item, _id(declared[0]["id"]) in bound)
                unmapped.remove(actual)
            if kind == "extractor" and key[1] in pools:
                owner = pool_owners[key[1]]
                _require(_pool_locator(loc, pools[key[1]], owner))
                _check_direct(components[eid][component_key], owner, item,
                              _id(owner["id"]) in bound)
            if (kind in ("initialize", "variable")
                    and _obj(item["source"]).get("kind") == "extracted"):
                extractor = declarations[_id(_obj(item["source"]).get("extractor_id"))]
                if (policy := extractor.get("cardinality")) in ("random_one", "all_concat"):
                    _require(writes[_ref_name(item, policy)] == 1
                             and _pool_locator(loc, policy, item))
                if loc.get("extraction_policy") == DIRECT_POLICY:
                    _check_direct(components[eid][component_key], item, extractor, key[1] in bound)
    _require(not expected and not unmapped)


def _ref_name(var: _Row, policy: JSONValue) -> str:
    name = _id(var["name"])
    return name.removesuffix("_ALL") if policy == "all_concat" else name


def _pool_locator(loc: _Row, policy: JSONValue, var: _Row) -> bool:
    concat = policy == "all_concat"
    return (loc.get("extraction_policy") == DIRECT_POLICY
            and loc.get("selection_policy") == policy and type(loc.get("match_number")) is int
            and loc["match_number"] == (-1 if concat else 0)
            and (not concat or loc.get("reference_name") == _ref_name(var, policy)
                 and loc.get("export_name") == var["name"]))


def _check_direct(node: ET.Element, var: _Row, ext: _Row, bound: bool) -> None:
    _require(node.tag == "JSONPostProcessor" and node.get("enabled") == "true")
    _require(not node.findall("*[@name='Scope.variable']")
             and not node.findall("*[@name='Sample.scope']"))
    policy = ext.get("cardinality")
    name = _ref_name(var, policy)
    marker = "ERROR_" + name
    expected_default = '"' + marker + '"' if bound and var["value_type"] != "string" else marker
    expression = _obj(ext["selector"])["expression"]
    _require(_prop(node, "JSONPostProcessor.referenceNames") == name
             and _prop(node, "JSONPostProcessor.jsonPathExprs") == expression
             and _prop(node, "JSONPostProcessor.match_numbers") ==
             ("-1" if policy == "all_concat" else "0" if policy == "random_one" else "1")
             and _prop(node, "JSONPostProcessor.compute_concat", "boolProp") ==
             ("true" if policy == "all_concat" else "false")
             and _prop(node, "JSONPostProcessor.defaultValues") == expected_default)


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
    return {"count": len(items), "items": items[:_ITEM_LIMIT]}


def _native_headers(children: ET.Element) -> list[tuple[str, str]]:
    managers = children.findall("HeaderManager")
    if not managers:
        return []
    _require(len(managers) == 1)
    collection = _one(managers[0], "HeaderManager.headers", "collectionProp")
    _require(all(n.tag == "elementProp" and n.get("elementType") == "Header" for n in collection))
    return [(_prop(n, "Header.name"), _prop(n, "Header.value")) for n in collection]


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


def _emitted_body(sampler: ET.Element, method: str, representation: str) -> str:
    raw = _prop(sampler, "HTTPSampler.postBodyRaw", "boolProp")
    args = _one(sampler, "HTTPsampler.Arguments", "elementProp")
    items = _one(args, "Arguments.arguments", "collectionProp")
    _require(all(n.tag == "elementProp" and n.get("elementType") == "HTTPArgument" for n in items))
    for item in items:
        _require(item.get("name") == _prop(item, "Argument.name"))
        _prop(item, "Argument.value")
    if representation == "editable":
        _require(raw == "false" and len(items) > 0 and method in ("GET", "POST"))
        _require(all(n.get("name") for n in items))
        _require(method != "GET" or "?" not in _prop(sampler, "HTTPSampler.path"))
        return "form_arguments" if method == "POST" else "none"
    if raw == "true":
        _require(len(items) == 1 and items[0].get("name") == "" and method in jmeter.BODY_METHODS)
        return "raw"
    _require(raw == "false" and not len(items))
    return "none"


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
    request = _obj(_obj(exchange.raw).get("request"))
    method = _prop(sampler.element, "HTTPSampler.method")
    _require(method in jmeter.METHODS and method == request.get("method"))
    paths = _paths(_text(request.get("url")), _prop(sampler.element, "HTTPSampler.path"),
                   fact.path_slots)
    emitted = _emitted_body(sampler.element, method, rep)
    return {"exchange_id": exchange.id, "import_index": exchange.index, "source_index": index,
            "step_ordinal": fact.step, "group_id": fact.group, "method": method, **paths,
            **({"layout": fact.layout} if fact.layout else {}),
            **_body(exchange, fact, request, emitted, method),
            "argument_representation": rep,
            **_headers(request, sampler.children, fact, emitted != "none"),
            "producers": _summary(fact.producers), "consumers": _summary(fact.consumers),
            "extractors": _summary(fact.extractors),
            "recorded_extraction_checks": _summary(fact.recorded_checks)}


def _page(capture: Capture, facts: dict[str, _Facts], maps: list[_Row], samplers: list[_Sampler],
          indices: list[int] | None, offset: int, limit: int) -> list[JSONValue]:
    _require(len(capture.exchanges) == len(maps) == len(samplers))
    result: list[JSONValue] = []
    remaining = _ROW_BUDGET
    joined = zip(capture.exchanges, maps, samplers, strict=True)
    for i, (exchange, mapping, sampler) in enumerate(joined):
        _require(exchange.index == i)
        row = _row(exchange, facts[exchange.id], sampler, mapping, indices[i] if indices else None)
        if offset <= i < offset + limit and remaining > 0:
            remaining -= len(json.dumps(row, ensure_ascii=True)) + 2
            if remaining >= 0:
                result.append(row)
    return result


def rows(capture: Capture, scenario: _Row, report: _Row, root: ET.Element,
         source_indices: list[int] | None, offset: int, limit: int) -> list[JSONValue]:
    """Validate all joins; resume at offset + len(result). Caller verifies hashes, XML
    bounds, pinned model and any source indices against both HAR byte streams."""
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
        _check_parameter_maps(parameters, report, samplers, root)
        return _page(capture, facts, _request_maps(report), samplers,
                     source_indices, offset, limit)
    except (KeyError, ValueError):
        raise _invalid() from None
