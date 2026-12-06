"""Derive a sampler-relative template without moving slots into the authority."""

from itertools import takewhile
from typing import cast
from urllib.parse import urlsplit

from har2load import jmeter_hosts as hosts
from har2load.jmeter_environment_services import EnvironmentRejected
from har2load.runtime_types import RuntimeTemplate


def relative_path(template: RuntimeTemplate) -> RuntimeTemplate:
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
