"""Bounded While conditions and decision samplers for verified polling spans."""

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import cast

from har2load import jmeter, jmeter_udv_groups, poll_conditions, polling, row_loop_model
from har2load.domain import JSONValue
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.jmeter_row_loops import _counter
from har2load.polling import Row

_MARKER = f"stringProp[@name='{EXCHANGE_PROPERTY}']"
_MISMATCH = "JMETER_POLLING_TEMPLATE_MISMATCH"
_LAST = "${JMeterThread.last_sample_ok}"


@dataclass(frozen=True)
class _Status:
    reference: str
    default: str
    token: str


def _status(spec: Row, occupied: set[str], version: str | None) -> _Status | None:
    token = polling.simple_status(spec)
    if token is None:
        return None
    name = str(spec["name"])
    if version:
        ref = name + "Status"
        if ref in occupied or (version == "0.30.0a2" and name + "Limit" in occupied):
            return None
        return _Status(ref, "_NO_MATCH_", token)
    ref = name[0].lower() + name[1:] + "Status"
    default = "ERROR_" + ref
    if ref in occupied or token == default:
        return None
    occupied.add(ref)
    return _Status(ref, default, token)


def _historical_reset(anchor: ET.Element, spec: Row, status: _Status | None) -> None:
    # Byte-for-byte review of 0.30.0a1/a2 only.
    name = str(spec["name"])
    node, _ = jmeter._component(anchor, "UserParameters", "UserParametersGui",
                                "Reset " + name + " polling")
    keys = ET.SubElement(node, "collectionProp", name="UserParameters.names")
    values = ET.SubElement(node, "collectionProp", name="UserParameters.thread_values")
    user = ET.SubElement(values, "collectionProp", name="0")
    if status is not None:
        jmeter._property(keys, "0", status.reference)
        jmeter._property(user, "0", status.default)
        jmeter._property(keys, "1", str(spec["counter"]))
        jmeter._property(user, "1", "0")
    else:
        jmeter._property(keys, "0", name + "State")
        jmeter._property(user, "0", "pending")
    jmeter._property(node, "UserParameters.per_iteration", False)


def _jmes(tree: ET.Element, name: str, expr: str, source: str = "") -> None:
    node, _ = jmeter._component(tree, "JMESPathExtractor", "JMESPathExtractorGui",
                                name + " <<< JSON JMESPath Extractor")
    if source:
        jmeter._property(node, "Sample.scope", "variable")
        jmeter._property(node, "Scope.variable", source)
    for key, value in (("referenceName", name), ("jmesPathExpr", expr), ("matchNumber", "1"),
                       ("defaultValue", "invalid")):
        jmeter._property(node, "JMESExtractor." + key, value)


def _predicate(tree: ET.Element, name: str, condition: JSONValue) -> None:
    kind, expr = poll_conditions.native(condition)
    if kind == "jmespath":
        _jmes(tree, name, expr)
        return
    node, _ = jmeter._component(tree, "RegexExtractor", "RegexExtractorGui",
                                name + " <<< Regular Expression Extractor")
    for key, value in (("refname", name), ("useHeaders", "code" if kind == "code" else "false"),
                       ("regex", expr), ("template", "true"), ("match_number", "1"),
                       ("default", "false")):
        jmeter._property(node, "RegexExtractor." + key, value)


def _branch_for(flag: str, outcome: str) -> str:
    value = "'${" + flag + "}'"
    return f"{value} == 'true' && '{outcome}' || {value} != 'false' && 'invalid' || "


def _assertion(tree: ET.Element, name: str, rows: list[str], *, codes: bool,
               separate: bool = False) -> None:
    label = " allowed HTTP codes" if codes else " pending or complete"
    node, _ = jmeter._component(tree, "ResponseAssertion", "AssertionGui", name + label)
    if not codes:
        jmeter._property(node, "Assertion.scope", "variable")
        jmeter._property(node, "Scope.variable", name + "State")
    field = "Assertion.response_code" if codes else "Assertion.response_data"
    jmeter._property(node, "Assertion.test_field", field)
    jmeter._property(node, "Assertion.assume_success", codes)
    # ResponseAssertion: CONTAINS | OR = 2 | 32; MATCH = 1.
    jmeter._property(node, "Assertion.test_type", "34" if separate else "1", "intProp")
    # The misspelling is part of JMeter's native save format.
    patterns = ET.SubElement(node, "collectionProp", name="Asserion.test_strings")
    for i, pattern in enumerate(rows):
        jmeter._property(patterns, str(i), pattern)


def _decision(tree: ET.Element, spec: Row, status: _Status | None, historical: bool) -> None:
    name = str(spec["name"])
    if status is not None:
        node, _ = jmeter._component(tree, "JSONPostProcessor", "JSONPostProcessorGui",
                                    status.reference + " <<< JSON Extractor")
        path = str(cast(Row, spec["until"])["path"])
        for key, value in (("referenceNames", status.reference), ("jsonPathExprs", path),
                           ("match_numbers", "1"), ("defaultValues", status.default)):
            jmeter._property(node, "JSONPostProcessor." + key, value)
        jmeter._property(node, "JSONPostProcessor.compute_concat", False)
    else:
        _predicates(tree, spec, historical)
    # This explicitly authorized override must precede any business assertion.
    if "allowed_http_codes" in spec:
        codes = cast(list[JSONValue], spec["allowed_http_codes"])
        if historical:
            extra = "4[0-9][0-9]" if "4xx" in codes else "|".join(map(str, codes[1:]))
            _assertion(tree, name, ["^(?:2[0-9][0-9]|" + extra + ")$"], codes=True)
        else:
            rows = [str(c) if type(c) is int else "^" + str(c)[0] + "[0-9][0-9]$" for c in codes]
            _assertion(tree, name, rows, codes=True, separate=True)
    if spec.get("assert_outcome"):
        _assertion(tree, name, ["^(?:pending|complete)$"], codes=False)


def _index(spec: Row) -> str:
    return "__jm__WC_" + str(spec["name"]) + "__idx"


def _predicates(tree: ET.Element, spec: Row, historical: bool) -> None:
    name = str(spec["name"])
    _predicate(tree, name + "Done", spec["until"])
    failure = ""
    if "fail_when" in spec:
        _predicate(tree, name + "Failed", spec["fail_when"])
        failure = _branch_for(name + "Failed", "failed")
    if not historical and not spec.get("assert_outcome"):
        return
    # The strict assertion runs after the sampler, while the built-in index
    # is still zero-based. Completion on the final attempt beats timeout.
    if historical:
        source = str(spec["counter"])
        limit = "`${" + name + "MaxAttempts}`"
    else:
        source = _index(spec)
        limit = "`${__intSum(${" + name + "MaxAttempts},-1)}`"
    expr = (failure + _branch_for(name + "Done", "complete")
            + f"@ < {limit} && 'pending' || 'timeout'")
    _jmes(tree, name + "State", expr, source)


def _historical_condition(spec: Row, status: _Status | None) -> str:
    name = str(spec["name"])
    condition = f"${{__regexFunction(^pending$,{_LAST},1,,false,{name}Continue,{name}State)}}"
    if status is not None:
        # Match the counter limit or stop token; otherwise propagate the last HTTP result.
        # Never interpolate a response in a pattern or function argument.
        limit = f"^(?:${{{name}MaxAttempts}}|{polling.MAX_ATTEMPTS})$"
        retry = f"${{__regexFunction({limit},false,1,,{_LAST},{name}Limit,{spec['counter']})}}"
        condition = (f"${{__regexFunction(^{status.token}(?![\\s\\S]),false,1,,{retry},"
                     f"{name}Continue,{status.reference})}}")
    return condition


def _condition(spec: Row, status: _Status | None) -> str:
    # Status is data, never JEXL source. Only validated identifiers and
    # simple_status's restricted token may appear inside string literals.
    name = str(spec["name"])
    if status is not None:
        pending = f"vars.get('{status.reference}') != '{status.token}'"
    elif spec.get("assert_outcome"):
        pending = f"vars.get('{name}State') == 'pending'"
    else:
        pending = f"vars.get('{name}Done') == 'false'"
        if "fail_when" in spec:
            pending = f"({pending} && vars.get('{name}Failed') == 'false')"
    index = "${" + _index(spec) + "}"
    limit = "${" + name + "MaxAttempts}"
    return f"${{__jexl3({_LAST} && {index} < {limit} && ({index} == 0 || {pending}))}}"


def _branch(spec: Row, status: _Status | None, historical: bool) -> tuple[ET.Element, ET.Element]:
    branch = ET.Element("hashTree")
    node, tree = jmeter._component(branch, "WhileController", "WhileControllerGui",
                                   "WC_" + str(spec["name"]))
    condition = _historical_condition(spec, status) if historical else _condition(spec, status)
    jmeter._property(node, "WhileController.condition", condition)
    if historical:
        _counter(tree, str(spec["counter"]))
    return branch, tree


def _guard(tree: ET.Element, label: str) -> ET.Element:
    node, children = jmeter._component(tree, "IfController", "IfControllerPanel", label)
    jmeter._property(node, "IfController.useExpression", True)
    jmeter._property(node, "IfController.evaluateAll", False)
    jmeter._property(node, "IfController.condition", _LAST)
    return children


def _verify(parent: ET.Element, start: int, ids: list[str], width: int) -> None:
    if start < 0 or start + 2 * len(ids) > len(parent):
        raise jmeter._Rejected(_MISMATCH)
    signatures: dict[int, bytes] = {}
    for offset, identifier in enumerate(ids):
        pos = start + 2 * offset
        node, children = parent[pos:pos + 2]
        marker = node.find(_MARKER)
        if (node.tag != "HTTPSamplerProxy" or marker is None or marker.text != identifier
                or any(child.tag != "HeaderManager" for child in children[::2])):
            raise jmeter._Rejected(_MISMATCH)
        slot = offset % width
        marker.text = ids[slot]
        signature = ET.tostring(node, encoding="utf-8") + ET.tostring(children, encoding="utf-8")
        if signatures.setdefault(slot, signature) != signature:
            raise jmeter._Rejected(_MISMATCH)


def _fold(parent: ET.Element, spec: Row, locations: dict[str, list[Row]],
          status: _Status | None, historical: bool) -> None:
    name = str(spec["name"])
    ids = cast(list[str], spec["exchange_ids"])
    width = cast(int, spec["requests_per_attempt"])
    start = next((i for i in range(0, len(parent), 2)
                  if parent[i].findtext(_MARKER) == ids[0]), -1)
    _verify(parent, start, ids, width)
    branch, tree = _branch(spec, status, historical)
    index: Row = {"counter": spec["counter"]} if historical else {"index_variable": _index(spec)}
    for offset, eid in enumerate(ids):
        attempt, slot = divmod(offset, width)
        guard = f"If_{name}_Slot{slot + 1}"
        prefix = ["WC_" + name, *([guard] if slot else [])]
        for loc in locations[eid]:
            path = cast(list[JSONValue], loc["component_path"])
            loc["component_path"] = [*path[:-1], *prefix, path[-1]]
            loc["polling_loop"] = {
                "controller": prefix[0], "anchor_id": spec["anchor_id"], "ordinal": attempt + 1,
                "request_slot": slot + 1, "requests_per_attempt": width,
                "template_exchange_id": ids[slot], **index}
        if attempt:
            continue
        pos = start + 2 * slot
        sampler, children = parent[pos:pos + 2]
        target = _guard(tree, guard) if slot else tree
        target.extend((sampler, children))
        if slot == 0:
            timer, _ = jmeter._component(children, "ConstantTimer", "ConstantTimerGui",
                                         name + " delay")
            jmeter._property(timer, "ConstantTimer.delay", "${" + name + "DelayMs}")
        if slot == width - 1:
            _decision(children, spec, status, historical)
    parent[start:start + 2 * len(ids)] = list(branch)


def _occupied(root: ET.Element, existing: set[str], polls: list[Row]) -> set[str]:
    # Status and Limit are renderer conveniences, not new schema reservations.
    # Existing workspaces can legitimately own either one (including a sibling).
    exports = {"CounterConfig.name", "JSONPostProcessor.referenceNames",
               "JMESExtractor.referenceName", "RegexExtractor.refname", "BoundaryExtractor.refname"}
    names = existing.union(n.text for n in root.iter("stringProp")
                           if n.get("name") in exports and n.text)
    names.update(key for spec in polls for key in polling.names(spec))
    return names | {row_loop_model._SIBLING.sub("", key) for key in names}


def install(root: ET.Element, maps: list[Row], polls: list[Row], metadata: Row,
            reserved: frozenset[str], *, historical: str | None = None) -> None:
    legacy = historical == "0.30.0a1"
    counter_layout = historical in ("0.30.0a1", "0.30.0a2")
    samplers = {node.findtext(_MARKER): (tree, tree[i + 1])
                for tree in root.iter("hashTree") for i in range(0, len(tree), 2)
                if (node := tree[i]).tag == "HTTPSamplerProxy"}
    locations: dict[str, list[Row]] = {}
    for row in maps:
        if row["kind"] in ("request", "binding"):
            loc = cast(Row, row["locator"])
            locations.setdefault(str(loc["request_exchange_id"]), []).append(loc)
    keys = root.findall("./hashTree/hashTree/Arguments/collectionProp/elementProp/"
                        "stringProp[@name='Argument.name']")
    existing = {n.text for n in keys if n.text}
    existing.update(reserved)
    occupied = _occupied(root, existing, polls)
    inputs: dict[str, str] = {}
    for spec in polls:
        if legacy:
            spec = {**spec, "assert_outcome": True}
        if not existing.isdisjoint(polling.names(spec)):
            raise jmeter._Rejected("JMETER_ENVIRONMENT_NAME_COLLISION")
        name = str(spec["name"])
        inputs[name + "DelayMs"] = str(spec["delay_ms"])
        inputs[name + "MaxAttempts"] = str(spec["max_attempts"])
        status = _status(spec, occupied, historical)
        if counter_layout:
            _historical_reset(samplers[str(spec["anchor_id"])][1], spec, status)
        parent = samplers[cast(list[str], spec["exchange_ids"])[0]][0]
        _fold(parent, spec, locations, status, counter_layout)
    jmeter_udv_groups.add_inputs(root[0][1], inputs)
    kinds = ("RegexExtractor", "JSONPostProcessor", "JMESPathExtractor", "BoundaryExtractor")
    counts = {tag: len(root.findall(".//" + tag)) for tag in kinds}
    metadata.update(polling_policy="bounded_status_v1", polling_loop_count=len(polls),
                    physical_http_sampler_count=len(root.findall(".//HTTPSamplerProxy")),
                    native_extractor_count=sum(counts.values()),
                    native_extractor_types=cast(JSONValue, sorted(k for k in kinds if counts[k])),
                    native_jmespath_extractor_count=counts["JMESPathExtractor"])
    if not legacy:
        policy = "bounded_status_v2" if counter_layout else "bounded_status_v3"
        metadata.update(polling_policy=policy,
                        native_json_extractor_count=counts["JSONPostProcessor"])
    limitation = (
        "Polling expects one entry per Thread Group iteration and valid integer UDV settings. "
        "Terminal failure or timeout fails the decision sample. Subsequent requests follow "
        "Thread Group policy. No native execution." if legacy else
        "Polling expects one entry per Thread Group iteration and valid integer UDV settings. "
        "Without assert_outcome a timeout stops polling but does not fail a successful sample. "
        "Plain JSON token lookups retry missing or unreadable values until the limit. "
        "Explicit HTTP allowances apply only to decision samples. No native execution.")
    cast(list[JSONValue], metadata["limitations"]).append(limitation)
