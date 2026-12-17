"""Independent, offline JMX serializer for static and scalar-runtime profiles.

Property contracts were inspected in Apache JMeter rel/v5.5 source; see metadata.
XML structure is not evidence of native loading, wire parity, or runtime safety.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import replace
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

from har2load import jmeter_arguments, jmeter_labels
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
from har2load.runtime_sources import initial_values
from har2load.runtime_types import (
    EXTENSION_RUNTIME_PROFILE,
    RUNTIME_PROFILE,
    RuntimePlan,
    RuntimeSlot,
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


def _native_extractors(plan: RequestPlan) -> tuple[Candidate, ...]:
    from har2load.jmeter_json_extractor import select

    model = plan.runtime
    if model is None:
        return ()
    selection = select(model, reserved_names=plan.jmeter_reserved_names,
                       excluded_ids=plan.jmeter_ineligible_exports)
    selected = {c.extractor_id for c in selection}
    policies = {e["id"]: e["cardinality"] for e in model.extractors}
    for var in model.variables:
        source = cast(dict[str, JSONValue], var["source"])
        policy = policies.get(source.get("extractor_id"))
        if (policy in ("random_one", "all_concat") and
                plan.jmeter_verified_pools.get(cast(str, var["id"])) != policy):
            raise runtime.RuntimeRejected("JMETER_RANDOM_POOL_UNVERIFIED" if policy == "random_one"
                else "JMETER_CONCAT_POOL_UNVERIFIED", entity_id=cast(str, var["id"]))
    for eid in sorted(cast(str, e) for e in policies if e not in selected):
        code = {"random_one": "JMETER_RANDOM_EXPORT_UNSUPPORTED",
                "all_concat": "JMETER_CONCAT_EXPORT_UNSUPPORTED"}.get(str(policies[eid]),
                    "JMETER_NATIVE_EXTRACTOR_UNSUPPORTED")
        raise runtime.RuntimeRejected(code, entity_id=eid)
    return selection


def _binding_maps(plan: RuntimePlan, maps: list[dict[str, JSONValue]]) -> None:
    mapped = {m["entity_id"] for m in maps if m["kind"] == "binding"}
    requests = {m["entity_id"]: m["locator"] for m in maps if m["kind"] == "request"}
    for request in plan.requests:
        for template in runtime.templates(request):
            for slot in template.parts:
                if isinstance(slot, RuntimeSlot) and slot.binding_id not in mapped:
                    loc = cast(dict[str, JSONValue], requests[request.id])
                    maps.append({"target": TARGET, "kind": "binding", "entity_id": slot.binding_id,
                                 "artifact": ARTIFACT, "locator": dict(loc)})
                    mapped.add(slot.binding_id)


class JMeterGenerator:
    """Build all samplers or return a blocked target with no partial artifact."""

    def __init__(self, *, host_defaults: bool | None = None, legacy_sampler_labels: bool = False,
                 include_query: bool = False, argument_mode: str = "auto",
                 environment_aliases: dict[str, str] | None = None,
                 udv_groups: dict[str, list[str]] | None = None,
                 json_extractor: str | None = None) -> None:
        self.host_defaults = host_defaults
        self.environment_aliases = environment_aliases
        self.udv_groups = udv_groups
        self.json_extractor = json_extractor or "native"
        self.legacy_sampler_labels = legacy_sampler_labels
        self.include_query = include_query and not legacy_sampler_labels
        self.argument_mode = "raw" if legacy_sampler_labels else argument_mode

    def generate(self, plan: RequestPlan) -> TargetBuild:
        diagnostics = tuple(replace(item, target=TARGET) for item in plan.diagnostics)
        aliases = self.environment_aliases
        if (plan.runtime and aliases is None and self.host_defaults is None
                and not self.legacy_sampler_labels):
            aliases = {}  # Default dynamic output always uses editable native fields.
        metadata = _metadata(plan.runtime, len(plan.initial_cookies))
        if aliases is not None:
            metadata["environment_policy"] = environment.POLICY
            metadata["sampler_field_policy"] = "native_editable_v1"
            metadata["cache_policy"] = "clear_each_iteration_v1"
            metadata["json_extractor_requested"] = self.json_extractor
            limits = cast(list[JSONValue], metadata["limitations"])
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
            if self.json_extractor != "native":
                raise _Rejected("JMETER_OPTIONS_INVALID")
            if self.udv_groups is not None and aliases is None:
                raise _Rejected("JMETER_UDV_GROUPS_REQUIRE_ENVIRONMENT")
            if plan.jmeter_layout is not None:
                # Do not copy opaque HAR comments into temporary UC controller properties.
                plan = replace(plan, groups=tuple(replace(g, name="") for g in plan.groups))
            _validate(plan)
            if plan.jmeter_layout is not None and self.legacy_sampler_labels:
                raise _Rejected("JMETER_LAYOUT_INVALID")
            native = aliases is not None
            loops = (plan.jmeter_layout or {}).get("row_loops")
            polls = (plan.jmeter_layout or {}).get("polling_loops")
            if polls and not native:
                raise _Rejected("JMETER_POLLING_REQUIRES_NATIVE_LAYOUT")
            if loops and not native:
                raise _Rejected("JMETER_ROW_LOOP_REQUIRES_NATIVE_LAYOUT")
            if plan.runtime and not native:
                raise _Rejected("JMETER_NATIVE_FIELDS_REQUIRE_ORDINARY_LAYOUT")
            selection = _native_extractors(plan)
            root, mappings = _document(plan, legacy_sampler_labels=self.legacy_sampler_labels,
                                       include_query=self.include_query,
                                       argument_mode="raw" if native else self.argument_mode)
            if aliases is not None:
                self._ordinary(root, plan, mappings, aliases, selection)
                rewritten = environment.rewrite_url_parameters(
                    root, plan, aliases,
                    review_custom_primary_alias=plan.review_custom_primary_alias)
                if rewritten:
                    metadata["embedded_origin_references"] = rewritten
                if plan.runtime and any(c.input_name or "${" in c.expression for c in selection):
                    metadata["extractor_chain_policy"] = "native_ordered_v1"
                    cast(list[JSONValue], metadata["limitations"]).append(
                        "Variable predicates require restricted live IDs. Native filters do not "
                        "enforce uniqueness. Dependent pools were not sampled during preparation.")
                counts = {c.component_type for c in selection}
                if any(c.component_type == "RegexExtractor" and not c.input_name
                       for c in selection):
                    from har2load.jmeter_text_extractor import HEADER, LIMITATION, POLICIES
                    metadata["response_header_policy"] = POLICIES[HEADER]
                    cast(list[JSONValue], metadata["limitations"]).append(LIMITATION)
                metadata["native_extractor_count"] = len(selection)
                metadata["native_json_extractor_count"] = sum(
                    c.component_type == "JSONPostProcessor" for c in selection)
                if "JMESPathExtractor" in counts:
                    metadata["native_jmespath_extractor_count"] = sum(c.jmespath for c in selection)
                    cast(list[JSONValue], metadata["sources"]).append(
                        "https://raw.githubusercontent.com/apache/jmeter/rel/v5.6.2/src/components/"
                        "src/main/java/org/apache/jmeter/extractor/json/jmespath/"
                        "JMESPathExtractor.java")
                    limits.append("Bounded JMESPath: live shapes, rank precision and ties "
                                  "are not validated by the native extractor.")
                if plan.runtime and any(
                        isinstance(p, RuntimeSlot) and p.encoding == "inner_json"
                        for r in plan.runtime.requests if r.body for p in r.body.parts):
                    metadata["inner_json_policy"] = "native_inner_scalar_v1"
                    limits.append("Dynamic strings inside encoded JSON must remain free of "
                                  "double quotes, backslashes and controls. No live escaping.")
                metadata["native_extractor_types"] = cast(JSONValue, sorted(counts))
                metadata["random_one_extractor_count"] = sum(c.random_one for c in selection)
                metadata["all_concat_extractor_count"] = sum(
                    c.selection_policy == "all_concat" for c in selection)
                metadata["local_groovy_count"] = sum(
                    n.tag.startswith("JSR223") for n in root.iter())
                if plan.runtime and any(b.get("json_string_outputs") for b in plan.runtime.blocks):
                    metadata["local_json_string_policy"] = "author_escaped_contents_v1"
                    cast(list[JSONValue], metadata["limitations"]).append(
                        "The author supplies JSON string contents without outer quotes, "
                        "including on failure. Escaping and live output size are not verified.")
                if plan.runtime and any(
                        isinstance(p, RuntimeSlot) and (p.encoding == "path" or n.method == "POST")
                        for n, r in zip(plan.requests, plan.runtime.requests, strict=True)
                        for p in r.url.parts):
                    metadata["url_binding_policy"] = "native_urlencode_v1"
                    if any(isinstance(p, RuntimeSlot) and p.unreserved
                           for r in plan.runtime.requests for p in r.url.parts):
                        metadata["url_binding_policy"] = "explicit_unreserved_v1"
                        cast(list[JSONValue], metadata["limitations"]).append(
                            "Bare URL references require unreserved ASCII tokens at runtime.")
                    cast(list[JSONValue], metadata["limitations"]).append(
                        "URL slots require decoded inputs. Live path IDs must be nonempty, "
                        "printable, space-free and not dot segments; no runtime guard is added.")
                if metadata["all_concat_extractor_count"]:
                    cast(list[JSONValue], metadata["limitations"]).append(
                        "The _ALL export can remain absent or stale on a skipped/failed producer.")
                if loops:
                    from har2load.jmeter_row_loops import install

                    install(root, mappings, cast(list[dict[str, JSONValue]], loops), metadata,
                            legacy=plan.review_indexed_loops, reserved=plan.jmeter_reserved_names)
                if polls:
                    from har2load import jmeter_polling

                    jmeter_polling.install(root, mappings, cast(list[dict[str, JSONValue]], polls),
                                           metadata, plan.jmeter_reserved_names,
                                           historical=plan.review_poll_version)
                if sum(1 for _ in root.iter()) > MAX_DOCUMENT_NODES:
                    raise _Rejected("JMETER_OUTPUT_LIMIT")
            elif self.host_defaults:
                hosts.lower(root[0][0], root[0][1], ((root[0][1], plan),))
            data = _serialize(root)
        except (_Rejected, runtime.RuntimeRejected, cookies.CookieRejected,
                 jmeter_labels.LabelRejected, environment.EnvironmentRejected,
                hosts.HostLayoutRejected) as error:
            diagnostic = Diagnostic(str(error), "error", "Cannot represent this plan with native "
                                    "JMeter components and explicitly declared local scripts.",
                                    target=TARGET,
                                    entity_id=getattr(error, "entity_id", None))
            return TargetBuild(TARGET, diagnostics=(*diagnostics, diagnostic), metadata=metadata)
        return TargetBuild(TARGET, {ARTIFACT: data}, tuple(mappings), diagnostics, metadata)

    def _ordinary(self, root: ET.Element, plan: RequestPlan, maps: list[dict[str, JSONValue]],
                  aliases: dict[str, str], selection: tuple[Candidate, ...]) -> None:
        if plan.runtime is None:
            environment.lower(root, plan, aliases, self.udv_groups, self.argument_mode, maps,
                              review_custom_primary_alias=plan.review_custom_primary_alias)
            if self.argument_mode != "raw":
                _editable_tables(root, plan, maps, self.argument_mode, reserve=0)
            return
        from har2load.jmeter_json_extractor import attach
        from har2load.jmeter_local_groovy import attach as attach_local

        attach(root, plan.runtime, selection, maps)
        attach_local(root, plan.runtime, maps)
        _binding_maps(plan.runtime, maps)
        environment.lower(root, plan, aliases, self.udv_groups, self.argument_mode, maps,
                          review_custom_primary_alias=plan.review_custom_primary_alias)


def _metadata(runtime_plan: RuntimePlan | None = None,
              cookie_count: int = 0) -> dict[str, JSONValue]:
    authored = bool(runtime_plan and extensions.enabled(runtime_plan))
    return {
        "profile": (EXTENSION_RUNTIME_PROFILE if authored
                    else RUNTIME_PROFILE if runtime_plan else GENERATION_PROFILE),
        "profile_version": "4" if authored else "5" if runtime_plan else "1",
        "artifact_kind": "jmx",
        "cookie_policy": COOKIE_POLICY, "initial_cookie_count": cookie_count,
        "script_policy": "native_or_explicit_local_v1",
        "compatibility": "unverified", "native_validation": "not_run", "execution": "not_run",
        "intended_baseline": {"jmeter": "5.5", "java": "8"},
        "sources": cast(list[JSONValue],
                        [SOURCE_BASE + path for path in SOURCES] + cookies.SOURCES),
        "limitations": cast(list[JSONValue], cookies.LIMITATIONS + [
            "Structural XML checks do not establish native compatibility or wire parity.",
            "Direct extractors use native defaults; skipped producers do not reset variables.",
            "Native variable substitution does not provide generic JSON escaping or type checks.",
            "Explicit local scripts are authored behavior, never executed during preparation.",
            "Debug Sampler and View Results Tree may expose sensitive live values at runtime.",
        ]),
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
              argument_mode: str,
              ) -> tuple[ET.Element, list[dict[str, JSONValue]]]:
    root = ET.Element("jmeterTestPlan", version="1.2", properties="5.0", jmeter="5.5")
    top = ET.SubElement(root, "hashTree")
    test_plan, children = _component(top, "TestPlan", "TestPlanGui", PLAN_NAME)
    _property(test_plan, "TestPlan.functional_mode", False)
    _property(test_plan, "TestPlan.serialize_threadgroups", False)
    _arguments(test_plan, "TestPlan.user_defined_variables")
    mappings: list[dict[str, JSONValue]] = []
    if plan.runtime is not None:
        sources.attach_inputs(root, plan.runtime, mappings)
    _cookie_manager(children, plan.initial_cookies)
    debug_tree = placement.thread_group(children)
    requests = {request.id: request for request in plan.requests}
    labels = {} if legacy_sampler_labels else _sampler_labels(plan, include_query)
    for ordinal, group in enumerate(plan.groups, 1):
        _group(children, debug_tree, group, ordinal, requests, mappings, plan.runtime is not None,
               labels, include_query=include_query)
    _debug_sampler(debug_tree)
    listener, _ = _component(children, "ResultCollector", "ViewResultsFullVisualizer",
                             "View Results Tree")
    _property(listener, "ResultCollector.error_logging", False)
    _property(listener, "filename", "")
    if plan.jmeter_layout is not None:
        from har2load.jmeter_business import render
        render(root, mappings, plan.jmeter_layout,
               original_titles=plan.review_short_fragment_titles)
    if plan.runtime is None and argument_mode != "raw":
        # Reserve the same headroom for literal and defaults layouts. Otherwise
        # normalizing hosts during composition could change which rows are editable.
        # Defaults and visible panel: eight fixed nodes; four alias nodes and one original
        # spelling marker per request (see jmeter_hosts.lower).
        _editable_tables(root, plan, mappings, argument_mode, reserve=8 + 5 * len(requests))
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
           runtime_plan: bool, labels: dict[str, str], *, include_query: bool) -> None:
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
        node = _sampler(samplers, request, label)
        if labels and not runtime_plan and request.label_path_bindings:
            _property(node, jmeter_labels.FOLDED_BINDINGS,
                      jmeter_labels.encode_bindings(request.label_path_bindings))
        if include_query and not runtime_plan and request.label_query_bindings:
            _property(node, jmeter_labels.FOLDED_QUERY_BINDINGS,
                      jmeter_labels.encode_bindings(request.label_query_bindings))
        row = _map("request", request_id, node, path)
        row["argument_representation"] = "raw_requested"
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


def _sampler(parent: ET.Element, request: NativeRequest, label: str) -> ET.Element:
    sampler, subtree = _component(parent, "HTTPSamplerProxy", "HttpTestSampleGui", label)
    _body(sampler, request.body)
    _address(sampler, request)
    _property(sampler, "HTTPSampler.implementation", "HttpClient4")
    _property(sampler, "HTTPSampler.contentEncoding", "UTF-8")
    for name in ("follow_redirects", "auto_redirects", "image_parser", "DO_MULTIPART_POST"):
        _property(sampler, "HTTPSampler." + name, False)
    _property(sampler, "HTTPSampler.use_keepalive", True)
    if request.headers:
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
