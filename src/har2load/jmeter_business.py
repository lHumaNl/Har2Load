"""Place existing generated HTTP pairs under an explicitly declared business boundary."""

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import cast

from har2load import jmeter, jmeter_layout
from har2load.domain import Har2LoadError, JSONValue

type _Row = dict[str, JSONValue]
type _Requests = dict[str, tuple[ET.Element, ET.Element, _Row]]
_COMMENTS = "stringProp[@name='TestPlan.comments']"
_INVALID = "JMETER_LAYOUT_INVALID"
_CONTROLLERS = {
    "TF": ("TestFragmentController", "TestFragmentControllerGui"),
    "TC": ("TransactionController", "TransactionControllerGui"),
    "SC": ("GenericController", "LogicControllerGui"),
}


@dataclass(frozen=True)
class _Branch:
    tree: ET.Element
    path: list[str]

    def controller(self, maps: list[_Row], kind: str, identifier: str, prefix: str,
                   label: str) -> "_Branch":
        name = f"{prefix}_{label}"
        jmeter._literal(name)
        jmeter._literal(identifier)
        tag, gui = _CONTROLLERS[prefix]
        node, children = jmeter._component(self.tree, tag, gui, name)
        if prefix == "TC":
            jmeter._property(node, "TransactionController.parent", False)
            jmeter._property(node, "TransactionController.includeTimers", False)
        maps.append(jmeter._map(kind, identifier, node, self.path))
        return _Branch(children, [*self.path, name])


def _requests(root: ET.Element, mappings: list[_Row], layout: _Row) -> _Requests:
    children = {node: tree for branch in root.iter("hashTree")
                for node, tree in zip(branch[::2], branch[1::2], strict=True)}
    nodes = list(root.iter("HTTPSamplerProxy"))
    rows = [row for row in mappings if row["kind"] == "request"]
    ids = [node.findtext(_COMMENTS) for node in nodes]
    if not all(ids) or ids != [row["entity_id"] for row in rows]:
        raise jmeter._Rejected(_INVALID)
    # Check order against the actual samplers, not group labels or just a set of IDs.
    try:
        jmeter_layout.validate_layout(layout, cast(list[str], ids))
    except Har2LoadError:
        raise jmeter._Rejected(_INVALID) from None
    return {cast(str, key): (node, children[node], row)
            for key, node, row in zip(ids, nodes, rows, strict=True)}


def _place(branch: _Branch, ids: list[str], requests: _Requests, maps: list[_Row]) -> None:
    for identifier in ids:
        node, children, row = requests[identifier]
        locator = cast(_Row, row["locator"])
        if locator.get("request_exchange_id") != identifier:
            raise jmeter._Rejected(_INVALID)
        branch.tree.extend((node, children))
        path: list[JSONValue] = [*branch.path, node.attrib["testname"]]
        maps.append({**row, "locator": {**locator, "component_path": path}})


def _steps(parent: _Branch, uc: str, steps: list[_Row], requests: _Requests,
           maps: list[_Row], *, start: int = 1) -> None:
    for i, step in enumerate(steps, start):
        branch = parent.controller(maps, "business_step", cast(str, step["id"]),
                                   cast(str, step["controller"]),
                                   f"{uc}_{i}-{step['name']}")
        substeps = cast(list[_Row], step["substeps"])
        if not substeps:
            _place(branch, cast(list[str], step["exchange_ids"]), requests, maps)
        for j, sub in enumerate(substeps, 1):
            child = branch.controller(maps, "business_substep", cast(str, sub["id"]), "SC",
                                      f"{uc}_{i}.{j}-{sub['name']}")
            _place(child, cast(list[str], sub["exchange_ids"]), requests, maps)


def _module(parent: _Branch, fragment: _Branch, identifier: str, maps: list[_Row]) -> None:
    name = "MC_" + fragment.path[-1].removeprefix("TF_")
    module, _ = jmeter._component(parent.tree, "ModuleController", "ModuleControllerGui", name)
    path = ET.SubElement(module, "collectionProp", name="ModuleController.node_path")
    for index, segment in enumerate(("Test Plan", *fragment.path)):
        jmeter._property(path, str(index), segment)
    maps.append(jmeter._map("business_module", identifier, module, parent.path))


def _named_route(business: _Branch, parent: _Branch, spec: _Row, maps: list[_Row]) -> _Branch:
    name = cast(str, spec["name"])
    fragment = business.controller(maps, "business_fragment", name, "TF", name.removeprefix("TF_"))
    _module(parent, fragment, name, maps)
    return fragment


def _named(debug: _Branch, business: _Branch, layout: _Row, uc: str,
           requests: _Requests, maps: list[_Row]) -> None:
    steps = cast(list[_Row], layout["steps"])
    transaction = None
    offset = 0
    # Emit root definitions in call order: XML traversal must also preserve HAR order.
    for spec in cast(list[_Row], layout["fragments"]):
        if "prerequisites" in spec:
            fragment = _named_route(business, debug, spec, maps)
            _place(fragment, cast(list[str], spec["prerequisites"]), requests, maps)
        else:
            if transaction is None:
                transaction = debug.controller(maps, "business_transaction",
                                               cast(str, layout["uc_id"]), "TC", uc)
            fragment = _named_route(business, transaction, spec, maps)
            end = offset + len(cast(list[str], spec["steps"]))
            _steps(fragment, uc, steps[offset:end], requests, maps, start=offset + 1)
            offset = end


def _geometry(debug: _Branch, business: _Branch, layout: _Row, requests: _Requests,
              maps: list[_Row]) -> None:
    identifier = cast(str, layout["uc_id"])
    uc = f"{identifier}-{layout['name']}"
    if "fragments" in layout:
        _named(debug, business, layout, uc, requests, maps)
        return
    _place(debug, cast(list[str], layout["prerequisites"]), requests, maps)
    fragment = business.controller(maps, "business_fragment", identifier, "TF", uc)
    _module(debug, fragment, identifier, maps)
    transaction = fragment.controller(maps, "business_transaction", identifier, "TC", uc)
    _steps(transaction, uc, cast(list[_Row], layout["steps"]), requests, maps)


def _replace(parent: ET.Element, tag: str, replacement: ET.Element) -> None:
    """Replace the old controllers at the first one's position; keep other sibling pairs."""
    children: list[ET.Element] = []
    replaced = False
    for node, tree in zip(parent[::2], parent[1::2], strict=True):
        if node.tag != tag:
            children.extend((node, tree))
        elif not replaced:
            children.extend(replacement)
            replaced = True
    if not replaced:
        raise jmeter._Rejected(_INVALID)
    parent[:] = children


def render(root: ET.Element, mappings: list[_Row], layout: _Row) -> None:
    """Render a schema-validated layout, before argument, host and processor lowering."""
    top = root[0][1]
    debug_tree = next(tree for node, tree in zip(top[::2], top[1::2], strict=True)
                      if node.tag == "ThreadGroup")
    debug = _Branch(ET.Element("hashTree"), [jmeter.PLAN_NAME, "DebugTG"])
    business = _Branch(ET.Element("hashTree"), [jmeter.PLAN_NAME])
    requests = _requests(root, mappings, layout)
    maps = [row for row in mappings if row["kind"] not in ("group", "transaction", "request")]
    _geometry(debug, business, layout, requests, maps)
    _replace(debug_tree, "ModuleController", debug.tree)
    _replace(top, "TestFragmentController", business.tree)
    mappings[:] = maps
