"""Prepare only sampler-relative paths and binding-owned headers in environment mode."""

import xml.etree.ElementTree as ET
from dataclasses import replace
from itertools import takewhile
from typing import cast
from urllib.parse import urlsplit

from har2load import jmeter_hosts as hosts
from har2load import jmeter_runtime as runtime
from har2load.jmeter_environment_services import EnvironmentRejected
from har2load.runtime_types import RuntimePlan, RuntimeTemplate

ROWS = "Har2Load.runtime_header_rows"
_ASSEMBLY = r'''def assemble = {
    def path = render(cfg.request.url)
    if (!path.startsWith('/')) fail()
    def body = cfg.request.body == null ? null : render(cfg.request.body)
    def manager = sampler.getHeaderManager()
    def rows = sampler.getPropertyAsString('Har2Load.runtime_header_rows')
    def updates = rows.tokenize(',').collect {
        def indices = it.split(':')
        def pair = cfg.request.headers[Integer.parseInt(indices[0])]
        def header = manager.get(Integer.parseInt(indices[1]))
        if (header.name != pair[0]) fail()
        [header, render(pair[1])]
    }
    updates.each { pair -> pair[0].setValue(pair[1]) }
    sampler.setArguments(new Arguments())
    sampler.setPostBodyRaw(body != null)
    if (body != null) sampler.addNonEncodedArgument('', body, '')
    // Unlike setPath, this assignment does not parse a GET query into arguments.
    sampler.setProperty('HTTPSampler.path', path)
}'''
SCRIPT = runtime.SCRIPT.replace(runtime.DEFAULT_ASSEMBLY, _ASSEMBLY)


def _relative(template: RuntimeTemplate) -> RuntimeTemplate:
    try:
        hosts._fixed(template)  # Reject any slot which could change the authority.
    except hosts.HostLayoutRejected:
        raise EnvironmentRejected("JMETER_ENVIRONMENT_AUTHORITY_UNSUPPORTED") from None
    head = list(takewhile(lambda part: isinstance(part, str), template.parts))
    prefix = "".join(cast(list[str], head))
    parts = urlsplit(prefix)
    offset = len(parts.scheme) + len("://") + len(parts.netloc)
    path = prefix[offset:]
    return RuntimeTemplate((path if path.startswith("/") else "/" + path,
                            *template.parts[len(head):]))


def relative_plan(plan: RuntimePlan) -> RuntimePlan:
    return replace(plan, requests=tuple(replace(r, url=_relative(r.url)) for r in plan.requests))


def attach(branch: ET.Element) -> None:
    """Replace only the request-local preparer; initialization and authored code stay unchanged."""
    pre = branch.find("JSR223PreProcessor/stringProp[@name='script']")
    if pre is None or pre.text != runtime.SCRIPT:
        raise EnvironmentRejected("JMETER_ENVIRONMENT_RUNTIME_UNSUPPORTED")
    pre.text = SCRIPT
