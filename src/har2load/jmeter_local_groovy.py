"""Place explicitly authored, opaque inline scripts on their declared samplers.

The author owns all native variable reads, writes, resets and failure handling.
The map identifies declarations, not observed writes or verified source semantics.
"""

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from har2load import extensions, jmeter, jmeter_native_runtime
from har2load.domain import Har2LoadError, JSONValue
from har2load.extension_runtime import capability_diagnostics, declarations
from har2load.extensions import LOCAL_GROOVY_ABI
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_types import RuntimePlan

type _Row = dict[str, JSONValue]
_INVALID = "JMETER_LOCAL_GROOVY_PLAN_INVALID"
_COLLISION = "JMETER_ENVIRONMENT_NAME_COLLISION"
_SAMPLER = "HTTPSamplerProxy"
_KINDS = {"before_request": ("JSR223PreProcessor", "JSR223 PreProcessor"),
          "after_response": ("JSR223PostProcessor", "JSR223 PostProcessor")}


def _check_source(block: _Row) -> None:
    # XML escaping is reversible; JMeter's inline property expansion is not.
    source = cast(str, block["source"])
    identifier = cast(str, block["id"])
    if "${" in source:
        raise RuntimeRejected("JMETER_METASYNTAX_UNSUPPORTED", entity_id=identifier)
    if jmeter.XML_INVALID.search(source):
        raise RuntimeRejected("JMETER_XML_CHARACTER_UNSUPPORTED", entity_id=identifier)


def _schedule(plan: RuntimePlan, blocks: tuple[_Row, ...]) -> None:
    order = {r.id: i for i, r in enumerate(plan.requests)}
    if len(order) != len(plan.requests) or len(blocks) > extensions.MAX_BLOCKS:
        raise RuntimeRejected(_INVALID)
    parameters: _Row = {"variables": list(plan.variables), "extractors": list(plan.extractors),
                        "bindings": []}
    try:
        for block in blocks:
            extensions._record("block", block, stored=True)
            _check_source(block)
        extensions._validate_records(list(blocks), [], parameters, order)
    except Har2LoadError:
        raise RuntimeRejected(_INVALID) from None


def _check_names(plan: RuntimePlan, blocks: tuple[_Row, ...], reserved: frozenset[str]) -> None:
    names = jmeter_native_runtime.binding_names(plan, reserved)
    external = {cast(str, source["key"]) for v in plan.variables
                if (source := cast(_Row, v["source"]))["kind"] == "external"}
    for block in blocks:
        for output in cast(list[str], block["outputs"]):
            if names[output] in reserved or names[output] in external:
                raise RuntimeRejected(_COLLISION, entity_id=output)


def validate(plan: RuntimePlan, *, reserved_names: frozenset[str] = frozenset()) -> None:
    """Validate a full model, including target-local producer coverage and scheduling."""
    if diagnostics := capability_diagnostics(plan, "jmeter"):
        first = diagnostics[0]
        raise RuntimeRejected(first.code, entity_id=first.entity_id)
    if blocks := declarations(plan, "jmeter", "blocks"):
        _schedule(plan, blocks)
        _check_names(plan, blocks, reserved_names)


@dataclass(frozen=True)
class _Sampler:
    node: ET.Element
    tree: ET.Element
    path: tuple[str, ...]


def _walk(tree: ET.Element, path: tuple[str, ...]) -> Iterator[_Sampler]:
    if tree.tag != "hashTree" or len(tree) % 2:
        raise RuntimeRejected(_INVALID)
    for node, branch in zip(tree[::2], tree[1::2], strict=True):
        name = node.get("testname")
        if name is None:
            raise RuntimeRejected(_INVALID)
        current = (*path, name)
        if node.tag == _SAMPLER:
            yield _Sampler(node, branch, current)
        yield from _walk(branch, current)


def _samplers(root: ET.Element, plan: RuntimePlan, maps: list[_Row]) -> dict[str, _Sampler]:
    rows = [r for r in maps if r["kind"] == "request"]
    if root.tag != "jmeterTestPlan" or len(root) != 1:
        raise RuntimeRejected(_INVALID)
    samplers = list(_walk(root[0], ()))
    if len(samplers) != len(rows) or len(rows) != len(plan.requests):
        raise RuntimeRejected(_INVALID)
    for sampler, row, request in zip(samplers, rows, plan.requests, strict=True):
        loc = row.get("locator")
        marker = sampler.node.findtext(f"stringProp[@name='{EXCHANGE_PROPERTY}']")
        if (not isinstance(loc, dict) or row.get("entity_id") != request.id
                or loc.get("request_exchange_id") != request.id
                or loc.get("element_type") != _SAMPLER
                or loc.get("component_path") != list(sampler.path)
                or marker is not None and marker != request.id):
            raise RuntimeRejected(_INVALID)
    return {r.id: s for r, s in zip(plan.requests, samplers, strict=True)}


def _mapping(kind: str, identifier: str, locator: _Row) -> _Row:
    return {"kind": kind, "entity_id": identifier, "target": "jmeter",
            "artifact": jmeter.ARTIFACT, "locator": {**locator}}


def _check_tree(root: ET.Element, blocks: tuple[_Row, ...], maps: list[_Row]) -> None:
    if any(n.tag.startswith("JSR223") for n in root.iter()):
        raise RuntimeRejected("JMETER_UNDECLARED_SCRIPT")
    outputs = {v for b in blocks for v in cast(list[str], b["outputs"])}
    for row in maps:
        if row.get("kind") == "code_block" or (row.get("kind") in ("variable", "initialize")
                and row.get("entity_id") in outputs):
            raise RuntimeRejected(_INVALID)


def _append(block: _Row, sampler: _Sampler, names: dict[str, str], maps: list[_Row]) -> None:
    placement = cast(dict[str, str], block["placement"])
    kind, display = _KINDS[placement["event"]]
    outputs = cast(list[str], block["outputs"])
    identifier = cast(str, block["id"])
    label = (",".join(names[v] for v in outputs) + " <<< " + display if outputs
             else "Run " + identifier)
    if any(n.get("testname") == label for n in sampler.tree[::2]):
        raise RuntimeRejected("JMETER_BUSINESS_RUNTIME_NAME_COLLISION", entity_id=identifier)
    node, _ = jmeter._component(sampler.tree, kind, "TestBeanGUI", label)
    for key, value in (("scriptLanguage", "groovy"), ("filename", ""), ("parameters", ""),
                       ("cacheKey", "true"), ("script", cast(str, block["source"]))):
        jmeter._property(node, key, value)
    locator: _Row = {"request_exchange_id": placement["exchange_id"], "event": placement["event"],
                     "component_path": [*sampler.path, label], "element_type": kind,
                     "runtime_abi": LOCAL_GROOVY_ABI, "declaration_id": identifier}
    maps.append(_mapping("code_block", identifier, locator))
    maps.extend(_mapping(action, v, locator) for v in outputs
                for action in ("variable", "initialize"))


def attach(root: ET.Element, model: RuntimePlan, maps: list[_Row], *,
           reserved_names: frozenset[str] = frozenset()) -> None:
    """Append after native extractors; preserve existing nodes, especially sibling order."""
    validate(model, reserved_names=reserved_names)
    blocks = declarations(model, "jmeter", "blocks")
    _check_tree(root, blocks, maps)
    if not blocks:
        return
    samplers = _samplers(root, model, maps)
    order = {r.id: i for i, r in enumerate(model.requests)}
    names = {cast(str, v["id"]): cast(str, v["name"]) for v in model.variables}
    for block in sorted(blocks, key=lambda b: extensions._block_position(b, order)):
        exchange = cast(dict[str, str], block["placement"])["exchange_id"]
        _append(block, samplers[exchange], names, maps)
