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


def _simple_steps(parent: _Branch, kind: str, prefix: str, steps: list[_Row],
                  requests: _Requests, maps: list[_Row]) -> None:
    for i, step in enumerate(steps, 1):
        child = parent.controller(maps, kind, cast(str, step["id"]), "SC",
                                  f"{prefix}{i}-{step['name']}")
        _place(child, cast(list[str], step["exchange_ids"]), requests, maps)


def _steps(parent: _Branch, uc: str, steps: list[_Row], requests: _Requests,
           maps: list[_Row], *, start: int = 1) -> None:
    for i, step in enumerate(steps, start):
        branch = parent.controller(maps, "business_step", cast(str, step["id"]),
                                   cast(str, step["controller"]),
                                   f"{uc}_{i}-{step['name']}")
        substeps = cast(list[_Row], step["substeps"])
        if substeps:
            _simple_steps(branch, "business_substep", f"{uc}_{i}.", substeps, requests, maps)
        else:
            _place(branch, cast(list[str], step["exchange_ids"]), requests, maps)


def _module(parent: _Branch, fragment: _Branch, identifier: str, maps: list[_Row]) -> None:
    # Keep a declared short module name, but always route by the physical TF title.
    target = identifier if identifier.startswith("TF_") else fragment.path[-1]
    name = "MC_" + target.removeprefix("TF_")
    module, _ = jmeter._component(parent.tree, "ModuleController", "ModuleControllerGui", name)
    path = ET.SubElement(module, "collectionProp", name="ModuleController.node_path")
    for index, segment in enumerate(("Test Plan", *fragment.path)):
        jmeter._property(path, str(index), segment)
    maps.append(jmeter._map("business_module", identifier, module, parent.path))


def _named_route(business: _Branch, debug: _Branch, spec: _Row, maps: list[_Row],
                 single_uc: tuple[str, str] | None, *, original_titles: bool) -> _Branch:
    name = cast(str, spec["name"])
    label = name.removeprefix("TF_")
    title = label
    identifier = name
    if "steps" in spec and single_uc is not None:
        identifier, label = single_uc
        if not original_titles and title.casefold() == identifier.casefold():
            title = label
    if any(n.get("testname", "").casefold() == f"TF_{title}".casefold()
           for n in business.tree[::2]):
        raise jmeter._Rejected(_INVALID)
    fragment = business.controller(maps, "business_fragment", name, "TF", title)
    _module(debug, fragment, name, maps)
    return fragment.controller(maps, "business_transaction", identifier, "TC", label)


def _prerequisites(parent: _Branch, spec: _Row, requests: _Requests, maps: list[_Row]) -> None:
    if "prerequisite_steps" in spec:
        prefix = cast(str, spec["name"]).removeprefix("TF_") + "_"
        _simple_steps(parent, "prerequisite_step", prefix,
                      cast(list[_Row], spec["prerequisite_steps"]), requests, maps)
    else:
        _place(parent, cast(list[str], spec["prerequisites"]), requests, maps)


def _named(debug: _Branch, business: _Branch, layout: _Row, uc: str,
           requests: _Requests, maps: list[_Row], *, original_titles: bool) -> None:
    steps = cast(list[_Row], layout["steps"])
    fragments = cast(list[_Row], layout["fragments"])
    single = sum("steps" in spec for spec in fragments) == 1
    single_uc = (cast(str, layout["uc_id"]), uc) if single else None
    offset = 0
    # Emit root definitions in call order: XML traversal must also preserve HAR order.
    for spec in fragments:
        transaction = _named_route(business, debug, spec, maps, single_uc,
                                    original_titles=original_titles)
        if "prerequisites" in spec:
            _prerequisites(transaction, spec, requests, maps)
        else:
            end = offset + len(cast(list[str], spec["steps"]))
            _steps(transaction, uc, steps[offset:end], requests, maps, start=offset + 1)
            offset = end


def _geometry(debug: _Branch, business: _Branch, layout: _Row, requests: _Requests,
              maps: list[_Row], *, original_titles: bool) -> None:
    identifier = cast(str, layout["uc_id"])
    uc = f"{identifier}-{layout['name']}"
    if "fragments" in layout:
        _named(debug, business, layout, uc, requests, maps, original_titles=original_titles)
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


def render(root: ET.Element, mappings: list[_Row], layout: _Row, *,
           original_titles: bool = False) -> None:
    """Render a schema-validated layout, before argument, host and processor lowering."""
    top = root[0][1]
    debug_tree = next(tree for node, tree in zip(top[::2], top[1::2], strict=True)
                      if node.tag == "ThreadGroup")
    debug = _Branch(ET.Element("hashTree"), [jmeter.PLAN_NAME, "DebugTG"])
    business = _Branch(ET.Element("hashTree"), [jmeter.PLAN_NAME])
    requests = _requests(root, mappings, layout)
    maps = [row for row in mappings if row["kind"] not in ("group", "transaction", "request")]
    _geometry(debug, business, layout, requests, maps, original_titles=original_titles)
    if "fragments" in layout and any(node.tag not in ("ModuleController", "DebugSampler")
                                     for node in debug_tree[::2]):
        raise jmeter._Rejected(_INVALID)
    _replace(debug_tree, "ModuleController", debug.tree)
    _replace(top, "TestFragmentController", business.tree)
    mappings[:] = maps
