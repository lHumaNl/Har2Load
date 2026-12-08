"""Independent, offline JMX serializer for static and scalar-runtime profiles.

Property contracts were inspected in Apache JMeter rel/v5.5 source; see metadata.
XML structure is not evidence of native loading, wire parity, or runtime safety.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

from har2load import jmeter_arguments, jmeter_labels, jmeter_native_runtime
from har2load import jmeter_business_runtime as placement
from har2load import jmeter_cookies as cookies
from har2load import jmeter_environment as environment
from har2load import jmeter_extensions as extensions
from har2load import jmeter_hosts as hosts
from har2load import jmeter_runtime as runtime
from har2load import jmeter_sources as sources
from har2load.cookies import COOKIE_POLICY, NativeCookie
from har2load.domain import Diagnostic, JSONValue
from har2load.generation_types import (
    GENERATION_PROFILE,
    MAX_GENERATED_BYTES,
    NativeGroup,
    NativeRequest,
    RequestPlan,
    TargetBuild,
)
from har2load.response_headers import RESPONSE_HEADER_POLICY
from har2load.runtime_sources import GENERATOR_POLICY, INPUT_POLICY, initial_values
from har2load.runtime_types import (
    EXTENSION_RUNTIME_PROFILE,
    RUNTIME_PROFILE,
    RUNTIME_STATUS_POLICY,
    RuntimePlan,
)

if TYPE_CHECKING:
    from har2load.jmeter_json_extractor import Candidate

ARTIFACT = "jmeter/scenario.jmx"
TARGET = "jmeter"
PLAN_NAME = "Har2Load"
LABEL_LIMIT = 96
MAX_REQUESTS = 1000
MAX_DOCUMENT_NODES = 128_000  # Shared with the composer's bounded XML parser.
MAX_BODY_BYTES = 1024 * 1024
MAX_TOTAL_BODY_BYTES = 4 * MAX_BODY_BYTES
MAX_HEADERS = 1000
MAX_TOTAL_HEADERS = 10000
BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
METHODS = BODY_METHODS | {"GET", "HEAD", "OPTIONS", "TRACE"}
XML_INVALID = re.compile("[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
MANAGED_HEADERS = frozenset({
    "host", "content-length", "connection", "keep-alive", "transfer-encoding", "te",
    "trailer", "upgrade", "proxy-connection", "cookie", "authorization", "proxy-authorization",
})
SOURCE_BASE = "https://raw.githubusercontent.com/apache/jmeter/rel/v5.5/src/"
SOURCES = (
    "components/src/main/java/org/apache/jmeter/control/ModuleController.java",
    "core/src/main/java/org/apache/jmeter/gui/tree/JMeterTreeModel.java",
    "protocol/http/src/main/java/org/apache/jmeter/protocol/http/sampler/HTTPHC4Impl.java",
    "protocol/http/src/main/java/org/apache/jmeter/protocol/http/control/CookieManager.java",
    "components/src/main/java/org/apache/jmeter/sampler/DebugSampler.java",
)


class _Rejected(Exception):
    """Only fixed diagnostic codes cross the generation boundary."""


@dataclass
class _RuntimePlacement:
    plan: RequestPlan
    configs: dict[tuple[str, str], str]
    selection: tuple[Candidate, ...]

    @classmethod
    def prepare(cls, plan: RequestPlan, *, ordinary: bool, json_extractor: str
                ) -> _RuntimePlacement:
        if plan.runtime is None:
            return cls(plan, {}, ())
        model = plan.runtime
        selected: tuple[Candidate, ...] = ()
        if json_extractor == "native":
            from har2load.jmeter_json_extractor import split

            pools = {e["id"]: e["cardinality"] for e in model.extractors
                     if e.get("cardinality") in ("random_one", "all_concat")}
            for var in model.variables:
                source = cast(dict[str, JSONValue], var["source"])
                policy = pools.get(source.get("extractor_id"))
                if policy and plan.jmeter_verified_pools.get(cast(str, var["id"])) != policy:
                    raise runtime.RuntimeRejected("JMETER_RANDOM_POOL_UNVERIFIED" if
                        policy == "random_one" else "JMETER_CONCAT_POOL_UNVERIFIED")
            model, selected = split(model, reserved_names=plan.jmeter_reserved_names,
                                    strict_ids=plan.jmeter_strict_export_ids)
            selected_ids = {c.extractor_id for c in selected}
            missing = sorted(cast(str, eid) for eid in pools if eid not in selected_ids)
            if missing:
                raise runtime.RuntimeRejected("JMETER_RANDOM_EXPORT_UNSUPPORTED" if
                    pools[missing[0]] == "random_one" else "JMETER_CONCAT_EXPORT_UNSUPPORTED")
            # Validate every original field/slot. A native-only predicate is never
            # passed to the strict scheduler; unselected predicates must still fail.
            owned = {c.extractor_id for c in selected}
            runtime.validate_runtime(replace(plan.runtime, extractors=tuple(
                e for e in plan.runtime.extractors if e["id"] not in owned)))
        if selected:
            ids = {v["id"] for v in model.variables}
            order = plan.jmeter_variable_order
            plan = replace(plan, runtime=model, jmeter_variable_order=(
                tuple(v for v in order if v in ids) if order is not None else None))
        prepare = jmeter_native_runtime.pending_configs if ordinary else runtime.prepare
        return cls(plan, prepare(model, MAX_GENERATED_BYTES), selected)


class JMeterGenerator:
    """Build all samplers or return a blocked target with no partial artifact."""

    def __init__(self, *, host_defaults: bool = False, legacy_sampler_labels: bool = False,
                 include_query: bool = False, argument_mode: str = "auto",
                 environment_aliases: dict[str, str] | None = None,
                 udv_groups: dict[str, list[str]] | None = None,
                 json_extractor: str | None = None) -> None:
        self.host_defaults = host_defaults
        self.environment_aliases = environment_aliases
        self.udv_groups = udv_groups
        self.json_extractor = (json_extractor if json_extractor is not None
                               else "native" if environment_aliases is not None else "strict")
        self.legacy_sampler_labels = legacy_sampler_labels
        self.include_query = include_query and not legacy_sampler_labels
        self.argument_mode = "raw" if legacy_sampler_labels else argument_mode

    def generate(self, plan: RequestPlan) -> TargetBuild:
        diagnostics = tuple(replace(item, target=TARGET) for item in plan.diagnostics)
        metadata = _metadata(plan.runtime, len(plan.initial_cookies))
        if self.environment_aliases is not None:
            metadata["environment_policy"] = environment.POLICY
            metadata["sampler_field_policy"] = "native_editable_v1"
            metadata["cache_policy"] = "clear_each_iteration_v1"
            metadata["json_extractor_requested"] = self.json_extractor
            limits = cast(list[JSONValue], metadata["limitations"])
            if plan.runtime:
                limits.remove(runtime.ASSEMBLY_LIMITATION)
            limits.append(environment.LIMITATION)
        if not self.legacy_sampler_labels:
            metadata["sampler_label_policy"] = (
                "endpoint_query_v1" if self.include_query else "endpoint_v1")
            metadata["jmeter_argument_mode"] = self.argument_mode
        if plan.jmeter_layout is not None:
            metadata["business_layout_policy"] = "declared_uc_v1"
        if any(item.severity == "error" for item in diagnostics):
            return TargetBuild(TARGET, diagnostics=diagnostics, metadata=metadata)
        try:
            if self.json_extractor not in ("strict", "native") or (
                    self.json_extractor == "native" and self.environment_aliases is None):
                raise _Rejected("JMETER_OPTIONS_INVALID")
            if self.udv_groups is not None and self.environment_aliases is None:
                raise _Rejected("JMETER_UDV_GROUPS_REQUIRE_ENVIRONMENT")
            if plan.jmeter_layout is not None:
                # Do not copy opaque HAR comments into temporary UC controller properties.
                plan = replace(plan, groups=tuple(replace(g, name="") for g in plan.groups))
            _validate(plan)
            if plan.jmeter_layout is not None and self.legacy_sampler_labels:
                raise _Rejected("JMETER_LAYOUT_INVALID")
            native = self.environment_aliases is not None
            runtime_work = _RuntimePlacement.prepare(plan, ordinary=native,
                                                     json_extractor=self.json_extractor)
            root, mappings = _document(plan, legacy_sampler_labels=self.legacy_sampler_labels,
                                       include_query=self.include_query,
                                       native_fields=native,
                                       argument_mode=("raw" if self.environment_aliases is not None
                                                      else self.argument_mode))
            if runtime_work.plan.runtime is not None:
                placement.attach_plan(root, runtime_work.plan, runtime_work.configs, mappings,
                                      native=native)
            if self.environment_aliases is not None:
                self._ordinary(root, plan, mappings, self.environment_aliases, runtime_work)
                metadata["native_json_extractor_count"] = len(runtime_work.selection)
                if runtime_work.selection:
                    cast(list[JSONValue], metadata["limitations"]).append(
                        "Direct main-sample JSONPath uses native text/default "
                        "semantics; no pre-reset, success guard, type check or JSON escaping. "
                        "Use strict for arbitrary strings, precision or strict source semantics. "
                        "A skipped producer does not write its default.")
                    metadata["random_one_extractor_count"] = sum(
                        c.random_one for c in runtime_work.selection)
                    metadata["all_concat_extractor_count"] = sum(
                        c.selection_policy == "all_concat" for c in runtime_work.selection)
                    if metadata["all_concat_extractor_count"]:
                        cast(list[JSONValue], metadata["limitations"]).append(
                            "Native concat writes a comma-separated _ALL string, empty on no "
                            "matches. On an empty/invalid response or skipped producer, _ALL "
                            "can remain absent or stale; its base default is not an _ALL marker.")
                if sum(1 for _ in root.iter()) > MAX_DOCUMENT_NODES:
                    raise _Rejected("JMETER_OUTPUT_LIMIT")
            elif self.host_defaults:
                hosts.lower(root[0][0], root[0][1], ((root[0][1], plan),))
            data = _serialize(root)
        except (_Rejected, runtime.RuntimeRejected, cookies.CookieRejected,
                 jmeter_labels.LabelRejected, environment.EnvironmentRejected,
                hosts.HostLayoutRejected) as error:
            diagnostic = Diagnostic(str(error), "error", "JMeter generation is blocked.",
                                    target=TARGET)
            return TargetBuild(TARGET, diagnostics=(*diagnostics, diagnostic), metadata=metadata)
        return TargetBuild(TARGET, {ARTIFACT: data}, tuple(mappings), diagnostics, metadata)

    def _ordinary(self, root: ET.Element, plan: RequestPlan, maps: list[dict[str, JSONValue]],
                  aliases: dict[str, str], work: _RuntimePlacement) -> None:
        if plan.runtime is None:
            environment.lower(root, plan, aliases, self.udv_groups, self.argument_mode, maps)
            if self.argument_mode != "raw":
                _editable_tables(root, plan, maps, self.argument_mode, reserve=0)
            return
        model = work.plan.runtime
        assert model is not None
        producers = [node for node in root.iter() if node.tag in {
            "JSR223Sampler", "JSR223PreProcessor", "JSR223PostProcessor"}]
        if work.selection:
            from har2load.jmeter_json_extractor import attach

            attach(root, plan.runtime, work.selection, maps)
        plain = environment.lower(root, plan, aliases, self.udv_groups, self.argument_mode, maps)
        programs = jmeter_native_runtime.prepare_native(model, MAX_GENERATED_BYTES,
                                                       plain_binding_ids=plain)
        _install_configs(producers, work.configs, programs)


def _install_configs(producers: list[ET.Element], pending: dict[tuple[str, str], str],
                     finalized: dict[tuple[str, str], jmeter_native_runtime.Program]) -> None:
    """Resolve each generated lifecycle parameter token exactly once, before serialization."""
    if pending.keys() != finalized.keys():
        raise _Rejected("JMETER_RUNTIME_PLAN_INVALID")
    values = {token: finalized[event] for event, token in pending.items()}
    for node in producers:
        prop = node.find("stringProp[@name='parameters']")
        script = node.find("stringProp[@name='script']")
        if script is None or prop is None or prop.text not in values:
            raise _Rejected("JMETER_RUNTIME_PLAN_INVALID")
        program = values.pop(prop.text)
        prop.text, script.text = program.parameters, program.script
    if values:
        raise _Rejected("JMETER_RUNTIME_PLAN_INVALID")


def _metadata(runtime_plan: RuntimePlan | None = None,
              cookie_count: int = 0) -> dict[str, JSONValue]:
    authored = bool(runtime_plan and extensions.enabled(runtime_plan))
    return {
        "profile": (EXTENSION_RUNTIME_PROFILE if authored
                    else RUNTIME_PROFILE if runtime_plan else GENERATION_PROFILE),
        "profile_version": "4" if authored else "5" if runtime_plan else "1",
        "artifact_kind": "jmx",
        "cookie_policy": COOKIE_POLICY, "initial_cookie_count": cookie_count,
        **({"input_policy": INPUT_POLICY, "generator_policy": GENERATOR_POLICY,
            "response_header_policy": RESPONSE_HEADER_POLICY,
            "udv_encoding": sources.UDV_ENCODING} if runtime_plan else {}),
        **({"output_commit_policy": "per_output_validated_v1"} if authored else {}),
        "native_status_policy": RUNTIME_STATUS_POLICY,
        "compatibility": "unverified", "native_validation": "not_run", "execution": "not_run",
        "intended_baseline": {"jmeter": "5.5", "java": "8"},
        "sources": cast(list[JSONValue], [SOURCE_BASE + path for path in SOURCES]
                        + cookies.SOURCES + (runtime.SOURCES + sources.SOURCES
                                             if runtime_plan else [])),
        "limitations": cast(list[JSONValue], cookies.LIMITATIONS + (runtime.LIMITATIONS
            if runtime_plan else [
            "Structural XML checks do not establish native compatibility or wire parity.",
            "Static literals only; no runtime bindings, extractors, code, or helper execution.",
            "GET, HEAD, OPTIONS and TRACE bodies are unsupported in this profile.",
            "POST/PUT/PATCH/DELETE require explicit Content-Type to avoid native defaults.",
            "Debug Sampler and View Results Tree may expose sensitive live values at runtime.",
            "Cookie state and transport-managed headers are native behavior, not wire literals.",
        ])),
    }


def _captured_strings(plan: RequestPlan) -> Iterator[str]:
    yield from cookies.strings(plan.initial_cookies)
    for group in plan.groups:
        yield group.id
        yield group.name
    for request in plan.requests:
        yield request.id
        yield request.group_id
        yield request.method
        yield request.url
        for name, value in request.headers:
            yield name
            yield value


def _validate(plan: RequestPlan) -> None:
    cookies.validate(plan.initial_cookies)
    if plan.runtime and any(XML_INVALID.search(value) for value in initial_values(plan.runtime)
                            .values()):
        raise _Rejected("JMETER_XML_CHARACTER_UNSUPPORTED")
    if (any(len(request.headers) > MAX_HEADERS for request in plan.requests)
            or sum(len(request.headers) for request in plan.requests) > MAX_TOTAL_HEADERS):
        raise _Rejected("JMETER_HEADER_LIMIT")
    size = sum(len(value) for value in _captured_strings(plan))
    size += sum(len(request.body or b"") for request in plan.requests)
    if size > MAX_GENERATED_BYTES:
        raise _Rejected("JMETER_OUTPUT_LIMIT")
    _topology(plan)
    for value in _property_strings(plan):
        _literal(value)
    if sum(len(r.body or b"") for r in plan.requests) > MAX_TOTAL_BODY_BYTES:
        raise _Rejected("JMETER_BODY_LIMIT")
    for request in plan.requests:
        _request_valid(request, runtime_plan=plan.runtime is not None)
    if plan.runtime is not None and [r.id for r in plan.runtime.requests] != [
        r.id for r in plan.requests
    ]:
        raise _Rejected("JMETER_RUNTIME_PLAN_INVALID")


def _property_strings(plan: RequestPlan) -> Iterator[str]:
    if plan.runtime is None:
        yield from _captured_strings(plan)
        return
    for group in plan.groups:
        yield group.id
        yield group.name
    for request in plan.requests:
        yield request.id
        yield request.group_id
        yield request.method


def _topology(plan: RequestPlan) -> None:
    requests = {request.id: request for request in plan.requests}
    ids = [eid for group in plan.groups for eid in group.exchange_ids]
    valid = bool(requests) and bool(plan.groups) and len(requests) <= MAX_REQUESTS
    valid &= len(requests) == len(plan.requests) == len(ids) == len(set(ids))
    valid &= set(ids) == set(requests)
    valid &= len({g.id for g in plan.groups}) == len(plan.groups)
    valid &= all(g.id and g.exchange_ids for g in plan.groups)
    if not valid:
        raise _Rejected("JMETER_PLAN_INVALID")
    for group in plan.groups:
        if any(not eid or requests[eid].group_id != group.id for eid in group.exchange_ids):
            raise _Rejected("JMETER_PLAN_INVALID")


def _literal(value: str) -> None:
    if "${" in value:
        raise _Rejected("JMETER_METASYNTAX_UNSUPPORTED")
    if XML_INVALID.search(value):
        raise _Rejected("JMETER_XML_CHARACTER_UNSUPPORTED")


def _request_valid(request: NativeRequest, *, runtime_plan: bool = False) -> None:
    if request.method not in METHODS:
        raise _Rejected("JMETER_METHOD_UNSUPPORTED")
    _url_valid(request.url)
    _headers_valid(request.headers)
    if request.body is not None:
        if len(request.body) > MAX_BODY_BYTES:
            raise _Rejected("JMETER_BODY_LIMIT")
        try:
            text = request.body.decode("utf-8")
            if not runtime_plan:
                _literal(text)
        except UnicodeDecodeError:
            raise _Rejected("JMETER_BODY_ENCODING_UNSUPPORTED") from None
        if request.method not in BODY_METHODS:
            raise _Rejected("JMETER_BODY_METHOD_UNSUPPORTED")
    if request.method in BODY_METHODS and not any(
        name.lower() == "content-type" for name, _ in request.headers
    ):
        raise _Rejected("JMETER_CONTENT_TYPE_REQUIRED")


def _url_valid(url: str) -> None:
    try:
        parts = urlsplit(url)
        valid = parts.scheme in {"http", "https"} and bool(parts.hostname)
        valid &= parts.port is None or parts.port > 0
        valid &= "@" not in parts.netloc and "#" not in url and url.isascii()
        valid &= not any(ord(char) <= 32 or ord(char) == 127 for char in url)
    except ValueError:
        valid = False
    if not valid:
        raise _Rejected("JMETER_URL_UNSUPPORTED")


def _headers_valid(headers: tuple[tuple[str, str], ...]) -> None:
    content_types = 0
    for name, value in headers:
        valid = TOKEN.fullmatch(name) is not None and value.isascii()
        valid &= not any(ord(char) < 32 and char != "\t" or ord(char) == 127 for char in value)
        valid &= name.lower() not in MANAGED_HEADERS
        if not valid:
            raise _Rejected("JMETER_HEADER_UNSUPPORTED")
        content_types += name.lower() == "content-type"
    if content_types > 1:
        raise _Rejected("JMETER_HEADER_UNSUPPORTED")


def _property(parent: ET.Element, name: str, value: str | bool, tag: str = "stringProp") -> None:
    if isinstance(value, bool):
        tag, value = "boolProp", str(value).lower()
    ET.SubElement(parent, tag, name=name).text = value


def _component(parent: ET.Element, kind: str, gui: str, name: str) -> tuple[ET.Element, ET.Element]:
    node = ET.SubElement(parent, kind, guiclass=gui, testclass=kind, testname=name, enabled="true")
    return node, ET.SubElement(parent, "hashTree")


def _name(prefix: str, ordinal: int, label: str) -> str:
    return f"{prefix}_{ordinal}_{label[:LABEL_LIMIT]}"


def _map(kind: str, entity_id: str, node: ET.Element, path: list[str]) -> dict[str, JSONValue]:
    _property(node, "TestPlan.comments", entity_id)
    return {"kind": kind, "entity_id": entity_id, "artifact": ARTIFACT,
            "locator": {"component_path": [*path, node.attrib["testname"]],
                        "element_type": node.tag}}


def _document(plan: RequestPlan, *, legacy_sampler_labels: bool, include_query: bool,
              argument_mode: str, native_fields: bool = False,
              ) -> tuple[ET.Element, list[dict[str, JSONValue]]]:
    root = ET.Element("jmeterTestPlan", version="1.2", properties="5.0", jmeter="5.5")
    top = ET.SubElement(root, "hashTree")
    test_plan, children = _component(top, "TestPlan", "TestPlanGui", PLAN_NAME)
    _property(test_plan, "TestPlan.functional_mode", False)
    _property(test_plan, "TestPlan.serialize_threadgroups", False)
    _arguments(test_plan, "TestPlan.user_defined_variables")
    if plan.runtime is not None:
        sources.attach_inputs(test_plan, plan.runtime)
    _cookie_manager(children, plan.initial_cookies)
    debug_tree = placement.thread_group(children)
    mappings: list[dict[str, JSONValue]] = []
    requests = {request.id: request for request in plan.requests}
    labels = {} if legacy_sampler_labels else _sampler_labels(plan, include_query)
    for ordinal, group in enumerate(plan.groups, 1):
        _group(children, debug_tree, group, ordinal, requests, mappings, plan.runtime is not None,
               labels, include_query=include_query, native_fields=native_fields)
    _debug_sampler(debug_tree)
    listener, _ = _component(children, "ResultCollector", "ViewResultsFullVisualizer",
                             "View Results Tree")
    _property(listener, "ResultCollector.error_logging", False)
    _property(listener, "filename", "")
    if plan.jmeter_layout is not None:
        from har2load.jmeter_business import render
        render(root, mappings, plan.jmeter_layout)
    if plan.runtime is None and argument_mode != "raw":
        # Reserve the same headroom for literal and defaults layouts. Otherwise
        # normalizing hosts during composition could change which rows are editable.
        # Defaults: five fixed nodes; at most four alias nodes and one original
        # spelling marker per request (see jmeter_hosts.lower).
        _editable_tables(root, plan, mappings, argument_mode, reserve=5 * (1 + len(requests)))
    return root, mappings


def _editable_tables(root: ET.Element, plan: RequestPlan, mappings: list[dict[str, JSONValue]],
                     mode: str, *, reserve: int) -> None:
    budget = jmeter_arguments.NodeBudget(MAX_DOCUMENT_NODES - sum(1 for _ in root.iter()) - reserve)
    requests = {request.id: request for request in plan.requests}
    request_maps = (m for m in mappings if m["kind"] == "request")
    for node, row in zip(root.iter("HTTPSamplerProxy"), request_maps, strict=True):
        row["argument_representation"] = jmeter_arguments.apply_arguments(
            node, requests[cast(str, row["entity_id"])], mode=mode, budget=budget)


def _sampler_labels(plan: RequestPlan, include_query: bool) -> dict[str, str]:
    variables = plan.runtime.variables if plan.runtime else ()
    names = {cast(str, v["id"]): cast(str, v["name"]) for v in variables}
    runtime_requests = {r.id: r for r in plan.runtime.requests} if plan.runtime else {}
    return {r.id: jmeter_labels.sampler_label(r, runtime_requests.get(r.id), names,
                                              include_query=include_query)
            for r in plan.requests}


def _cookie_manager(parent: ET.Element, initial_cookies: tuple[NativeCookie, ...]) -> None:
    manager, _ = _component(parent, "CookieManager", "CookiePanel", "HTTP Cookie Manager")
    collection = ET.SubElement(manager, "collectionProp", name="CookieManager.cookies")
    cookies.attach(collection, initial_cookies)
    _property(manager, "CookieManager.clearEachIteration", True)
    _property(manager, "CookieManager.controlledByThreadGroup", False)
    _property(manager, "CookieManager.policy", "standard")
    _property(manager, "CookieManager.implementation",
              "org.apache.jmeter.protocol.http.control.HC4CookieHandler")


def _debug_sampler(parent: ET.Element) -> None:
    sampler, _ = _component(parent, "DebugSampler", "TestBeanGUI", "Debug Sampler")
    _property(sampler, "displayJMeterVariables", True)
    _property(sampler, "displayJMeterProperties", False)
    _property(sampler, "displaySystemProperties", False)


def _group(parent: ET.Element, debug: ET.Element, group: NativeGroup, ordinal: int,
           requests: dict[str, NativeRequest], maps: list[dict[str, JSONValue]],
           runtime_plan: bool, labels: dict[str, str], *, include_query: bool,
           native_fields: bool) -> None:
    fragment_name = _name("TF", ordinal, group.name)
    fragment, children = _component(parent, "TestFragmentController", "TestFragmentControllerGui",
                                    fragment_name)
    maps.append(_map("group", group.id, fragment, [PLAN_NAME]))
    transaction, samplers = _component(
        children, "TransactionController", "TransactionControllerGui",
        _name("TC", ordinal, group.name))
    _property(transaction, "TransactionController.parent", False)
    _property(transaction, "TransactionController.includeTimers", False)
    maps.append(_map("transaction", group.id, transaction, [PLAN_NAME, fragment_name]))
    _module(debug, group, ordinal, fragment_name)
    path = [PLAN_NAME, fragment_name, transaction.attrib["testname"]]
    for index, request_id in enumerate(group.exchange_ids, 1):
        label = labels[request_id] if labels else _name("HTTP", index, request_id)
        _literal(label)
        request = requests[request_id]
        node = _sampler(samplers, request, label, runtime_plan and not native_fields)
        if labels and not runtime_plan and request.label_path_bindings:
            _property(node, jmeter_labels.FOLDED_BINDINGS,
                      jmeter_labels.encode_bindings(request.label_path_bindings))
        if include_query and not runtime_plan and request.label_query_bindings:
            _property(node, jmeter_labels.FOLDED_QUERY_BINDINGS,
                      jmeter_labels.encode_bindings(request.label_query_bindings))
        row = _map("request", request_id, node, path)
        row["argument_representation"] = "runtime_assembled" if runtime_plan else "raw_requested"
        cast(dict[str, JSONValue], row["locator"])["request_exchange_id"] = request_id
        maps.append(row)


def _module(parent: ET.Element, group: NativeGroup, ordinal: int, fragment_name: str) -> None:
    module, _ = _component(parent, "ModuleController", "ModuleControllerGui",
                          _name("MC", ordinal, group.name))
    path = ET.SubElement(module, "collectionProp", name="ModuleController.node_path")
    # rel/v5.5 traversal skips segment zero (the GUI tree's synthetic Test Plan root).
    for index, name in enumerate(("Test Plan", PLAN_NAME, fragment_name)):
        _property(path, str(index), name)


def _arguments(parent: ET.Element, name: str) -> ET.Element:
    arguments = ET.SubElement(parent, "elementProp", name=name, elementType="Arguments",
                              guiclass="ArgumentsPanel", testclass="Arguments",
                              testname="Arguments", enabled="true")
    return ET.SubElement(arguments, "collectionProp", name="Arguments.arguments")


def _body(sampler: ET.Element, body: bytes | None) -> None:
    arguments = _arguments(sampler, "HTTPsampler.Arguments")
    _property(sampler, "HTTPSampler.postBodyRaw", body is not None)
    if body is None:
        return
    argument = ET.SubElement(arguments, "elementProp", name="", elementType="HTTPArgument")
    _property(argument, "HTTPArgument.always_encode", False)
    _property(argument, "HTTPArgument.use_equals", False)
    _property(argument, "Argument.name", "")
    _property(argument, "Argument.value", body.decode("utf-8"))
    _property(argument, "Argument.metadata", "=")


def _sampler(parent: ET.Element, request: NativeRequest, label: str,
             runtime_plan: bool = False) -> ET.Element:
    sampler, subtree = _component(parent, "HTTPSamplerProxy", "HttpTestSampleGui",
                                 label)
    _body(sampler, None if runtime_plan else request.body)
    if runtime_plan:
        _property(sampler, "HTTPSampler.path", runtime.FAILED_URL)
        _property(sampler, "HTTPSampler.method", request.method)
    else:
        _address(sampler, request)
    _property(sampler, "HTTPSampler.implementation", "HttpClient4")
    _property(sampler, "HTTPSampler.contentEncoding", "UTF-8")
    for name in ("follow_redirects", "auto_redirects", "image_parser", "DO_MULTIPART_POST"):
        _property(sampler, "HTTPSampler." + name, False)
    _property(sampler, "HTTPSampler.use_keepalive", True)
    if request.headers and not runtime_plan:
        _headers(subtree, request.headers)
    return sampler


def _address(sampler: ET.Element, request: NativeRequest) -> None:
    parts = urlsplit(request.url)
    # Keep escaped query bytes in the path; named arguments would re-encode them.
    path = parts.path or "/"
    if "?" in request.url:
        path += "?" + parts.query
    host = (parts.netloc.split("]", 1)[0] + "]" if parts.netloc.startswith("[")
            else parts.netloc.split(":")[0])
    for name, value in (("method", request.method), ("protocol", parts.scheme), ("domain", host),
                        ("port", str(parts.port) if parts.port is not None else ""),
                        ("path", path)):
        _property(sampler, "HTTPSampler." + name, value)


def _headers(parent: ET.Element, headers: tuple[tuple[str, str], ...]) -> None:
    manager, _ = _component(parent, "HeaderManager", "HeaderPanel", "HTTP Header Manager")
    collection = ET.SubElement(manager, "collectionProp", name="HeaderManager.headers")
    # HTTPHC4Impl.setConnectionHeaders iterates the collection and calls addHeader.
    for name, value in headers:
        header = ET.SubElement(collection, "elementProp", name="", elementType="Header")
        _property(header, "Header.name", name)
        _property(header, "Header.value", value)


class _XMLSink:
    def __init__(self) -> None:
        self.buffer = io.BytesIO()

    def write(self, data: bytes) -> int:
        # XML normalizes literal CR on read; references preserve CR and CRLF bodies.
        encoded = data.replace(b"\r", b"&#13;")
        if self.buffer.tell() + len(encoded) > MAX_GENERATED_BYTES:
            raise _Rejected("JMETER_OUTPUT_LIMIT")
        self.buffer.write(encoded)
        return len(data)


def _serialize(root: ET.Element) -> bytes:
    sink = _XMLSink()
    ET.ElementTree(root).write(sink, encoding="utf-8", xml_declaration=True)
    return sink.buffer.getvalue()
