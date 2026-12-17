"""Lower verified service settings into a generated (never imported) JMeter tree."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from typing import cast
from urllib.parse import urlsplit

from har2load import (
    jmeter,
    jmeter_arguments,
    jmeter_hosts,
    jmeter_native_fields,
    jmeter_native_runtime,
    jmeter_presentation,
    jmeter_udv_groups,
)
from har2load.domain import JSONValue
from har2load.generation_types import MAX_GENERATED_BYTES, NativeRequest, RequestPlan
from har2load.jmeter_environment_runtime import relative_path
from har2load.jmeter_environment_services import (
    EnvironmentRejected,
    HeaderBudget,
    Origin,
    Service,
    ref,
    services,
)
from har2load.runtime_types import RuntimeRequest, RuntimeSlot

POLICY = "service_environment_v1"
LIMITATION = ("Environment service references are structural. Explicit default ports in captured "
              "Host headers are blocked because HttpClient4 removes them.")
__all__ = ["LIMITATION", "POLICY", "EnvironmentRejected", "lower", "rewrite_url_parameters"]
_INVALID = "JMETER_ENVIRONMENT_PLAN_INVALID"
_HEADER = "JMETER_ENVIRONMENT_HEADER_UNSUPPORTED"
_HOST = "JMETER_ENVIRONMENT_HOST_UNSUPPORTED"
_ENCODING = "encoding"
_JMETER_ESCAPE = re.compile(r"\\(?:[$,\\]|\Z)")


def _set(node: ET.Element, name: str, value: str) -> None:
    prop = node.find(f"stringProp[@name='{name}']")
    if prop is None:
        jmeter._property(node, name, value)
    else:
        prop.text = value


def _address(node: ET.Element, service: Service, *, inherit: bool, defaults: bool = False) -> None:
    for prop, variable in (("domain", service.alias + "Host"), ("protocol", service.protocol),
                           ("port", service.alias + "Port"), ("contentEncoding", _ENCODING)):
        value = "" if inherit or (prop == "contentEncoding" and not defaults) else ref(variable)
        _set(node, "HTTPSampler." + prop, value)


def _primary_groups(groups: dict[str, list[str]] | None, primary: Service,
                    ) -> dict[str, list[str]] | None:
    renames = primary.group_renames()
    if not renames or not isinstance(groups, dict):
        return groups
    # Keep invalid shapes and duplicate assignments visible to the panel validator.
    return {label: [renames.get(name, name) if isinstance(name, str) else name for name in names]
            if isinstance(names, list) else names for label, names in groups.items()}


def _settings(root: ET.Element, known: dict[Origin, Service], agents: dict[str, str],
              groups: dict[str, list[str]] | None) -> None:
    target = {k: v for service in known.values() for k, v in service.variables().items()}
    base = {_ENCODING: "UTF-8", **{name: value for value, name in agents.items()}}
    branch = root[0][1]
    primary = next(iter(known.values()))
    jmeter_udv_groups.attach(branch, target, base, _primary_groups(groups, primary))
    defaults = jmeter_hosts._defaults(branch)
    _address(defaults, primary, inherit=False, defaults=True)


def rewrite_url_parameters(root: ET.Element, plan: RequestPlan, aliases: dict[str, str], *,
                           review_custom_primary_alias: bool = False) -> int:
    """Keep the original URL suffix. Only editable, unbound, whole absolute URLs qualify."""
    known = services((_request_origin(r, None) for r in plan.requests), aliases, set(),
                     review_custom_primary_alias=review_custom_primary_alias)
    requests = {r.id: r for r in plan.requests}
    rewritten = 0
    for node in root.iter("HTTPSamplerProxy"):
        request = requests[node.findtext("*[@name='Har2Load.exchange_id']", "")]
        folded = ({idx for idx, _ in request.label_query_bindings} if request.method == "GET"
                  else set(request.bound_form_positions))
        rows = node.findall(".//elementProp[@elementType='HTTPArgument']")
        for index, row in enumerate(rows):
            if (index in folded or row.findtext("*[@name='HTTPArgument.always_encode']") != "true"):
                continue
            prop = row.find("*[@name='Argument.value']")
            if prop is None or not prop.text:
                continue
            match = re.fullmatch(r"(https?)://([^/?#\s]+)([/?#]\S*)?", prop.text, re.I)
            if not match:
                continue
            try:
                origin = Origin.parse(match[1], match[2])
            except EnvironmentRejected:
                continue
            if service := known.get(origin):
                # Redirect and issuer comparisons may require exact spelling, not just
                # equivalent origins. Do not normalize case, IPv6 or zero-padded ports.
                if match[1] != origin.scheme or match[2] not in (
                        origin.host, origin.host + ":" + origin.port):
                    continue
                prop.text = (ref(service.protocol) + "://" + service.authority_ref(match[2])
                             + (match[3] or ""))
                rewritten += 1
    return rewritten


def _request_origin(request: NativeRequest, dynamic: RuntimeRequest | None) -> Origin:
    parts = urlsplit(request.url)
    origin = Origin.parse(parts.scheme, parts.netloc)
    if dynamic:
        try:
            scheme, authority = jmeter_hosts._fixed(dynamic.url)
        except jmeter_hosts.HostLayoutRejected:
            raise EnvironmentRejected("JMETER_ENVIRONMENT_AUTHORITY_UNSUPPORTED") from None
        netloc = authority.original + (":" + authority.port if authority.port else "")
        if Origin.parse(scheme, netloc) != origin:
            raise EnvironmentRejected(_INVALID)
    if request.method == "DELETE" and (request.body or dynamic and dynamic.body is not None):
        # JMeter getUrl() also appends arguments to a relative DELETE path.
        raise EnvironmentRejected("JMETER_ENVIRONMENT_DELETE_BODY_UNSUPPORTED")
    return origin


def _host(values: tuple[str, ...], service: Service) -> str:
    if len(values) != 1:
        raise EnvironmentRejected(_HOST)
    authority = values[0]
    if Origin.parse(service.origin.scheme, authority) != service.origin:
        raise EnvironmentRejected(_HOST)
    if service.explicit_default(authority):
        raise EnvironmentRejected("JMETER_ENVIRONMENT_HOST_DEFAULT_PORT_UNSUPPORTED")
    return service.authority_ref(authority)


def _bound(dynamic: RuntimeRequest, index: int, name: str, value: str) -> bool:
    header, template = dynamic.headers[index]
    if header != name:
        raise EnvironmentRejected(_INVALID)
    if template.parts == (value,):
        return False
    if (len(template.parts) == 1 and isinstance(slot := template.parts[0], RuntimeSlot)
            and slot.encoding == "header"):
        return True
    raise EnvironmentRejected(_HEADER)


@dataclass
class _HeaderSettings:
    known: dict[Origin, Service]
    reserved: set[str]
    budget: HeaderBudget = field(default_factory=lambda: HeaderBudget(MAX_GENERATED_BYTES))
    agents: dict[str, str] = field(default_factory=dict)

    def value(self, name: str, value: str) -> str:
        if name.lower() != "user-agent":
            return self.budget.rewrite(value, self.known)
        # A plain UDV panel has no runtime decoder for expression/escape syntax.
        if "${" in value or "\\" in value:
            raise EnvironmentRejected(_HEADER)
        if value not in self.agents:
            variable = "userAgent" if not self.agents else f"userAgent{len(self.agents) + 1}"
            if variable in self.reserved:
                raise EnvironmentRejected("JMETER_ENVIRONMENT_NAME_COLLISION")
            self.agents[value] = variable
        return ref(self.agents[value])


def _headers(request: NativeRequest, dynamic: RuntimeRequest | None,
             settings: _HeaderSettings) -> tuple[tuple[str, str], ...]:
    if dynamic and len(dynamic.headers) != len(request.headers):
        raise EnvironmentRejected(_INVALID)
    values: list[tuple[str, str]] = []
    for i, (name, value) in enumerate(request.headers):
        if dynamic and _bound(dynamic, i, name, value):
            slot = cast(RuntimeSlot, dynamic.headers[i][1].parts[0])
            # A header needs a live control-character check; raw interpolation is not equivalent.
            raise jmeter_native_fields.UnsupportedBinding(slot)
        folded = i in request.bound_header_positions
        if folded and not dynamic and name.lower() == "user-agent" and "\\" in value:
            raise EnvironmentRejected(_HEADER)
        updated = value if folded else settings.value(name, value)
        if updated != value and ("${" in value or _JMETER_ESCAPE.search(value)):
            raise EnvironmentRejected(_HEADER)
        if dynamic and updated == value and "${" in value:
            raise EnvironmentRejected(_HEADER)
        values.append((name, updated))
    return tuple(values)


def _header_tree(branch: ET.Element, rows: tuple[tuple[str, str], ...]) -> None:
    for i, node in enumerate(branch[::2]):
        if node.tag == "HeaderManager":
            del branch[2 * i:2 * i + 2]
            break
    if rows:
        jmeter._headers(branch, rows)


@dataclass(frozen=True)
class _Layout:
    known: dict[Origin, Service]
    origins: dict[str, Origin]
    dynamic: dict[str, RuntimeRequest]
    headers: dict[str, tuple[tuple[str, str], ...]]
    requests: dict[str, NativeRequest]
    names: dict[str, str]
    captured_hosts: dict[str, tuple[str, ...]]
    placements: dict[str, tuple[str, int]]

    def apply(self, node: ET.Element, branch: ET.Element) -> None:
        identifier = node.findtext("stringProp[@name='TestPlan.comments']")
        assert identifier is not None
        origin = self.origins[identifier]
        _address(node, self.known[origin], inherit=origin == next(iter(self.known)))
        rows = self.headers[identifier]
        if identifier in self.captured_hosts:
            host = _host(self.captured_hosts[identifier], self.known[origin])
            name, index = self.placements.get(identifier, ("Host", len(rows)))
            if name.lower() != "host" or type(index) is not int or not 0 <= index <= len(rows):
                raise EnvironmentRejected(_INVALID)
            rows = (*rows[:index], (name, host), *rows[index:])
        _header_tree(branch, rows)


def _validate_header_layout(plan: RequestPlan, origins: dict[str, Origin]) -> None:
    captured = plan.jmeter_captured_hosts
    if not plan.jmeter_host_placement.keys() <= captured.keys() <= origins.keys():
        raise EnvironmentRejected(_INVALID)
    counts = [len(r.headers) + len(captured.get(r.id, ())) for r in plan.requests]
    if max(counts) > jmeter.MAX_HEADERS or sum(counts) > jmeter.MAX_TOTAL_HEADERS:
        raise EnvironmentRejected("JMETER_HEADER_LIMIT")


def _layout(root: ET.Element, plan: RequestPlan, aliases: dict[str, str],
            groups: dict[str, list[str]] | None, *, review_custom_primary_alias: bool) -> _Layout:
    dynamic = {r.id: r for r in plan.runtime.requests} if plan.runtime else {}
    origins = {r.id: _request_origin(r, dynamic.get(r.id)) for r in plan.requests}
    _validate_header_layout(plan, origins)
    reserved = set(jmeter_hosts._names(plan.runtime)) if plan.runtime else set()
    reserved.update(plan.jmeter_reserved_names)
    names = (jmeter_native_runtime.binding_names(plan.runtime, plan.jmeter_reserved_names)
             if plan.runtime else {})
    known = services(origins.values(), aliases, reserved,
                     review_custom_primary_alias=review_custom_primary_alias)
    settings = _HeaderSettings(known, reserved)
    # Assign userAgent ordinals in capture order, before visiting authored sampler geometry.
    headers = {r.id: _headers(r, dynamic.get(r.id), settings) for r in plan.requests}
    _settings(root, known, settings.agents, groups)
    return _Layout(known, origins, dynamic, headers, {r.id: r for r in plan.requests},
                   names, plan.jmeter_captured_hosts,
                   plan.jmeter_host_placement)


def lower(root: ET.Element, plan: RequestPlan, aliases: dict[str, str],
          groups: dict[str, list[str]] | None, mode: str,
          mappings: list[dict[str, JSONValue]], *,
          review_custom_primary_alias: bool = False) -> frozenset[str]:
    layout = _layout(root, plan, aliases, groups,
                     review_custom_primary_alias=review_custom_primary_alias)
    for branch in root.iter("hashTree"):
        for sampler, tree in zip(branch[::2], branch[1::2], strict=True):
            if sampler.tag == "HTTPSamplerProxy":
                layout.apply(sampler, tree)
    jmeter_presentation.finalize(root, mappings)
    plain_bindings: set[str] = set()
    if layout.dynamic:
        assert plan.runtime is not None
        direct = jmeter_native_runtime.json_exports(plan.runtime)
        bounds = jmeter_native_fields.FieldBounds(plan.runtime)
        # Count the actual raw rows, headers, processors, cache and panels first.
        available = jmeter.MAX_DOCUMENT_NODES - sum(1 for _ in root.iter())
        budget = jmeter_arguments.NodeBudget(available)
        maps = {row["entity_id"]: row for row in mappings if row["kind"] == "request"}
        key = f"stringProp[@name='{jmeter_presentation.EXCHANGE_PROPERTY}']"
        for node in root.iter("HTTPSamplerProxy"):
            identifier = node.findtext(key, "")
            dynamic = layout.dynamic[identifier]
            relative = replace(dynamic, url=relative_path(dynamic.url))
            request = layout.requests[identifier]
            representation = jmeter_native_fields.render(
                node, request, relative, layout.names, mode, budget=budget, bounds=bounds,
                direct_json=direct)
            maps[identifier]["argument_representation"] = representation
            if representation == "editable":
                # GET rows consume query slots. POST rows consume only body slots:
                # its separate URL query still requires percent-encoded exports.
                table = relative.url if request.method == "GET" else relative.body
                assert table is not None
                plain_bindings.update(p.binding_id for p in table.parts
                                      if isinstance(p, RuntimeSlot) and p.encoding == "form")
    return frozenset(plain_bindings)
