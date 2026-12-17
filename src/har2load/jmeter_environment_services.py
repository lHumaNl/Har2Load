"""Service identities and validated references for the opt-in environment layout."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from har2load import jmeter_hosts as hosts

_PORTS = {"http": "80", "https": "443"}
_PRIMARY = "main"
_COLLISION = "JMETER_ENVIRONMENT_NAME_COLLISION"
_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_ORIGIN = re.compile(r"(https?)://([^/?#]+)", re.ASCII | re.IGNORECASE)
_ATOM = re.compile(r'[^ \t"]+')


class EnvironmentRejected(ValueError):
    """Only fixed diagnostics, never the rejected authority, cross the public boundary."""


def ref(name: str) -> str:
    return "${" + name + "}"


@dataclass(frozen=True)
class Origin:
    scheme: str
    host: str
    port: str

    @classmethod
    def parse(cls, scheme: str, authority: str) -> "Origin":
        scheme = scheme.lower()
        try:
            parts = hosts._authority(authority)
        except hosts.HostLayoutRejected:
            raise EnvironmentRejected("JMETER_ENVIRONMENT_AUTHORITY_UNSUPPORTED") from None
        if scheme not in _PORTS:
            raise EnvironmentRejected("JMETER_ENVIRONMENT_AUTHORITY_UNSUPPORTED")
        return cls(scheme, parts.canonical, parts.port or _PORTS[scheme])


@dataclass(frozen=True)
class Service:
    origin: Origin
    alias: str
    protocol: str
    previous_alias: str | None = None

    def variables(self) -> dict[str, str]:
        origin = self.origin
        return {self.protocol: origin.scheme, self.alias + "Host": origin.host,
                self.alias + "Port": origin.port, self.alias + "PortSuffix":
                "" if origin.port == _PORTS[origin.scheme] else ":" + origin.port}

    def group_renames(self) -> dict[str, str]:
        """Only actual endpoint variables migrate; shared protocol stays independent."""
        if self.previous_alias is None:
            return {}
        return {self.previous_alias + name.removeprefix(self.alias): name
                for name in self.variables() if name != "protocol"}

    def authority_ref(self, captured: str) -> str:
        # A service may appear with *both* :443 and an omitted port in the same header.
        has_port = bool(captured.partition("]")[2]) if captured.startswith("[") else ":" in captured
        if has_port and captured.rpartition(":")[2] != self.origin.port:
            raise EnvironmentRejected("JMETER_ENVIRONMENT_PORT_SPELLING_UNSUPPORTED")
        explicit_default = self.explicit_default(captured)
        suffix = (":" + ref(self.alias + "Port") if explicit_default
                  else ref(self.alias + "PortSuffix"))
        return ref(self.alias + "Host") + suffix

    def explicit_default(self, authority: str) -> bool:
        return (self.origin.port == _PORTS[self.origin.scheme] and
                authority.endswith(":" + self.origin.port))


def _aliases(values: dict[str, str], known: set[Origin]) -> dict[Origin, str]:
    result: dict[Origin, str] = {}
    for key, alias in values.items():
        match = _ORIGIN.fullmatch(key) if isinstance(key, str) else None
        if not match or not isinstance(alias, str) or not _ALIAS.fullmatch(alias):
            raise EnvironmentRejected("JMETER_ENVIRONMENT_ALIAS_INVALID")
        origin = Origin.parse(*match.groups())
        if origin not in known:
            raise EnvironmentRejected("JMETER_ENVIRONMENT_SERVICE_UNKNOWN")
        if origin in result:
            raise EnvironmentRejected("JMETER_ENVIRONMENT_ALIAS_AMBIGUOUS")
        result[origin] = alias
    return result


def _ranked_aliases(order: Iterable[Origin], aliases: dict[str, str]) -> dict[Origin, str]:
    ranked = Counter(order).most_common()
    declared = _aliases(aliases, {origin for origin, _ in ranked})
    requested = {origin: declared.get(origin, _PRIMARY if i == 1 else f"service{i}")
                 for i, (origin, _) in enumerate(ranked, 1)}
    # A previous group member must never silently move from a secondary service.
    if len(set(requested.values())) != len(requested):
        raise EnvironmentRejected(_COLLISION)
    return requested


def services(order: Iterable[Origin], aliases: dict[str, str], reserved: set[str], *,
             review_custom_primary_alias: bool = False) -> dict[Origin, Service]:
    requested = _ranked_aliases(order, aliases)
    shared = len({o.scheme for o in requested}) == 1
    result: dict[Origin, Service] = {}
    used = {"encoding", "protocol"} if shared else {"encoding"}
    for index, (origin, original) in enumerate(requested.items()):
        alias = _PRIMARY if index == 0 and not review_custom_primary_alias else original
        service = Service(origin, alias, "protocol" if shared else alias + "Protocol",
                          original if original != alias else None)
        names = set(service.variables()) - ({"protocol"} if shared else set())
        if not used.isdisjoint(names) or not reserved.isdisjoint(service.group_renames()):
            raise EnvironmentRejected(_COLLISION)
        used.update(names)
        result[origin] = service
    if not used.isdisjoint(reserved):
        raise EnvironmentRejected(_COLLISION)
    return result


def _quoted_end(value: str, i: int) -> int:
    while i < len(value):
        if value[i] == '"':
            return i + 1
        i += 2 if value[i] == "\\" else 1
    return len(value)


def _link_tail(value: str, i: int) -> int:
    """Skip Link parameters through their next unquoted comma, not into the next URI."""
    while i < len(value) and value[i] in " \t":
        i += 1
    if i < len(value) and value[i] == ";":
        while i < len(value) and value[i] != ",":
            i = _quoted_end(value, i + 1) if value[i] == '"' else i + 1
    return i


def _addresses(value: str) -> Iterator[tuple[int, int]]:
    """Scan once; quoted text is opaque, as is everything inside an outer URI."""
    i = 0
    while i < len(value):
        if value[i] in " \t,":
            i += 1
        elif value[i] == '"':
            i = _quoted_end(value, i + 1)
        elif value[i] == "<":
            end = value.find(">", i + 1)
            if end < 0:
                return
            if end + 1 == len(value) or value[end + 1] in ",; \t":
                yield i + 1, end
            i = _link_tail(value, end + 1)
        else:
            word = _ATOM.match(value, i)
            assert word is not None
            yield i, word.end() - int(value[word.end() - 1] == ",")
            i = word.end()


def _replacement(value: str, start: int, end: int, known: dict[Origin, Service]
                 ) -> tuple[int, str] | None:
    prefix = _ORIGIN.match(value, start, end)
    if not prefix:
        return None
    try:
        origin = Origin.parse(*prefix.groups())
    except EnvironmentRejected:
        return None  # Includes userinfo and opaque/invalid authorities.
    if (service := known.get(origin)) is None:
        return None
    return prefix.end(), ref(service.protocol) + "://" + service.authority_ref(prefix[2])


@dataclass
class HeaderBudget:
    remaining: int

    def _charge(self, length: int) -> None:
        self.remaining -= length
        if self.remaining < 0:
            raise EnvironmentRejected("JMETER_OUTPUT_LIMIT")

    def rewrite(self, value: str, known: dict[Origin, Service]) -> str:
        """Bound aggregate expansion *before* joining; never recurse into a matched URL."""
        self._charge(len(value))
        if "://" not in value:
            return value
        pieces: list[str] = []
        cursor = 0
        for start, end in _addresses(value):
            if match := _replacement(value, start, end, known):
                stop, replacement = match
                self._charge(max(0, len(replacement) - (stop - start)))
                pieces.extend((value[cursor:start], replacement))
                cursor = stop
        if not pieces:
            return value
        pieces.append(value[cursor:])
        return "".join(pieces)
