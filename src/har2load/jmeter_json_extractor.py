"""Lower eligible scalar bindings to main-sample native JSON extractors.

This is native text substitution, not strict type, uniqueness or JSON escaping
validation. No executable helpers or lifecycle resets implement this policy.
"""

import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import cast

from har2load import jmeter, jmeter_business_runtime, jmeter_extensions, jmeter_runtime
from har2load.domain import JSONValue
from har2load.extraction import MAX_PATH_TOKENS, MAX_SELECTOR_LENGTH
from har2load.jsonpath_filter import (
    CANDIDATES_DIALECT,
    FILTER_DIALECT,
    is_candidate_path,
    is_native_filter,
)
from har2load.parameters import _IDENTIFIER, MAX_VARIABLES
from har2load.runtime_types import RuntimePlan, RuntimeSlot, RuntimeTemplate

type _Row = dict[str, JSONValue]
_INVALID = "JMETER_RUNTIME_PLAN_INVALID"
POLICY = "native_jsonpath_main_v2"
_PATH = re.compile(r"\$(?:\.[A-Za-z_][A-Za-z0-9_]*|\[(?:0|[1-9][0-9]*)\])+")
_SIBLING = re.compile(r"(.+)_(?:matchNr|[1-9][0-9]*)")
_CONCAT = "all_concat"
_ALL = "_ALL"
_MATCH_NUMBERS = {"exactly_one": 1, "random_one": 0, _CONCAT: -1}
_TYPES = frozenset({"string", "integer", "number"})
_RESETS = (("session", "session_start"), ("iteration", "iteration_start"))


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


def _blocked_names(plan: RuntimePlan, folded: frozenset[str]) -> set[str]:
    names = Counter(cast(str, v["name"]) for v in plan.variables)
    external = {cast(str, s["key"]) for v in plan.variables
                if (s := cast(_Row, v["source"]))["kind"] == "external"}
    all_names = folded | names.keys() | external
    blocked = external | {n for n, count in names.items() if count > 1}
    # The model names the export; the hidden native reference is a writer too.
    bases = _concat_bases(plan)
    blocked.update(bases & all_names)
    all_names |= bases
    for base in bases:
        if base.endswith(_ALL) and (parent := base.removesuffix(_ALL)) in all_names:
            blocked.update((base, parent))
    for name in all_names:
        if (match := _SIBLING.fullmatch(name)) and match[1] in all_names:
            blocked.update((name, match[1]))
    return blocked


def _safe_name(name: str, blocked: set[str]) -> bool:
    # Includes possible custom service aliases even before the UDV panels exist.
    return bool(_IDENTIFIER.fullmatch(name) and name not in blocked
                and name not in {"encoding", "protocol", "START_HMS", "START_YMD"}
                and not name.startswith(("__", "H2L_", "COOKIE_"))
                and not name.endswith(("Protocol", "Host", "Port", "PortSuffix"))
                and not re.fullmatch(r"userAgent[0-9]*", name))


def _eligible_export(name: str, kind: str, cardinality: JSONValue, blocked: set[str]) -> bool:
    if kind not in _TYPES or not _safe_name(name, blocked):
        return False
    return cardinality != _CONCAT or (kind == "string" and name.endswith(_ALL)
                                      and _safe_name(name.removesuffix(_ALL), blocked))


def _uses(plan: RuntimePlan) -> dict[str, list[tuple[int, str, str, bool]]]:
    uses: defaultdict[str, list[tuple[int, str, str, bool]]] = defaultdict(list)
    for index, request in enumerate(plan.requests):
        for area, template in enumerate(jmeter_runtime.templates(request)):
            body = request.body is not None and area == 1 + len(request.headers)
            for slot in template.parts:
                if isinstance(slot, RuntimeSlot):
                    uses[slot.variable_id].append((index, request.id, slot.binding_id,
                                                   body and slot.encoding == "json"))
    return uses


def _candidate(var: _Row, extractor: _Row, index: dict[str, int],
               uses: list[tuple[int, str, str, bool]], blocked: set[str]) -> Candidate | None:
    name, kind = cast(str, var["name"]), cast(str, var["value_type"])
    exchange = cast(str, extractor["exchange_id"])
    policy = extractor.get("cardinality")
    if exchange not in index or not _eligible_export(name, kind, policy, blocked):
        return None
    if var["initialize"] != {"event": "after_response", "exchange_id": exchange}:
        return None
    reset = cast(str, var["reset"])
    if (var["scope"], reset) not in _RESETS:
        return None
    if not all(i > index[exchange] and valid for i, _, _, valid in uses):
        return None
    if not (expression := _expression(extractor)):
        return None
    return Candidate(cast(str, var["id"]), name, kind, cast(str, extractor["id"]), exchange,
                     expression, tuple((r, b) for _, r, b, _ in uses),
                     cast(str, policy))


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
    for identifier, rows in owners.items():
        if len(rows) == 1 and identifier in extractors:
            var = rows[0]
            row = _candidate(var, extractors[identifier], index,
                             uses.get(cast(str, var["id"]), []), blocked)
            if row:
                selected.append(row)
    return tuple(selected)


def split(plan: RuntimePlan, *, reserved_names: frozenset[str] = frozenset(),
          strict_ids: frozenset[str] = frozenset()
          ) -> tuple[RuntimePlan, tuple[Candidate, ...]]:
    """Return a scheduler-only projection. Render fields and validate against the FULL plan."""
    if jmeter_extensions.enabled(plan) or not plan.extractors:
        return plan, ()
    selected = tuple(c for c in _selection(plan, reserved_names) if c.variable_id not in strict_ids)
    if not selected:
        return plan, ()
    if len(selected) > MAX_VARIABLES:
        raise jmeter_runtime.RuntimeRejected("JMETER_OUTPUT_LIMIT")
    ids, extractors = {c.variable_id for c in selected}, {c.extractor_id for c in selected}

    def body(t: RuntimeTemplate | None) -> RuntimeTemplate | None:
        return RuntimeTemplate(tuple(p for p in t.parts if isinstance(p, str)
                                     or p.variable_id not in ids)) if t is not None else None

    return replace(plan, variables=tuple(v for v in plan.variables if v["id"] not in ids),
                   extractors=tuple(e for e in plan.extractors if e["id"] not in extractors),
                   requests=tuple(replace(r, body=body(r.body)) for r in plan.requests)), selected


def _properties(c: Candidate) -> tuple[tuple[str, str | bool], ...]:
    marker = "ERROR_" + c.reference_name
    return (("JSONPostProcessor.referenceNames", c.reference_name),
            ("JSONPostProcessor.jsonPathExprs", c.expression),
            ("JSONPostProcessor.match_numbers", str(_MATCH_NUMBERS[c.selection_policy])),
            ("JSONPostProcessor.defaultValues",
             f'"{marker}"' if c.bindings and c.value_type != "string" else marker),
            ("JSONPostProcessor.compute_concat", c.selection_policy == _CONCAT))


@dataclass(frozen=True)
class _Sampler:
    tree: ET.Element
    path: list[str]
    exchange: str

    def locator(self, element: ET.Element | None) -> _Row:
        path = self.path if element is None else [*self.path, element.attrib["testname"]]
        return {"component_path": cast(JSONValue, path), "request_exchange_id": self.exchange,
                "element_type": element.tag if element is not None else "HTTPSamplerProxy",
                "extraction_policy": POLICY}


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
    existing = {entry.text for entry in entries if entry.text}
    parents = {m[1] for n in existing if (m := _SIBLING.fullmatch(n))}
    if any(c.name in existing or (c.selection_policy == _CONCAT
           and (c.reference_name in existing or c.reference_name in parents)) for c in selection):
        raise jmeter_runtime.RuntimeRejected("JMETER_ENVIRONMENT_NAME_COLLISION")


def _concat_locator(c: Candidate) -> _Row:
    if c.selection_policy != _CONCAT:
        return {}
    return {"selection_policy": _CONCAT, "match_number": _MATCH_NUMBERS[_CONCAT],
            "reference_name": c.reference_name, "export_name": c.name}


def _install(c: Candidate, samplers: dict[str, _Sampler], maps: list[_Row]) -> None:
    producer = samplers[c.exchange_id]
    label = c.name + " <<< JSON Extractor"
    jmeter_business_runtime._check_name(producer.tree, label)
    extractor, _ = jmeter._component(producer.tree, "JSONPostProcessor", "JSONPostProcessorGui",
                                     label)
    for key, value in _properties(c):
        jmeter._property(extractor, key, value)
    concat = _concat_locator(c)
    loc = {**producer.locator(extractor), **concat}
    if c.random_one:
        loc.update(selection_policy="random_one", match_number=0)
    maps.append(_mapping("extractor", c.extractor_id, loc))
    for kind in ("variable", "initialize"):
        maps.append(_mapping(kind, c.variable_id, {**loc, "event": "after_response"}))
    maps.extend(_mapping("binding", b, {**samplers[r].locator(None), **concat})
                for r, b in c.bindings)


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
    added = len(selection) * (2 + len(_properties(selection[0])))
    if sum(1 for _ in root.iter()) + added > jmeter.MAX_DOCUMENT_NODES:
        raise jmeter_runtime.RuntimeRejected("JMETER_OUTPUT_LIMIT")
    for candidate in selection:
        _install(candidate, samplers, maps)
