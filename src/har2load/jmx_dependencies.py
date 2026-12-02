"""Value-free static dependency inventory for the closed manual HTTP fragment profile."""

import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from typing import cast

from har2load import jmx_portable as p
from har2load.domain import Har2LoadError, JSONValue
from har2load.jmx_donor import Donor, DonorNode

_PLAN = "0"
_MAX_COMPONENTS = 2048
_MODULE = "ModuleController"
_ISOLATED = {p.TF: p.GUI[p.TF], "ThreadGroup": "ThreadGroupGui",
             "SetupThreadGroup": "SetupThreadGroupGui", "PostThreadGroup": "PostThreadGroupGui"}
_PROFILE = "manual_http_literals_v1"
type _Row = dict[str, JSONValue]
type _Pair = tuple[ET.Element, ET.Element]


def _reason(node: DonorNode) -> str:
    elem = node.element
    tag = elem.tag
    if tag == _MODULE:
        return "JMX_MODULE_DEPENDENCY"
    if tag in {"SetupThreadGroup", "PostThreadGroup"}:
        return "JMX_EXTERNAL_LIFECYCLE"
    if tag in {"CSVDataSet", "IncludeController", "KeystoreConfig"}:
        return "JMX_FILE_DEPENDENCY"
    if tag.startswith(("JSR223", "BeanShell", "BSF")):
        return "JMX_OPAQUE_SCRIPT"
    if tag in {"CookieManager", "AuthManager"}:
        return "JMX_COOKIE_MANAGER" if tag == "CookieManager" else "JMX_AUTH_MANAGER"
    if tag == "ConfigTestElement" or elem.get("guiclass") == "HttpDefaultsGui":
        return "JMX_DEFAULTS_DEPENDENCY"
    if tag.endswith("Manager"):
        return "JMX_MANAGER_DEPENDENCY"
    return "JMX_UNSUPPORTED_CLASS"


@dataclass
class _Review:
    state: p.State
    ids: list[str] = field(default_factory=list)
    blockers: list[_Row] = field(default_factory=list)
    links: list[_Row] = field(default_factory=list)
    pairs: dict[str, _Pair] = field(default_factory=dict)
    enabled: dict[str, bool] = field(default_factory=dict)
    originally_disabled: bool = False
    live_http: bool = False
    cookie_manager: str | None = None
    ignored: list[JSONValue] = field(default_factory=list)
    listeners: list[JSONValue] = field(default_factory=list)
    context: set[str] = field(default_factory=set)

    def block(self, code: str, node_id: str) -> None:
        self.blockers.append({"code": code, "node_id": node_id})

    def report(self) -> _Row:
        return {
            "profile": _PROFILE, "blockers": cast(list[JSONValue], self.blockers),
            "copied_node_ids": list(self.ids),
            "required_variables": [*sorted(self.state.variables)],
            "test_plan_udv_inputs": [*sorted(self.state.udvs & self.state.variables)],
            "module_links": cast(list[JSONValue], self.links),
            "enable_selected_root": self.originally_disabled, "internal_enabled_flags": "preserve",
            "donor_values_copied_from_udvs": False, "native_execution": "not_run",
            "external_context_policy": "review_plan_global_udvs_and_possible_module_callers",
            "ignored_outside_context_ids": self.ignored, "omitted_output_listeners": self.listeners,
            "required_target_cookie_manager": self.cookie_manager,
            "engine_configuration_verified": False,
        }


def _globals(node: DonorNode, review: _Review) -> None:
    is_plan = node.id == _PLAN and node.element.tag == "TestPlan"
    is_udv = node.parent_id == _PLAN and node.element.tag == "Arguments" and not len(node.tree)
    p.require(is_plan or is_udv, "JMX_SCOPE_CONFLICT")
    p.require(node.element.get("enabled", "true") == "true", "JMX_INVALID_ENABLED")
    if is_plan:
        prop = node.element.find("*[@name='TestPlan.user_define_classpath']")
        p.require(prop is None or not prop.text, "JMX_CLASSPATH_DEPENDENCY")
    p.component(node.element, review.state)


def _jar(node: DonorNode, review: _Review) -> None:
    p.require(not len(node.tree) and review.cookie_manager is None, "JMX_COOKIE_MANAGER")
    p.equivalent_cookie_manager(node.element)
    review.cookie_manager = node.id


def _outside(node: DonorNode, review: _Review) -> None:
    elem = node.element
    if node.id == _PLAN or elem.tag == "Arguments":
        _globals(node, review)
    elif node.parent_id == _PLAN and elem.tag == "CookieManager":
        _jar(node, review)
    elif node.parent_id == _PLAN and elem.tag == "ResultCollector":
        p.require(not len(node.tree), "JMX_EXTERNAL_SCOPE")
        p.omitted_listener(elem)
        review.listeners.append(node.id)
    elif elem.tag == "ThreadGroup" and node.parent_id == _PLAN:
        p.caller_thread(elem)
    elif elem.tag in p.CONTROLLERS:
        p.require(node.parent_id != _PLAN or elem.tag == p.TF, "JMX_EXTERNAL_SCOPE")
        p.component(elem, review.state)
    elif elem.tag == _MODULE:
        p.require(node.parent_id != _PLAN and not len(node.tree), "JMX_MODULE_SHAPE")
    else:
        raise p.Rejected(_reason(node))


def _member(node: DonorNode, donor: Donor, fragment: str, review: _Review) -> None:
    elem = node.element
    parent = donor.nodes[cast(str, node.parent_id)]
    allowed = p.CONTROLLERS | {p.HTTP, p.HEADERS}
    p.require(elem.tag in allowed, _reason(node))
    if node.id != fragment:
        p.require(elem.tag != p.TF and (parent.element.tag in p.CONTROLLERS or
                  (parent.element.tag == p.HTTP and elem.tag == p.HEADERS)), "JMX_COMPONENT_SCOPE")
    enabled = node.id == fragment or (review.enabled.get(parent.id, False)
                                      and elem.get("enabled", "true") == "true")
    review.enabled[node.id] = enabled
    review.live_http |= enabled and elem.tag == p.HTTP
    new = p.component(elem, review.state)
    if node.id == fragment:
        review.originally_disabled = new.get("enabled") == "false"
        new.set("enabled", "true")
    review.pairs[node.id] = new, ET.Element("hashTree")


def _inspect(node: DonorNode, donor: Donor, fragment: str, review: _Review) -> None:
    selected = node.id == fragment or node.id.startswith(fragment + ".")
    if selected:
        review.ids.append(node.id)
    elif node.id not in review.context and node.element.tag != "Arguments":
        review.ignored.append(node.id)
        return
    try:
        p.require(node.tree.tag == "hashTree" and not node.tree.attrib, "JMX_TREE_ATTRIBUTE")
        if selected:
            _member(node, donor, fragment, review)
        else:
            _outside(node, review)
    except p.Rejected as exc:
        review.block(str(exc), node.id)


def _header_scopes(donor: Donor, review: _Review) -> None:
    owners: set[str] = set()
    for key in review.ids:
        node = donor.nodes[key]
        if node.element.tag == p.HEADERS:
            parent = cast(str, node.parent_id)
            if parent in owners:
                review.block("JMX_SCOPE_CONFLICT", key)
            owners.add(parent)
    for owner in sorted(owners):
        ancestor = donor.nodes[owner].parent_id
        while ancestor:
            if ancestor in owners:
                review.block("JMX_SCOPE_CONFLICT", owner)
                break
            ancestor = donor.nodes[ancestor].parent_id


def _raw_headers(donor: Donor, review: _Review) -> None:
    # Use only an enabled, direct HeaderManager. Do not infer the effective merged set.
    managers = {donor.nodes[key].parent_id: node for key, (node, _) in review.pairs.items()
                if node.tag == p.HEADERS and node.get("enabled", "true") == "true"}
    for key, (node, _) in review.pairs.items():
        if node.tag == p.HTTP and p.raw_post(node):
            try:
                manager = managers.get(key)
                if manager is None:
                    raise p.Rejected("JMX_RAW_POST_HEADERS")
                p.check_raw_post(node, manager)
            except p.Rejected as exc:
                review.block(str(exc), key)


def _module_target(node: DonorNode, donor: Donor, names: dict[tuple[str, str], list[str]]) -> str:
    names_path = p.module_labels(node.element)
    p.require(names_path[:2] == ["Test Plan", donor.nodes[_PLAN].element.get("testname")],
              "JMX_MODULE_UNRESOLVED")
    target = _PLAN
    for label in names_path[2:]:
        kind = donor.nodes[target].element.tag
        p.require(kind in p.CONTROLLERS | set(_ISOLATED) | {"TestPlan"}, "JMX_MODULE_TRAVERSAL")
        candidates = names.get((target, label), [])
        p.require(bool(candidates), "JMX_MODULE_UNRESOLVED")
        p.require(len(candidates) == 1, "JMX_MODULE_AMBIGUOUS")
        target = candidates[0]
    p.require(donor.nodes[target].element.tag in p.CONTROLLERS, "JMX_MODULE_TARGET")
    return target


def _uncertain_calls(node: DonorNode, review: _Review) -> None:
    elem = node.element
    if elem.tag == "IncludeController":
        # Its unloaded tree could contain a caller. Never open it to decide scope.
        review.block("JMX_UNRESOLVED_INCLUDE", node.id)
    if elem.tag != _MODULE and (elem.get("testclass") == _MODULE or
                                elem.get("guiclass") == "ModuleControllerGui"):
        review.block("JMX_CALLER_UNCERTAIN", node.id)


def _module_edges(donor: Donor, review: _Review) -> dict[str, list[str]]:
    names: dict[tuple[str, str], list[str]] = defaultdict(list)
    edges: dict[str, list[str]] = defaultdict(list)
    for node in donor.nodes.values():
        _uncertain_calls(node, review)
        if node.parent_id is not None:
            names[node.parent_id, node.element.get("testname", "")].append(node.id)
            edges[node.parent_id].append(node.id)
    for node in donor.nodes.values():
        if node.element.tag == _MODULE:
            try:
                target = _module_target(node, donor, names)
                edges[node.id].append(target)
                review.links.append({"node_id": node.id, "target_node_id": target})
            except p.Rejected as exc:
                review.block(str(exc), node.id)
    return edges


def _descendants(roots: list[str], edges: dict[str, list[str]], review: _Review) -> set[str]:
    active: set[str] = set()
    done: set[str] = set()
    stack = [(root, False) for root in roots]
    while stack:
        key, leaving = stack.pop()
        if leaving:
            active.remove(key)
            done.add(key)
        elif key in active:
            review.block("JMX_MODULE_CYCLE", key)
        elif key not in done:
            active.add(key)
            stack.append((key, True))
            stack.extend((child, False) for child in reversed(edges.get(key, [])))
    return done


def _ancestors(fragment: str, edges: dict[str, list[str]], donor: Donor) -> set[str]:
    reverse: dict[str, list[str]] = defaultdict(list)
    for parent, children in edges.items():
        for child in children:
            reverse[child].append(parent)
    reached: set[str] = set()
    stack = [key for key in donor.nodes if key == fragment or key.startswith(fragment + ".")]
    while stack:
        key = stack.pop()
        if key not in reached:
            reached.add(key)
            stack.extend(reverse.get(key, []))
    return reached


def _scope(donor: Donor, fragment: str, review: _Review) -> set[str]:
    edges = _module_edges(donor, review)
    callers = _ancestors(fragment, edges, donor)
    roots = [n.id for n in donor.nodes.values() if n.parent_id == _PLAN and n.id in callers]
    relevant = _descendants(roots, edges, review)
    for row in review.links:
        key = cast(str, row["node_id"])
        if key in relevant and cast(str, row["target_node_id"]) not in callers:
            review.block("JMX_CALLER_OTHER_TARGET", key)
    for node in donor.nodes.values():
        elem = node.element
        if node.parent_id == _PLAN and not (elem.tag in _ISOLATED and elem.attrib.keys() <=
                {"testclass", "guiclass", "testname", "enabled"} and
                elem.get("testclass", elem.tag) == elem.tag and
                elem.get("guiclass", _ISOLATED[elem.tag]) == _ISOLATED[elem.tag]):
            relevant.add(node.id)  # Unknown top-level siblings may affect every sampler.
    return relevant | {_PLAN}


def _selection(donor: Donor, fragment: str) -> str | None:
    if not donor.envelope_supported:
        return "JMX_UNSUPPORTED_ENVELOPE"
    if len(donor.nodes) > _MAX_COMPONENTS:
        return p.LIMIT
    root = donor.nodes.get(fragment)
    if root is None or root.parent_id != _PLAN or root.element.tag != p.TF:
        return "JMX_FRAGMENT_SELECTION"
    return None


def _review(donor: Donor, fragment: str, state: p.State) -> _Review:
    review = _Review(state)
    error = _selection(donor, fragment)
    if error:
        review.block(error, _PLAN)
        return review
    review.context = _scope(donor, fragment, review)
    for node in donor.nodes.values():
        _inspect(node, donor, fragment, review)
    if sum(n.parent_id == _PLAN and n.element.tag == "CookieManager"
           for n in donor.nodes.values()) > 1:
        review.cookie_manager = None  # The blocker cannot be resolved by choosing one jar.
    _header_scopes(donor, review)
    _raw_headers(donor, review)
    if not review.live_http:
        review.block("JMX_NO_ENABLED_HTTP", fragment)
    return review


def analyze(donor: Donor, fragment_id: str) -> dict[str, JSONValue]:
    """IDs denote the proposed copy set, not permission to copy a partially reviewed subtree."""
    return _review(donor, fragment_id, p.State()).report()


def portable_pair(donor: Donor, fragment_id: str, literals: dict[str, str], *,
                  target_cookie_manager: str | None = None) -> _Pair:
    """Revalidate the whole selection and each final field; never mutate source elements."""
    initial = _unblocked(donor, fragment_id, p.State())
    if initial.cookie_manager != target_cookie_manager:
        raise Har2LoadError("JMX_COOKIE_MAPPING", "Explicit target jar mapping does not match.", 3)
    if initial.state.variables != literals.keys():
        raise Har2LoadError("JMX_BINDING_SET", "Provide exactly the required literal inputs.", 3)
    review = _unblocked(donor, fragment_id, p.State(literals))
    for key in review.ids[1:]:
        parent = cast(str, donor.nodes[key].parent_id)
        review.pairs[parent][1].extend(review.pairs[key])
    return review.pairs[fragment_id]


def _unblocked(donor: Donor, fragment_id: str, state: p.State) -> _Review:
    review = _review(donor, fragment_id, state)
    if review.blockers:
        first = review.blockers[0]
        raise Har2LoadError(cast(str, first["code"]),
                            f"Node {first['node_id']} is outside the portable HTTP profile.", 3)
    return review
