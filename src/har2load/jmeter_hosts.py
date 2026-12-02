"""Host layout for verified generator trees, never an arbitrary JMX importer."""

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import AddressValueError, IPv6Address
from itertools import takewhile
from typing import cast
from urllib.parse import urlsplit

from har2load import jmeter_runtime
from har2load.domain import JSONValue
from har2load.generation_types import RequestPlan
from har2load.runtime_types import RuntimePlan, RuntimeTemplate

ORIGINAL = "Har2Load.original_domain"
DOMAIN = "HTTPSampler.domain"
MAIN = "mainHost"
_UDV = "elementProp[@name='TestPlan.user_defined_variables']/collectionProp"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_AUTHORITY = re.compile(r"(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]+))?")
_PREFIX = re.compile(r"(https?)://([^/?#]+)([/\?]|\Z)")
_MAX_DNS_LENGTH = 253
_MAX_PORT = 65535
_MAX_AUTHORITY = _MAX_DNS_LENGTH + len(".:65535")
_UNSUPPORTED = "JMETER_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED"


class HostLayoutRejected(ValueError):
    """Fixed, value-free capability diagnostic."""


def host_variables(hosts: Iterable[str]) -> dict[str, str]:
    """Map canonical hosts to aliases, breaking frequency ties by first occurrence."""
    return {host: MAIN if index == 1 else f"host{index}" for index, (host, _) in
            enumerate(Counter(hosts).most_common(), 1)}


def _canonical(host: str) -> str:
    if host.startswith("[") and host.endswith("]") and "%" not in host:
        try:
            return f"[{IPv6Address(host[1:-1]).compressed}]"
        except AddressValueError:
            raise HostLayoutRejected(_UNSUPPORTED) from None
    name = host.lower().removesuffix(".")
    if not (len(name) <= _MAX_DNS_LENGTH and all(_LABEL.fullmatch(s) for s in name.split("."))):
        raise HostLayoutRejected(_UNSUPPORTED)
    # Preserve absolute DNS spelling: stripping a trailing dot may affect HTTP/cookies.
    return host.lower()


@dataclass(frozen=True)
class _Authority:
    original: str
    canonical: str
    port: str


def _authority(netloc: str) -> _Authority:
    match = _AUTHORITY.fullmatch(netloc) if len(netloc) <= _MAX_AUTHORITY else None
    if not match:
        raise HostLayoutRejected(_UNSUPPORTED)
    port = int(match[2]) if match[2] else None
    if port is not None and not 0 < port <= _MAX_PORT:
        raise HostLayoutRejected(_UNSUPPORTED)
    return _Authority(match[1], _canonical(match[1]), "" if port is None else str(port))


def canonical_authority(netloc: str) -> str:
    """Check the entire authority including port; return the canonical JMeter host only."""
    return _authority(netloc).canonical


def _fixed(template: RuntimeTemplate) -> tuple[str, _Authority]:
    literals = list(takewhile(lambda part: isinstance(part, str), template.parts))
    match = _PREFIX.match("".join(cast(list[str], literals)))
    if not match or (not match[3] and len(literals) != len(template.parts)):
        # A slot abutting the authority might change it, even if all current values look safe.
        raise HostLayoutRejected(_UNSUPPORTED)
    return match[1], _authority(match[2])


def _property(node: ET.Element, name: str, value: str) -> None:
    ET.SubElement(node, "stringProp", name=name).text = value


def _defaults(branch: ET.Element) -> None:
    node = ET.Element("ConfigTestElement", guiclass="HttpDefaultsGui",
                      testclass="ConfigTestElement", testname="HTTP Request Defaults",
                      enabled="true")
    # JMeter 5.5 UrlConfigGui.configure reads this property even for domain-only defaults.
    arguments = ET.SubElement(node, "elementProp", name="HTTPsampler.Arguments",
                              elementType="Arguments", guiclass="HTTPArgumentsPanel",
                              testclass="Arguments", testname="User Defined Variables",
                              enabled="true")
    ET.SubElement(arguments, "collectionProp", name="Arguments.arguments")
    _property(node, DOMAIN, "${mainHost}")
    branch[0:0] = [node, ET.Element("hashTree")]


def _entries(plan: ET.Element, aliases: dict[str, str]) -> None:
    collection = plan.find(_UDV)
    assert collection is not None
    for host, alias in aliases.items():
        entry = ET.SubElement(collection, "elementProp", name=alias, elementType="Argument")
        for key, value in (("name", alias), ("value", host), ("metadata", "=")):
            _property(entry, "Argument." + key, value)


def _names(runtime: RuntimePlan) -> Iterable[str]:
    for variable in runtime.variables:
        yield cast(str, variable["name"])
        source = cast(dict[str, JSONValue], variable["source"])
        if source["kind"] == "external":
            yield cast(str, source["key"])


def _scalar_fields(tree: ET.Element, runtime: RuntimePlan) -> None:
    if runtime.blocks or runtime.helpers:
        raise HostLayoutRejected("JMETER_HOST_DEFAULTS_AUTHORED_UNSUPPORTED")
    by_id = {r.id: r.url for r in runtime.requests}
    for sampler in tree.iter("HTTPSamplerProxy"):
        identifier = sampler.findtext("stringProp[@name='TestPlan.comments']")
        assert identifier is not None
        scheme, authority = _fixed(by_id[identifier])
        _property(sampler, DOMAIN, authority.original)
        _property(sampler, "HTTPSampler.protocol", scheme)
        _property(sampler, "HTTPSampler.port", authority.port)
    # Only request preparation materializes an address. Never rewrite the
    # iteration initializer under a Flow Control Action.
    for branch in tree.iter("hashTree"):
        for node, children in zip(branch[::2], branch[1::2], strict=True):
            if node.tag == "HTTPSamplerProxy":
                script = children.find("JSR223PreProcessor/stringProp[@name='script']")
                assert script is not None
                script.text = jmeter_runtime.HOST_DEFAULTS_SCRIPT


def _rows(tree: ET.Element, model: RequestPlan) -> Iterable[tuple[ET.Element, str]]:
    if model.runtime is not None:
        _scalar_fields(tree, model.runtime)
    else:
        for request in model.requests:
            canonical_authority(urlsplit(request.url).netloc)  # Before _address lost empty ports.
    for sampler in tree.iter("HTTPSamplerProxy"):
        domain = sampler.find(f"stringProp[@name='{DOMAIN}']")
        assert domain is not None and domain.text
        canonical = _canonical(domain.text)
        if model.runtime is None and domain.text != canonical:
            # Scalar configs already retain their authority; canonical static hosts use the UDV.
            _property(sampler, ORIGINAL, domain.text)
        yield domain, canonical


def lower(plan: ET.Element, branch: ET.Element,
          inputs: Iterable[tuple[ET.Element, RequestPlan]]) -> None:
    """Apply one policy before sharing so each caller counts, in effective order."""
    rows: list[tuple[ET.Element, str]] = []
    reserved: set[str] = set()
    for tree, model in inputs:
        rows.extend(_rows(tree, model))
        if model.runtime is not None:
            reserved.update(_names(model.runtime))
    aliases = host_variables(host for _, host in rows)
    if not reserved.isdisjoint(aliases.values()):
        raise HostLayoutRejected("JMETER_HOST_DEFAULTS_NAME_COLLISION")
    _entries(plan, aliases)
    _defaults(branch)
    for domain, host in rows:
        alias = aliases[host]
        domain.text = "" if alias == MAIN else "${" + alias + "}"
