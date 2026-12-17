"""Lower eligible scalar bindings to main-sample native extractors.

This is native text substitution, not strict type, uniqueness or JSON escaping
validation. No executable helpers or lifecycle resets implement this policy.
"""

import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import cast

from har2load import (
    extractor_chain,
    jmeter,
    jmeter_business_runtime,
    jmeter_runtime,
    jmeter_text_extractor,
)
from har2load.domain import Har2LoadError, JSONValue
from har2load.extraction import MAX_PATH_TOKENS, MAX_SELECTOR_LENGTH
from har2load.jmeter_native_runtime import safe_name
from har2load.jsonpath_filter import (
    CANDIDATES_DIALECT,
    FILTER_DIALECT,
    is_candidate_path,
    is_native_filter,
)
from har2load.parameters import MAX_VARIABLES
from har2load.runtime_types import RuntimePlan, RuntimeSlot

type _Row = dict[str, JSONValue]
_INVALID = "JMETER_RUNTIME_PLAN_INVALID"
POLICY = "native_jsonpath_main_v2"
_PATH = re.compile(r"\$(?:\.[A-Za-z_][A-Za-z0-9_]*|\[(?:0|[1-9][0-9]*)\])+")
_SIBLING = re.compile(r"(.+)_(?:matchNr|[1-9][0-9]*)")
_GROUP = re.compile(r"(.+)_g[0-9]*")
_CONCAT = "all_concat"
_ALL = "_ALL"
_MATCH_NUMBERS = {"exactly_one": 1, "random_one": 0, _CONCAT: -1}
_TYPES = frozenset({"string", "integer", "number"})
_RESETS = (("session", "session_start"), ("iteration", "iteration_start"))
type _Use = tuple[int, str, str, str]  # index, exchange, binding, supported field encoding


@dataclass(frozen=True)
class Candidate:
    variable_id: str
    name: str
    value_type: str
    extractor_id: str
    exchange_id: str
    expression: str
    bindings: tuple[tuple[str, str], ...]  # (exchange, binding)
    selection_policy: str
    text_selector: jmeter_text_extractor.Selector | None = None
    json_marker: bool = False
    input_name: str | None = None
    jmespath: bool = False
    inner_marker: bool = False

    @property
    def component_type(self) -> str:
        if self.jmespath:
            return "JMESPathExtractor"
        return self.text_selector.component if self.text_selector else "JSONPostProcessor"

    @property
    def extraction_policy(self) -> str:
        if self.jmespath:
            return "native_jmespath_v1"
        if self.input_name:
            return "native_variable_scope_v1"
        return jmeter_text_extractor.POLICIES[self.component_type] if self.text_selector else POLICY

    @property
    def random_one(self) -> bool:
        return self.selection_policy == "random_one"

    @property
    def reference_name(self) -> str:
        return self.name.removesuffix(_ALL) if self.selection_policy == _CONCAT else self.name


def _failure_supported(row: _Row) -> bool:
    if row.get("cardinality") == _CONCAT:
        return row.get("allow_empty") is False and row.get("on_failure") == "native_concat"
    return isinstance(row.get("allow_empty"), bool) and (
        row.get("on_failure") == "mark_error_and_continue")


def _expression(row: _Row) -> str | None:
    if (row.get("area") != "response_body"
            or row.get("cardinality") not in ("exactly_one", "random_one", _CONCAT)
            or "occurrence" in row or not _failure_supported(row)):
        return None
    selector = row.get("selector")
    if not isinstance(selector, dict):
        return None
    text = selector.get("expression")
    if not isinstance(text, str) or len(text) > MAX_SELECTOR_LENGTH:
        return None
    if row["cardinality"] in ("random_one", _CONCAT):
        valid = selector.get("dialect") == CANDIDATES_DIALECT and is_candidate_path(text)
        return text if valid else None
    if selector.get("dialect") == FILTER_DIALECT:
        return text if is_native_filter(text) else None
    if selector.get("dialect") != "json_path_subset_v1" or not _PATH.fullmatch(text):
        return None
    if text.count(".") + text.count("[") > MAX_PATH_TOKENS:
        return None
    # Jayway array indices are Java int, not the unbounded Python model integer.
    return text if all(int(s) <= 2**31 - 1 for s in re.findall(r"\[([0-9]+)\]", text)) else None


def _concat_bases(plan: RuntimePlan) -> set[str]:
    concat_ids = {cast(str, e["id"]) for e in plan.extractors if e.get("cardinality") == _CONCAT}
    exports = (cast(str, v["name"]) for v in plan.variables
               if cast(_Row, v["source"]).get("extractor_id") in concat_ids)
    return {name.removesuffix(_ALL) for name in exports if name.endswith(_ALL)}


def _family_collisions(plan: RuntimePlan, all_names: set[str]) -> set[str]:
    # The model names the export; the hidden native reference is a writer too.
    bases = _concat_bases(plan)
    header_ids = {e["id"] for e in plan.extractors if e.get("area") == "response_headers"
                  or cast(_Row, e["selector"]).get("dialect") in (
                      extractor_chain.QUERY, extractor_chain.WORD)}
    header_names = {v["name"] for v in plan.variables
                    if cast(_Row, v["source"]).get("extractor_id") in header_ids}
    blocked = bases & all_names
    all_names |= bases
    for base in bases:
        if base.endswith(_ALL) and (parent := base.removesuffix(_ALL)) in all_names:
            blocked.update((base, parent))
    for name in all_names:
        if (match := _SIBLING.fullmatch(name)) and match[1] in all_names:
            blocked.update((name, match[1]))
        if (match := _GROUP.fullmatch(name)) and match[1] in header_names:
            blocked.update((name, match[1]))
    return blocked


def _blocked_names(plan: RuntimePlan, folded: frozenset[str]) -> set[str]:
    names = Counter(cast(str, v["name"]) for v in plan.variables)
    external = {cast(str, s["key"]) for v in plan.variables
                if (s := cast(_Row, v["source"]))["kind"] == "external"}
    duplicates = {n for n, count in names.items() if count > 1}
    return external | duplicates | _family_collisions(plan, set(folded) | names.keys() | external)


def _safe_name(name: str, blocked: set[str]) -> bool:
    return name not in blocked and safe_name(name)


def _eligible_export(name: str, kind: str, cardinality: JSONValue, blocked: set[str]) -> bool:
    if kind not in _TYPES | {"boolean"} or not _safe_name(name, blocked):
        return False
    return cardinality != _CONCAT or (kind == "string" and name.endswith(_ALL)
                                      and _safe_name(name.removesuffix(_ALL), blocked))


def _uses(plan: RuntimePlan) -> dict[str, list[_Use]]:
    uses: defaultdict[str, list[_Use]] = defaultdict(list)
    for index, request in enumerate(plan.requests):
        for area, template in enumerate(jmeter_runtime.templates(request)):
            body = request.body is not None and area == 1 + len(request.headers)
            for slot in template.parts:
                if isinstance(slot, RuntimeSlot):
                    valid = (slot.encoding in {"json", "inner_json", "text", "form"} if body else
                             area == 0 and slot.encoding in {"path", "form"})
                    uses[slot.variable_id].append((index, request.id, slot.binding_id,
                                                   slot.encoding if valid else ""))
    return uses


def _placement_ok(var: _Row, exchange: str, index: dict[str, int], uses: list[_Use]) -> bool:
    return (exchange in index and (var["scope"], var["reset"]) in _RESETS
            and var["initialize"] == {"event": "after_response", "exchange_id": exchange}
            and all(i > index[exchange] and field for i, _, _, field in uses))


def _candidate(var: _Row, extractor: _Row, index: dict[str, int],
               uses: list[_Use], blocked: set[str], names: dict[str, str]) -> Candidate | None:
    name, kind = cast(str, var["name"]), cast(str, var["value_type"])
    exchange, policy = cast(str, extractor["exchange_id"]), extractor.get("cardinality")
    if not _eligible_export(name, kind, policy, blocked) or not _placement_ok(
            var, exchange, index, uses):
        return None
    fields = {field for _, _, _, field in uses}
    if policy == _CONCAT and "inner_json" in fields:
        return None  # The native _ALL sibling does not receive a failure marker.
    if kind == "boolean" and fields != {"inner_json"}:
        return None
    if kind != "string" and fields & {"json", "inner_json"} and len(fields) != 1:
        return None  # The quoted numeric failure marker cannot serve a second, raw consumer.
    expression, text = _expression(extractor), jmeter_text_extractor.lower(extractor, kind)
    selector = cast(_Row, extractor["selector"])
    input_name = None
    if selector.get("dialect") in extractor_chain.DIALECTS:
        if selector.get("document") and uses:
            return None
        if "variable_id" in selector:
            input_name = names[cast(str, selector["variable_id"])]
        if selector["dialect"] in (extractor_chain.JSON, extractor_chain.JMES):
            expression = extractor_chain.expression(selector, names)
        if selector["dialect"] == extractor_chain.WORD:
            text = jmeter_text_extractor._regex(extractor_chain.word_pattern(selector),
                                                 1, headers=False)
    if expression is None and text is None:
        return None
    return Candidate(cast(str, var["id"]), name, kind, cast(str, extractor["id"]), exchange,
                     expression or "", tuple((r, b) for _, r, b, _ in uses),
                     cast(str, policy), text, "json" in fields and kind != "string", input_name,
                     selector["dialect"] == extractor_chain.JMES,
                     "inner_json" in fields and kind != "string")


def _selection(plan: RuntimePlan, reserved_names: frozenset[str]) -> tuple[Candidate, ...]:
    uses, blocked = _uses(plan), _blocked_names(plan, reserved_names)
    index = {r.id: i for i, r in enumerate(plan.requests)}
    extractors = {cast(str, e["id"]): e for e in plan.extractors}
    if len(extractors) != len(plan.extractors):
        raise jmeter_runtime.RuntimeRejected(_INVALID)
    owners: defaultdict[str, list[_Row]] = defaultdict(list)
    for var in plan.variables:
        source = cast(_Row, var["source"])
        if source["kind"] == "extracted":
            owners[cast(str, source["extractor_id"])].append(var)
    selected = []
    names = {cast(str, v["id"]): cast(str, v["name"]) for v in plan.variables}
    sequence = list(owners)
    if any(cast(_Row, e["selector"]).get("dialect") in extractor_chain.DIALECTS
           for e in plan.extractors):
        try:
            sequence = extractor_chain.ordered(extractors, plan.variables, index)
        except (Har2LoadError, KeyError):
            raise jmeter_runtime.RuntimeRejected(_INVALID) from None
    for identifier in sequence:
        rows = owners[identifier]
        if len(rows) == 1 and identifier in extractors:
            var = rows[0]
            row = _candidate(var, extractors[identifier], index,
                             uses.get(cast(str, var["id"]), []), blocked, names)
            if row:
                selected.append(row)
    return tuple(selected)


def select(plan: RuntimePlan, *, reserved_names: frozenset[str] = frozenset(),
           excluded_ids: frozenset[str] = frozenset()) -> tuple[Candidate, ...]:
    """Select native writers without constructing an alternative scheduler or plan."""
    selected = tuple(c for c in _selection(plan, reserved_names)
                     if c.variable_id not in excluded_ids)
    if len(selected) > MAX_VARIABLES:
        raise jmeter_runtime.RuntimeRejected("JMETER_OUTPUT_LIMIT")
    return selected


def _properties(c: Candidate) -> tuple[tuple[str, str | bool], ...]:
    scope = (("Sample.scope", "variable"), ("Scope.variable", c.input_name)) if c.input_name else ()
    if c.text_selector is not None:
        return (*scope, *c.text_selector.properties(c.name))
    marker = "ERROR_" + c.reference_name
    if c.inner_marker:
        marker = r'\"' + marker + r'\"'
    elif c.json_marker:
        marker = f'"{marker}"'
    if c.jmespath:
        return (*scope, ("JMESExtractor.referenceName", c.reference_name),
                ("JMESExtractor.jmesPathExpr", c.expression),
                ("JMESExtractor.matchNumber", str(_MATCH_NUMBERS[c.selection_policy])),
                ("JMESExtractor.defaultValue", marker))
    return (*scope, ("JSONPostProcessor.referenceNames", c.reference_name),
            ("JSONPostProcessor.jsonPathExprs", c.expression),
            ("JSONPostProcessor.match_numbers", str(_MATCH_NUMBERS[c.selection_policy])),
            ("JSONPostProcessor.defaultValues", marker),
            ("JSONPostProcessor.compute_concat", c.selection_policy == _CONCAT))


@dataclass(frozen=True)
class _Sampler:
    tree: ET.Element
    path: list[str]
    exchange: str

    def locator(self, element: ET.Element | None, policy: str) -> _Row:
        path = self.path if element is None else [*self.path, element.attrib["testname"]]
        return {"component_path": cast(JSONValue, path), "request_exchange_id": self.exchange,
                "element_type": element.tag if element is not None else "HTTPSamplerProxy",
                "extraction_policy": policy}


def _samplers(root: ET.Element, maps: list[_Row]) -> dict[str, _Sampler]:
    locations = {cast(str, m["entity_id"]): cast(_Row, m["locator"]) for m in maps
                 if m["kind"] == "request"}
    result = {}
    for branch in root.iter("hashTree"):
        for node, tree in zip(branch[::2], branch[1::2], strict=True):
            if node.tag == "HTTPSamplerProxy":
                key = node.findtext("stringProp[@name='TestPlan.comments']", "")
                if key not in locations or key in result:
                    raise jmeter_runtime.RuntimeRejected(_INVALID)
                result[key] = _Sampler(tree, cast(list[str], locations[key]["component_path"]), key)
    return result


def _mapping(kind: str, identifier: str, locator: _Row) -> _Row:
    return {"kind": kind, "entity_id": identifier, "target": "jmeter", "artifact": jmeter.ARTIFACT,
            "locator": locator}


def _check_udv_names(root: ET.Element, selection: tuple[Candidate, ...]) -> None:
    # Other schedulers may have already installed native thread variables in the Test Plan.
    entries = root.findall(".//TestPlan/elementProp[@name='TestPlan.user_defined_variables']/"
                           "collectionProp/elementProp/stringProp[@name='Argument.name']")
    entries.extend(root.findall("./hashTree/hashTree/Arguments/collectionProp/elementProp/"
                                "stringProp[@name='Argument.name']"))
    existing = {entry.text for entry in entries if entry.text}
    parents = {m[1] for n in existing if (m := _SIBLING.fullmatch(n))}
    group_parents = {m[1] for n in existing if (m := _GROUP.fullmatch(n))}
    if any(c.name in existing or c.reference_name in existing or c.reference_name in parents
           or (c.component_type == jmeter_text_extractor.HEADER and c.name in group_parents)
           for c in selection):
        raise jmeter_runtime.RuntimeRejected("JMETER_ENVIRONMENT_NAME_COLLISION")


def _selection_locator(c: Candidate) -> _Row:
    if c.text_selector:
        return {"selection_policy": c.selection_policy,
                "match_number": c.text_selector.match_number}
    if c.selection_policy != _CONCAT:
        return {}
    return {"selection_policy": _CONCAT, "match_number": _MATCH_NUMBERS[_CONCAT],
            "reference_name": c.reference_name, "export_name": c.name}


def _install(c: Candidate, samplers: dict[str, _Sampler], maps: list[_Row]) -> None:
    producer = samplers[c.exchange_id]
    default = "JSON JMESPath Extractor" if c.jmespath else "JSON Extractor"
    label = c.name + " <<< " + jmeter_text_extractor.LABELS.get(c.component_type, default)
    jmeter_business_runtime._check_name(producer.tree, label)
    extractor, _ = jmeter._component(producer.tree, c.component_type, c.component_type + "Gui",
                                     label)
    for key, value in _properties(c):
        jmeter._property(extractor, key, value)
    details = _selection_locator(c)
    loc = {**producer.locator(extractor, c.extraction_policy), **details}
    if c.random_one:
        loc.update(selection_policy="random_one", match_number=0)
    maps.append(_mapping("extractor", c.extractor_id, loc))
    for kind in ("variable", "initialize"):
        maps.append(_mapping(kind, c.variable_id, {**loc, "event": "after_response"}))
    for r, b in c.bindings:
        maps.append(_mapping("binding", b, {**samplers[r].locator(None, c.extraction_policy),
                                            **details}))


def attach(root: ET.Element, full_plan: RuntimePlan, selection: tuple[Candidate, ...],
           maps: list[_Row]) -> None:
    """Append to generated sampler branches, before private exchange comments are finalized."""
    if not selection:
        return
    _check_udv_names(root, selection)
    samplers = _samplers(root, maps)
    if samplers.keys() != {r.id for r in full_plan.requests}:
        raise jmeter_runtime.RuntimeRejected(_INVALID)
    # Each processor adds its component, paired hashTree and direct XML properties.
    added = sum(2 + len(_properties(c)) for c in selection)
    if sum(1 for _ in root.iter()) + added > jmeter.MAX_DOCUMENT_NODES:
        raise jmeter_runtime.RuntimeRejected("JMETER_OUTPUT_LIMIT")
    for candidate in selection:
        _install(candidate, samplers, maps)
