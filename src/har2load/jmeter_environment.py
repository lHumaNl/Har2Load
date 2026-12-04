"""Lower verified service settings into a generated (never imported) JMeter tree."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from har2load import jmeter, jmeter_hosts, jmeter_udv_groups
from har2load import jmeter_environment_runtime as runtime
from har2load.generation_types import MAX_GENERATED_BYTES, NativeRequest, RequestPlan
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
__all__ = ["LIMITATION", "POLICY", "EnvironmentRejected", "lower"]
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


def _settings(root: ET.Element, known: dict[Origin, Service], agents: dict[str, str],
              groups: dict[str, list[str]] | None) -> None:
    target = {k: v for service in known.values() for k, v in service.variables().items()}
    base = {_ENCODING: "UTF-8", **{name: value for value, name in agents.items()}}
    branch = root[0][1]
    jmeter_hosts._defaults(branch)
    _address(branch[0], next(iter(known.values())), inherit=False, defaults=True)
    jmeter_udv_groups.attach(branch, target, base, groups)


def _request_origin(request: NativeRequest, dynamic: RuntimeRequest | None) -> Origin:
    parts = urlsplit(request.url)
    origin = Origin.parse(parts.scheme, parts.netloc)
    if dynamic:
        scheme, authority = jmeter_hosts._fixed(dynamic.url)
        netloc = authority.original + (":" + authority.port if authority.port else "")
        if Origin.parse(scheme, netloc) != origin:
            raise EnvironmentRejected(_INVALID)
    if request.method == "DELETE" and request.body:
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


@dataclass(frozen=True)
class _Headers:
    values: tuple[tuple[str, str], ...]
    runtime_rows: tuple[int, ...]

    def insert_host(self, name: str, position: int, value: str) -> "_Headers":
        if (name.lower() != "host" or type(position) is not int
                or not 0 <= position <= len(self.values)):
            raise EnvironmentRejected(_INVALID)
        return _Headers((*self.values[:position], (name, value), *self.values[position:]),
                        self.runtime_rows)

    def row_map(self, host_index: int) -> str:
        # Configuration rows exclude Host; native HeaderManager indices include it.
        return ",".join(f"{i}:{i + int(0 <= host_index <= i)}" for i in self.runtime_rows)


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
             settings: _HeaderSettings) -> _Headers:
    if dynamic and len(dynamic.headers) != len(request.headers):
        raise EnvironmentRejected(_INVALID)
    values: list[tuple[str, str]] = []
    rows = []
    for i, (name, value) in enumerate(request.headers):
        bound = dynamic and _bound(dynamic, i, name, value)
        folded = i in request.bound_header_positions
        if folded and not dynamic and name.lower() == "user-agent" and "\\" in value:
            raise EnvironmentRejected(_HEADER)
        updated = value if bound or folded else settings.value(name, value)
        if updated != value and ("${" in value or _JMETER_ESCAPE.search(value)):
            raise EnvironmentRejected(_HEADER)
        if dynamic and (bound or (updated == value and ("${" in value or "\\" in value))):
            rows.append(i)  # Keep opaque text and binding values out of the expression compiler.
            updated = ""
        values.append((name, updated))
    return _Headers(tuple(values), tuple(rows))


def _header_tree(branch: ET.Element, rows: _Headers) -> None:
    for i, node in enumerate(branch[::2]):
        if node.tag == "HeaderManager":
            del branch[2 * i:2 * i + 2]
            break
    if rows.values:
        jmeter._headers(branch, rows.values)


@dataclass(frozen=True)
class _Layout:
    known: dict[Origin, Service]
    origins: dict[str, Origin]
    dynamic: dict[str, RuntimeRequest]
    headers: dict[str, _Headers]
    captured_hosts: dict[str, tuple[str, ...]]
    placements: dict[str, tuple[str, int]]

    def apply(self, node: ET.Element, branch: ET.Element) -> None:
        identifier = node.findtext("stringProp[@name='TestPlan.comments']")
        assert identifier is not None
        origin = self.origins[identifier]
        _address(node, self.known[origin], inherit=origin == next(iter(self.known)))
        dynamic = self.dynamic.get(identifier)
        rows = self.headers[identifier]
        host_index = -1
        if identifier in self.captured_hosts:
            host = _host(self.captured_hosts[identifier], self.known[origin])
            name, host_index = self.placements.get(identifier, ("Host", len(rows.values)))
            rows = rows.insert_host(name, host_index, host)
        _header_tree(branch, rows)
        if dynamic:
            _set(node, runtime.ROWS, rows.row_map(host_index))
            runtime.attach(branch)


def _validate_header_layout(plan: RequestPlan, origins: dict[str, Origin]) -> None:
    captured = plan.jmeter_captured_hosts
    if not plan.jmeter_host_placement.keys() <= captured.keys() <= origins.keys():
        raise EnvironmentRejected(_INVALID)
    counts = [len(r.headers) + len(captured.get(r.id, ())) for r in plan.requests]
    if max(counts) > jmeter.MAX_HEADERS or sum(counts) > jmeter.MAX_TOTAL_HEADERS:
        raise EnvironmentRejected("JMETER_HEADER_LIMIT")


def _layout(root: ET.Element, plan: RequestPlan, aliases: dict[str, str],
            groups: dict[str, list[str]] | None) -> _Layout:
    dynamic = {r.id: r for r in plan.runtime.requests} if plan.runtime else {}
    origins = {r.id: _request_origin(r, dynamic.get(r.id)) for r in plan.requests}
    _validate_header_layout(plan, origins)
    reserved = set(jmeter_hosts._names(plan.runtime)) if plan.runtime else set()
    reserved.update(plan.jmeter_reserved_names)
    known = services(origins.values(), aliases, reserved)
    settings = _HeaderSettings(known, reserved)
    # Assign userAgent ordinals in capture order, before visiting authored sampler geometry.
    headers = {r.id: _headers(r, dynamic.get(r.id), settings) for r in plan.requests}
    _settings(root, known, settings.agents, groups)
    return _Layout(known, origins, dynamic, headers, plan.jmeter_captured_hosts,
                   plan.jmeter_host_placement)


def lower(root: ET.Element, plan: RequestPlan, aliases: dict[str, str],
          groups: dict[str, list[str]] | None = None) -> None:
    layout = _layout(root, plan, aliases, groups)
    for branch in root.iter("hashTree"):
        for sampler, tree in zip(branch[::2], branch[1::2], strict=True):
            if sampler.tag == "HTTPSamplerProxy":
                layout.apply(sampler, tree)
    if sum(1 for _ in root.iter()) > jmeter.MAX_DOCUMENT_NODES:
        raise EnvironmentRejected("JMETER_OUTPUT_LIMIT")
