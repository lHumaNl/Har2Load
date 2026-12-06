"""Place one verified, literal donor fragment in a freshly generated business plan.

Neither argument is an importer for arbitrary XML: the caller verifies the donor
closure and generates the target from this exact validated scenario snapshot.
"""

import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import dataclass
from typing import cast
from xml.parsers.expat import ExpatError

from har2load import jmeter, jmeter_composition, jmeter_layout, jmeter_presentation
from har2load.domain import Har2LoadError, JSONValue
from har2load.generation_types import MAX_GENERATED_BYTES

type _Row = dict[str, JSONValue]
type _Pair = tuple[ET.Element, ET.Element]
_BASE = "JMX_PLACEMENT_BASE_INVALID"
_RANGE = "JMX_PLACEMENT_RANGE_INVALID"
_NAME = "JMX_PLACEMENT_NAME_CONFLICT"
_LIMIT = "JMX_PLACEMENT_OUTPUT_LIMIT"
_DEPENDENCY = "JMX_PLACEMENT_MODEL_DEPENDENCY"
_OPAQUE = "JMX_PLACEMENT_OPAQUE_TARGET"
_TF = "TestFragmentController"
_MODULE = "ModuleController"
_HTTP = "HTTPSamplerProxy"
_MARKERS = {"TestPlan.comments", jmeter_presentation.EXCHANGE_PROPERTY}
_PATH = "collectionProp[@name='ModuleController.node_path']"
_SYNTHETIC_ROOT = "Test Plan"
_NAME_LIMIT = 256
_MESSAGES = {
    _BASE: "Expected a generated literal-host business layout with one unseeded session jar.",
    _RANGE: "Choose an ordered contiguous prerequisite range or a single add position.",
    _NAME: "Choose a safe, uniquely addressable fragment and module name.",
    _LIMIT: "The transferred JMX exceeds the bounded output size.",
}


def _require(valid: bool, code: str = _BASE) -> None:
    if not valid:
        raise Har2LoadError(code, _MESSAGES[code], 3)


class ModelDependencyError(Har2LoadError):
    """Keep authored IDs for a private diagnostic; do not print arbitrary model text."""

    def __init__(self, code: str, table: str, index: int, identifier: str) -> None:
        reason = ("Opaque target declarations prevent an independence check" if code == _OPAQUE
                  else "Replacement would remove a declared action")
        super().__init__(code, f"{reason}; inspect {table}[{index}].", 3, entity_id=identifier)


def _object(value: JSONValue) -> _Row:
    _require(isinstance(value, dict))
    return cast(_Row, value)


def _rows(container: _Row, key: str) -> list[_Row]:
    records = container.get(key)
    _require(isinstance(records, list))
    return [_object(item) for item in cast(list[JSONValue], records)]


def _reject_record(code: str, table: str, index: int, row: _Row) -> None:
    identifier = row.get("id")
    _require(isinstance(identifier, str))
    raise ModelDependencyError(code, table, index, cast(str, identifier))


def _variables(variables: list[_Row], removed: set[str]) -> None:
    for i, row in enumerate(variables):
        source = _object(row.get("source"))
        if source.get("kind") == "agent_code":
            _reject_record(_OPAQUE, "parameters.variables", i, row)
        initializer = _object(row.get("initialize"))
        # A request-scoped reset is dispatched on *every* original request, not
        # just the initializer. Neither a folded literal nor absent bindings waive it.
        if removed and (row.get("reset") == "before_request"
                        or initializer.get("exchange_id") in removed):
            _reject_record(_DEPENDENCY, "parameters.variables", i, row)


def _model(scenario: _Row, removed: set[str]) -> list[_Row]:
    extensions = _object(scenario.get("target_extensions"))
    for key in ("blocks", "helpers"):
        for i, row in enumerate(_rows(extensions, key)):
            if row.get("target") == jmeter.TARGET:
                _reject_record(_OPAQUE, "target_extensions." + key, i, row)
    params = _object(scenario.get("parameters"))
    for key in ("extractors", "bindings"):
        for i, row in enumerate(_rows(params, key)):
            if row.get("exchange_id") in removed:
                _reject_record(_DEPENDENCY, "parameters." + key, i, row)
    variables = _rows(params, "variables")
    _variables(variables, removed)
    return variables


def _parse(data: bytes) -> ET.Element:
    _require(len(data) <= MAX_GENERATED_BYTES, _LIMIT)
    try:
        return jmeter_composition._parse(data)
    except (Har2LoadError, ExpatError):
        raise Har2LoadError(_BASE, _MESSAGES[_BASE], 3) from None


def _pairs(branch: ET.Element) -> list[_Pair]:
    _require(branch.tag == "hashTree" and len(branch) % 2 == 0)
    result = list(zip(branch[::2], branch[1::2], strict=True))
    _require(all(tree.tag == "hashTree" and node.tag != "hashTree" for node, tree in result))
    return result


def _one(branch: ET.Element, tag: str) -> _Pair:
    matches = [pair for pair in _pairs(branch) if pair[0].tag == tag]
    _require(len(matches) == 1)
    return matches[0]


def _session(plan: ET.Element, top: ET.Element, variables: list[_Row]) -> None:
    jar, children = _one(top, "CookieManager")
    expected = ET.Element("hashTree")
    jmeter._cookie_manager(expected, ())
    _require(list(top.iter("CookieManager")) == [jar] and not len(children)
             and jmeter_composition._same(jar, expected[0]))
    # Never supply host aliases or other undeclared UDV entries to the incoming
    # fragment. Genuine explicitly seeded target inputs stay in place, untouched.
    udv = plan.find("elementProp[@name='TestPlan.user_defined_variables']/collectionProp")
    sources = (_object(var["source"]) for var in variables)
    keys = {cast(str, s["key"]) for s in sources
            if s["kind"] == "external" and "initial_value" in s}
    _require(udv is not None and len(udv) == len(keys) and {e.get("name") for e in udv} == keys)


def _module_path(node: ET.Element) -> tuple[str | None, ...]:
    props = node.findall(_PATH)
    _require(len(props) == 1 and all(p.tag == "stringProp" for p in props[0]))
    return tuple(p.text for p in props[0])


@dataclass(frozen=True)
class _Target:
    top: ET.Element
    debug: ET.Element
    plan_name: str
    offset: int  # In pairs; the optional iteration TestAction precedes all prerequisites.
    prerequisites: list[str]


def _sampler_id(node: ET.Element) -> str:
    markers = [prop for prop in node if prop.get("name") in _MARKERS]
    _require(len(markers) == 1 and markers[0].tag == "stringProp" and bool(markers[0].text))
    return cast(str, markers[0].text)


def _debug(top: ET.Element, layout: _Row, plan_name: str) -> _Target:
    group, branch = _one(top, "ThreadGroup")
    _require(group.get("testname") == "DebugTG")
    nodes = branch[::2]
    offset = int(bool(nodes) and nodes[0].tag == "TestAction")
    ids = cast(list[str], layout["prerequisites"])
    expected = [_HTTP] * len(ids) + [_MODULE, "DebugSampler"]
    _require([node.tag for node in nodes[offset:]] == expected)
    _require([_sampler_id(node) for node in nodes[offset:-2]] == ids)
    name = f"TF_{layout['uc_id']}-{layout['name']}"
    fragment, _ = _one(top, _TF)
    _require(fragment.get("testname") == name and _module_path(nodes[-2]) == (
        _SYNTHETIC_ROOT, plan_name, name))
    _require(sum(n.get("testname") == name for n in top[::2]) == 1)
    return _Target(top, branch, plan_name, offset, ids)


def _plan_children(top: ET.Element) -> None:
    expected = ["CookieManager", "ThreadGroup", _TF, "ResultCollector"]
    caches = list(top.iter("CacheManager"))
    if caches:
        cache, children = _one(top, "CacheManager")
        _require(caches == [cache] and not len(children)
                 and jmeter_composition._same(cache, jmeter_presentation.cache_pair()[0]))
        expected.insert(1, "CacheManager")
    _require([node.tag for node, _ in _pairs(top)] == expected)


def _target(root: ET.Element, scenario: _Row, variables: list[_Row]) -> _Target:
    _require(root.tag == "jmeterTestPlan" and len(root) == 1 and len(root[0]) == 2)
    plan, top = _one(root[0], "TestPlan")
    name = plan.get("testname", "")
    _require(name in {jmeter.PLAN_NAME, jmeter_presentation.PLAN_NAME})
    _plan_children(top)
    _session(plan, top, variables)
    layout = _object(scenario.get("jmeter_layout"))
    _require(scenario.get("schema_version") == jmeter_layout.LAYOUT_SCHEMA)
    ids = [_sampler_id(node) for node in root.iter(_HTTP)]
    jmeter_layout.validate_layout(layout, ids)
    return _debug(top, layout, name)


def _index(ids: list[str], mode: str, removed: list[str], before: str | None) -> int:
    if mode == "add":
        _require(not removed and (before is None or before in ids), _RANGE)
        return len(ids) if before is None else ids.index(before)
    _require(mode == "replace" and before is None and bool(removed) and removed[0] in ids, _RANGE)
    i = ids.index(removed[0])
    _require(ids[i:i + len(removed)] == removed, _RANGE)
    return i


def _module_name(target: _Target, name: str) -> str:
    _require(0 < len(name) <= _NAME_LIMIT and name == name.strip() and name.isprintable()
             and name not in (".", "..") and not any(t in name for t in ("${", "/", "\\")), _NAME)
    roots = {n.get("testname", "").casefold() for n in target.top[::2]}
    roots.update(v.casefold() for v in (_SYNTHETIC_ROOT, jmeter.PLAN_NAME, "WorkBench"))
    debug = {n.get("testname", "").casefold() for n in target.debug[::2]}
    caller, _ = _one(target.debug, _MODULE)
    module = "MC_" + name.removeprefix("TF_")
    _require(name.casefold() not in roots | {caller.get("testname", "").casefold()}
             and module.casefold() not in debug, _NAME)
    return module


def _verified_root(pair: _Pair) -> str:
    node, tree = pair
    _require(node.tag == _TF and tree.tag == "hashTree" and node.get("enabled", "true") == "true")
    # Donor dependency analysis owns property safety. Defend the placement/session
    # invariants here as well: no second execution context, route, UDV or jar.
    forbidden = {_TF, _MODULE, "ThreadGroup", "SetupThreadGroup", "PostThreadGroup",
                 "TestPlan", "Arguments", "CookieManager", "CacheManager", "ConfigTestElement"}
    _require(all(n.tag not in forbidden for n in tree.iter()))
    return node.get("testname", "")


def _insert(target: _Target, pair: _Pair, start: int, count: int) -> None:
    name = _verified_root(pair)
    module_name = _module_name(target, name)
    temporary = ET.Element("hashTree")
    module, _ = jmeter._component(temporary, _MODULE, "ModuleControllerGui", module_name)
    path = ET.SubElement(module, "collectionProp", name="ModuleController.node_path")
    for i, label in enumerate((_SYNTHETIC_ROOT, target.plan_name, name)):
        jmeter._property(path, str(i), label)
    pos = 2 * (target.offset + start)
    target.debug[pos:pos + 2 * count] = list(temporary)
    target.top.extend(deepcopy(pair))


def place(base_jmx: bytes, pair: _Pair, scenario: _Row, *, mode: str,
          exchange_ids: list[str], before_exchange_id: str | None) -> bytes:
    """Derive a new JMX; never modify the snapshot or the verified donor."""
    variables = _model(scenario, set(exchange_ids))
    root = _parse(base_jmx)
    target = _target(root, scenario, variables)
    start = _index(target.prerequisites, mode, exchange_ids, before_exchange_id)
    _insert(target, pair, start, len(exchange_ids))
    _require(sum(1 for _ in root.iter()) <= jmeter.MAX_DOCUMENT_NODES, _LIMIT)
    try:
        return jmeter._serialize(root)
    except jmeter._Rejected:
        raise Har2LoadError(_LIMIT, _MESSAGES[_LIMIT], 3) from None
