"""Opt-in JMeter 5.5 JSONPath text extraction, isolated from the strict scalar runtime.

JSONManager stringifies objects/arrays and native numbers before we see the value;
duplicate keys, precision and source scalar types do not have strict-runtime parity.
Only canonical integer tokens qualify for unquoted integer output. Number tokens keep
their native spelling and must fit the scalar byte and absolute decimal-scale limits.
Native parser/debug logs, like the JMX and result tree, must be treated as private.
"""

import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import cast

from har2load import jmeter, jmeter_business_runtime, jmeter_extensions, jmeter_runtime
from har2load.domain import JSONValue
from har2load.extraction import MAX_PATH_TOKENS, MAX_SELECTOR_LENGTH
from har2load.jmeter_shared_steps import add_parameters
from har2load.parameters import _IDENTIFIER, MAX_VARIABLES
from har2load.runtime_types import (
    MAX_RUNTIME_FIELD_BYTES,
    MAX_RUNTIME_VALUE_BYTES,
    RuntimePlan,
    RuntimeSlot,
    RuntimeTemplate,
)

type _Row = dict[str, JSONValue]
_SOURCE = "har2load.jsonpath.source"  # Not an allowed model or external-input identifier.
_MISSING = "har2load.jsonpath.missing"
_INVALID = "JMETER_RUNTIME_PLAN_INVALID"
POLICY = "native_jsonpath_text_v1"
_POST = "JSR223PostProcessor"
_PATH = re.compile(r"\$(?:\.[A-Za-z_][A-Za-z0-9_]*|\[(?:0|[1-9][0-9]*)\])+")
_SIBLING = re.compile(r"(.+)_(?:matchNr|[1-9][0-9]*)")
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
    allow_empty: bool
    reset: str
    bindings: tuple[tuple[str, str], ...]  # (exchange, binding)


def _expression(row: _Row) -> str | None:
    if (row.get("area") != "response_body" or row.get("cardinality") != "exactly_one"
            or "occurrence" in row or not isinstance(row.get("allow_empty"), bool)
            or row.get("on_failure") != "mark_error_and_continue"):
        return None
    selector = row.get("selector")
    if not isinstance(selector, dict) or selector.get("dialect") != "json_path_subset_v1":
        return None
    text = selector.get("expression")
    if not isinstance(text, str) or len(text) > MAX_SELECTOR_LENGTH or not _PATH.fullmatch(text):
        return None
    if text.count(".") + text.count("[") > MAX_PATH_TOKENS:
        return None
    # Jayway array indices are Java int, not the unbounded Python model integer.
    return text if all(int(s) <= 2**31 - 1 for s in re.findall(r"\[([0-9]+)\]", text)) else None


def _blocked_names(plan: RuntimePlan, folded: frozenset[str]) -> set[str]:
    names = Counter(cast(str, v["name"]) for v in plan.variables)
    external = {cast(str, s["key"]) for v in plan.variables
                if (s := cast(_Row, v["source"]))["kind"] == "external"}
    all_names = folded | names.keys() | external
    blocked = external | {n for n, count in names.items() if count > 1}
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
    if not _safe_name(name, blocked) or kind not in _TYPES or exchange not in index:
        return None
    if var["initialize"] != {"event": "after_response", "exchange_id": exchange}:
        return None
    reset = cast(str, var["reset"])
    if (var["scope"], reset) not in _RESETS:
        return None
    if not uses or not all(i > index[exchange] and valid for i, _, _, valid in uses):
        return None
    if not (expression := _expression(extractor)):
        return None
    return Candidate(cast(str, var["id"]), name, kind, cast(str, extractor["id"]), exchange,
                     expression, cast(bool, extractor["allow_empty"]), reset,
                     tuple((r, b) for _, r, b, _ in uses))


def _selection(plan: RuntimePlan, reserved_names: frozenset[str]) -> tuple[Candidate, ...]:
    uses, blocked = _uses(plan), _blocked_names(plan, reserved_names)
    index = {r.id: i for i, r in enumerate(plan.requests)}
    extractors = {cast(str, e["id"]): e for e in plan.extractors}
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


def split(plan: RuntimePlan, *, reserved_names: frozenset[str] = frozenset()
          ) -> tuple[RuntimePlan, tuple[Candidate, ...]]:
    """Return a scheduler-only projection. Render fields and validate against the FULL plan."""
    if jmeter_extensions.enabled(plan) or not plan.extractors:
        return plan, ()
    selected = _selection(plan, reserved_names)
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


# The 5.5 extractor uses vars.get(Scope.variable); it never needs access to a failed,
# oversized or undecodable body. Every allowed path has a step, so {} cannot match.
_GUARD = f"""import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
vars.put('{_SOURCE}', '{{}}')
// The extractor maps JSON null to its default. This sentinel cannot be valid UTF-8 data.
vars.put('{_MISSING}', Character.toString(Character.MIN_HIGH_SURROGATE))
if (prev == null || !prev.isSuccessful()) return
def bytes = prev.getResponseData()
def charset = prev.getDataEncodingNoDefault() ?: 'UTF-8'
if (bytes == null || bytes.length > {MAX_RUNTIME_FIELD_BYTES}) return
if (!(charset.toUpperCase(Locale.ROOT) in ['UTF-8', 'UTF8'])) return
try {{
    def text = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes))
    vars.put('{_SOURCE}', text.toString())
}} catch (java.nio.charset.CharacterCodingException ignored) {{ /* keep empty object */ }}
"""

_NUMBER = r"-?(?:0|[1-9][0-9]*+)(?:\.([0-9]++))?(?:[eE]([+-]?[0-9]++))?"
_INTEGER = r"-?(?:0|[1-9][0-9]*+)"


def _marker(c: Candidate) -> str:
    name = "ERROR_" + c.name
    return name if c.value_type == "string" else '"' + name + '"'


def _conversion(c: Candidate) -> str:
    if c.value_type == "string":
        return r"""if (text.indexOf('"') >= 0 || text.indexOf('\\') >= 0 ||
        text.toCharArray().any { (int) it < 32 }) {
        def quoted = groovy.json.JsonOutput.toJson((Object) text)
        text = quoted.substring(1, quoted.length() - 1)
    }
    vars.put(name, text)"""
    if c.value_type == "integer":
        return f"if (!(text ==~ /{_INTEGER}/)) return\n    vars.put(name, text)"
    return f"""def number = text =~ /{_NUMBER}/
    if (!number.matches()) return
    long scale = (number.group(1)?.length() ?: 0) as long
    scale -= Integer.parseInt(number.group(2) ?: '0')
    if (Math.abs(scale) > {MAX_RUNTIME_VALUE_BYTES}) return
    vars.put(name, text)"""


def _formatter(c: Candidate, *, last: bool) -> str:
    cleanup = f"vars.remove('{_SOURCE}')\nvars.remove('{_MISSING}')\n" if last else ""
    empty = "" if c.allow_empty else " || text.isEmpty()"
    return cleanup + f"""def name = args[0]
def text = vars.get(name)
vars.put(name, args[1])
boolean ok = false
try {{
    if (vars.get(name + '_matchNr') != '1' || text == null{empty}) return
    if (text.length() > {MAX_RUNTIME_VALUE_BYTES}) return
    def encoder = java.nio.charset.StandardCharsets.UTF_8.newEncoder()
    def bytes = encoder.encode(java.nio.CharBuffer.wrap(text))
    if (bytes.remaining() > {MAX_RUNTIME_VALUE_BYTES}) return
    {_conversion(c)}
    ok = true
}} catch (java.nio.charset.CharacterCodingException | NumberFormatException ignored) {{
    // Keep the marker on an invalid scalar or exponent.
}} finally {{
    vars.remove(name + '_matchNr')
    if (!ok) log.warn('ERROR_' + name)
}}
"""


def _native(tree: ET.Element, c: Candidate) -> ET.Element:
    label = c.name + " <<< JSON Extractor"
    jmeter_business_runtime._check_name(tree, label)
    node, _ = jmeter._component(tree, "JSONPostProcessor", "JSONPostProcessorGui", label)
    for name, value in (("Sample.scope", "variable"), ("Scope.variable", _SOURCE),
                        ("JSONPostProcessor.referenceNames", c.name),
                        ("JSONPostProcessor.jsonPathExprs", c.expression),
                        ("JSONPostProcessor.match_numbers", "1"),
                        ("JSONPostProcessor.defaultValues", "${" + _MISSING + "}"),
                        ("JSONPostProcessor.compute_concat", False)):
        jmeter._property(node, name, value)
    return node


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


def _reset(tree: ET.Element, candidates: list[Candidate], name: str = "Reset JSON exports"
           ) -> ET.Element:
    # Use a fresh panel. Never append to an unrelated UserParameters supplied by another owner.
    pair = ET.Element("hashTree")
    add_parameters(pair, [(c.name, _marker(c)) for c in candidates])
    jmeter_business_runtime._check_name(tree, name)
    pair[0].set("testname", name)
    tree.extend(pair)
    return pair[0]


def _install(c: Candidate, samplers: dict[str, _Sampler], maps: list[_Row], *,
             start: _Row, reset: ET.Element, guard: ET.Element, last: bool) -> None:
    producer = samplers[c.exchange_id]
    jsr = jmeter_business_runtime._jsr223
    parameters = c.name + " " + _marker(c)
    extractor = _native(producer.tree, c)
    jmeter_business_runtime._check_name(producer.tree, "Format " + c.name)
    formatter = jsr(producer.tree, _POST, "Format " + c.name, parameters, _formatter(c, last=last))
    maps.append(_mapping("extractor", c.extractor_id, {**producer.locator(extractor),
                         "additional_component_paths": [producer.locator(guard)["component_path"]],
                         "additional_request_exchange_ids": [c.exchange_id]}))
    for kind in ("variable", "initialize"):
        maps.append(_mapping(kind, c.variable_id, {**producer.locator(formatter),
                                                   "event": "after_response"}))
    maps.append(_mapping("reset", c.variable_id, {**start, "event": c.reset,
                         "additional_component_paths": [producer.locator(reset)["component_path"]],
                         "additional_request_exchange_ids": [c.exchange_id]}))
    maps.extend(_mapping("binding", b, samplers[r].locator(None)) for r, b in c.bindings)


type _Insert = tuple[ET.Element, list[ET.Element]]
_ACTION = "Flow Control Action"
_START_LABEL = "Reset iteration exports"


def _session(plan: ET.Element, candidates: list[Candidate], starts: dict[str, _Row]) -> _Insert:
    # TestPlan initial variables are copied once per thread, not reapplied each iteration.
    args = plan.find("elementProp[@name='TestPlan.user_defined_variables']/collectionProp")
    if args is None:
        raise jmeter_runtime.RuntimeRejected(_INVALID)
    used = {e.findtext("stringProp[@name='Argument.name']") for e in args}
    pending = []
    for c in candidates:
        if c.name in used:
            raise jmeter_runtime.RuntimeRejected("JMETER_ENVIRONMENT_NAME_COLLISION")
        entry = ET.Element("elementProp", name=c.name, elementType="Argument")
        for key, text in (("name", c.name), ("value", _marker(c)), ("metadata", "=")):
            jmeter._property(entry, "Argument." + key, text)
        pending.append(entry)
        starts[c.variable_id] = {"component_path": [plan.attrib["testname"]],
            "element_type": plan.tag, "extraction_policy": POLICY,
            "property_name": "TestPlan.user_defined_variables", "argument_name": c.name}
    return args, pending


def _action(debug: ET.Element) -> tuple[ET.Element, ET.Element, bool]:
    if len(debug) >= 2 and debug[0].tag == "TestAction" and debug[0].get("testname") == _ACTION:
        return debug[1], ET.Element("hashTree"), False
    jmeter_business_runtime._check_name(debug, _ACTION)
    pending = ET.Element("hashTree")
    action, children = jmeter._component(pending, "TestAction", "TestActionGui", _ACTION)
    jmeter._property(action, "ActionProcessor.action", "1", "intProp")
    jmeter._property(action, "ActionProcessor.target", "0", "intProp")
    jmeter._property(action, "ActionProcessor.duration", "0")
    return children, pending, True


def _iteration(root: ET.Element, candidates: list[Candidate], starts: dict[str, _Row]) -> _Insert:
    group = next(root.iter("ThreadGroup"))
    top = root[0][1]
    debug = top[list(top).index(group) + 1]
    children, pending, created = _action(debug)
    jmeter_business_runtime._check_name(children, _START_LABEL)
    panel = _reset(children if created else pending, candidates, _START_LABEL)
    path: list[JSONValue] = [root[0][0].attrib["testname"], group.attrib["testname"],
                             _ACTION, panel.attrib["testname"]]
    for c in candidates:
        starts[c.variable_id] = {"component_path": list(path), "element_type": panel.tag,
                                 "extraction_policy": POLICY}
    # In a mixed business plan, the native reset runs before other startup processors.
    return (debug if created else children), list(pending)


def _startup(root: ET.Element, selection: tuple[Candidate, ...],
             producer_count: int) -> dict[str, _Row]:
    starts: dict[str, _Row] = {}
    inserts = []
    if sessions := [c for c in selection if c.reset == "session_start"]:
        inserts.append(_session(root[0][0], sessions, starts))
    if iterations := [c for c in selection if c.reset == "iteration_start"]:
        inserts.append(_iteration(root, iterations, starts))
    # Each producer: reset panel skeleton + guard. Each export: two rows + formatter + extractor.
    added = (6 + 7) * producer_count + (2 + 7 + 9) * len(selection)
    added += sum(1 for _, nodes in inserts for n in nodes for _ in n.iter())
    if sum(1 for _ in root.iter()) + added > jmeter.MAX_DOCUMENT_NODES:
        raise jmeter_runtime.RuntimeRejected("JMETER_OUTPUT_LIMIT")
    for parent, nodes in inserts:
        parent[0:0] = nodes
    return starts


def attach(root: ET.Element, full_plan: RuntimePlan, selection: tuple[Candidate, ...],
           maps: list[_Row]) -> None:
    """Append to generated sampler branches, before private exchange comments are finalized."""
    if not selection:
        return
    samplers = _samplers(root, maps)
    if samplers.keys() != {r.id for r in full_plan.requests}:
        raise jmeter_runtime.RuntimeRejected(_INVALID)
    grouped: defaultdict[str, list[Candidate]] = defaultdict(list)
    for c in selection:
        grouped[c.exchange_id].append(c)
    starts = _startup(root, selection, len(grouped))
    for exchange, candidates in grouped.items():
        tree = samplers[exchange].tree
        reset = _reset(tree, candidates)
        jmeter_business_runtime._check_name(tree, "Read JSON source")
        guard = jmeter_business_runtime._jsr223(tree, _POST, "Read JSON source", "", _GUARD)
        for c in candidates:
            _install(c, samplers, maps, start=starts[c.variable_id], reset=reset, guard=guard,
                     last=c is candidates[-1])
