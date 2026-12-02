"""Bounded offline redirect evidence, independent of grouping and generated requests."""

import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from ipaddress import AddressValueError, IPv6Address

from har2load.domain import Capture, Exchange, Har2LoadError, JSONValue

_STATUSES = frozenset({301, 302, 303, 307, 308})
_PUBLIC_METHODS = frozenset("GET PUT POST PATCH DELETE HEAD OPTIONS TRACE CONNECT".split())
_MAX_EXCHANGES, _MAX_HEADER_ROWS = 10_000, 100_000
_MAX_URI_LENGTH, _MAX_CHARS, _MAX_EXAMPLES = 65_536, 8 * 1024 * 1024, 4
_HTTP_TOKEN = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")
_REFERENCE = re.compile(r"(?:([A-Za-z][A-Za-z0-9.+-]*):)?(?://([^/?#]*))?([^?#]*)(\?[^#]*)?")
_BAD_CHAR = re.compile(r"[^A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]|%(?![0-9A-Fa-f]{2})")
_AUTHORITY = re.compile(r"(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?")
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_MAX_DNS_LENGTH, _MAX_AUTHORITY_LENGTH, _MAX_PORT = 253, 260, 65_535

type _Parts = tuple[str, str, str, str]  # scheme, authority, path, query including '?' if present


def _limit() -> Har2LoadError:
    return Har2LoadError("REDIRECT_INVENTORY_LIMIT", "Redirect inventory exceeds its budget.", 3)


@dataclass
class _Budget:
    chars: int = 0
    headers: int = 0

    def charge(self, value: JSONValue, *, uri: bool = False) -> None:
        if isinstance(value, str):
            self.chars += len(value)
            if self.chars > _MAX_CHARS or (uri and len(value) > _MAX_URI_LENGTH):
                raise _limit()

    def header_rows(self, count: int) -> None:
        self.headers += count
        if self.headers > _MAX_HEADER_ROWS:
            raise _limit()


def _authority_valid(authority: str) -> bool:
    match = _AUTHORITY.fullmatch(authority) if len(authority) <= _MAX_AUTHORITY_LENGTH else None
    if not match or (match[2] is not None and not 0 < int(match[2]) <= _MAX_PORT):
        return False
    host = match[1]
    if host.startswith("["):
        try:
            IPv6Address(host[1:-1])
        except AddressValueError:
            return False
        return True
    host = host.removesuffix(".")
    return (len(host) <= _MAX_DNS_LENGTH
            and all(_DNS_LABEL.fullmatch(label) for label in host.split(".")))


def _reference(value: JSONValue) -> _Parts | None:
    if not isinstance(value, str) or not value or _BAD_CHAR.search(value):
        return None
    uri, _, fragment = value.partition("#")
    parts = _REFERENCE.fullmatch(uri)
    if not parts or "#" in fragment:
        return None
    scheme, authority, path, query = parts.groups()
    if authority is not None and not _authority_valid(authority):
        return None
    if scheme and (scheme.lower() not in ("http", "https") or not authority):
        return None
    if not scheme and authority is None and ":" in path.partition("/")[0]:
        return None
    if any(c in field for c in "[]" for field in (path, query or "", fragment)):
        return None
    return (scheme or "").lower(), (authority or "").lower(), path, query or ""


def _dot_segments(path: str) -> str:
    """RFC 3986 merge of an absolute path, preserving significant empty segments."""
    if not path:
        return ""
    result: list[str] = []
    for segment in path[1:].split("/"):
        if segment == "..":
            if result:
                result.pop()
        elif segment != ".":
            result.append(segment)
    if path.endswith(("/.", "/..")):
        result.append("")
    return "/" + "/".join(result)


def _target(value: JSONValue, base: _Parts | None) -> _Parts | None:
    ref = _reference(value)
    if ref is None:
        return None
    scheme, authority, path, query = ref
    if scheme:
        return scheme, authority, _dot_segments(path), query
    if not base:
        return None
    if authority:
        return base[0], authority, _dot_segments(path), query
    if not path:
        return base[0], base[1], base[2], query or base[3]
    if not path.startswith("/"):
        path = base[2].rpartition("/")[0] + "/" + path
    return base[0], base[1], _dot_segments(path), query


def _object(value: JSONValue) -> dict[str, JSONValue]:
    return value if isinstance(value, dict) else {}


def _method(value: JSONValue, budget: _Budget) -> str | None:
    budget.charge(value)
    return value if isinstance(value, str) and _HTTP_TOKEN.fullmatch(value) else None


def _public_method(method: str | None) -> str:
    return method if method in _PUBLIC_METHODS else "unknown" if method is None else "other"


@dataclass
class _Index:
    postings: dict[_Parts, list[int]] = field(default_factory=lambda: defaultdict(list))
    unknown: list[int] = field(default_factory=list)
    methods: dict[int, str | None] = field(default_factory=dict)

    def add(self, exchange: Exchange, budget: _Budget) -> _Parts | None:
        request = _object(_object(exchange.raw).get("request"))
        url = request.get("url")
        budget.charge(url, uri=True)
        parts = _reference(url)
        self.methods[exchange.index] = _method(request.get("method"), budget)
        if not parts or not parts[0]:
            self.unknown.append(exchange.index)
            return None
        self.postings[parts].append(exchange.index)
        return parts

    def sample(self, matches: list[int], start: int, source: int) -> list[JSONValue]:
        method = self.methods[source]
        result: list[JSONValue] = []
        for index in matches[start:start + _MAX_EXAMPLES]:
            observed = self.methods[index]
            result.append({"source_index": index, "method": _public_method(observed),
                           "same_method": observed == method if method and observed else None})
        return result

    def finish(self) -> None:
        # Sort only private postings, never the capture or output exchanges.
        self.unknown.sort()
        for matches in self.postings.values():
            matches.sort()


def _header_name(row: dict[str, JSONValue], budget: _Budget) -> str | None:
    name = row.get("name")
    budget.charge(name)
    return name if isinstance(name, str) and _HTTP_TOKEN.fullmatch(name) else None


def _locations(response: dict[str, JSONValue], budget: _Budget) -> tuple[str, str | None]:
    headers = response.get("headers", [])
    if not isinstance(headers, list):
        return "invalid", None
    budget.header_rows(len(headers))
    location = None
    for item in headers:
        row = _object(item)
        name = _header_name(row, budget)
        if name is None:
            return "invalid", None
        if len(name) != len("Location") or name.lower() != "location":
            continue
        if location is not None:
            return "duplicate_location", None
        value = row.get("value")
        budget.charge(value, uri=True)
        if not isinstance(value, str) or not (location := value.strip(" \t")):
            return "invalid", None
    return "available", location


def _reconcile(response: dict[str, JSONValue], base: _Parts | None,
               budget: _Budget) -> tuple[str, _Parts | None]:
    state, location = _locations(response, budget)
    if state != "available":
        return state, None
    redirect = response.get("redirectURL", "")
    budget.charge(redirect, uri=True)
    header_url, har_url = _target(location, base), _target(redirect, base)
    if (location and not header_url) or (redirect != "" and not har_url):
        return "invalid", None
    if header_url and har_url:
        return ("agrees", header_url) if header_url == har_url else ("conflict", None)
    if header_url:
        return "location_header", header_url
    return ("redirect_url", har_url) if har_url else ("missing", None)


@dataclass(frozen=True)
class _Evidence:
    index: int
    status: int
    state: str
    target: _Parts | None

    def row(self, requests: _Index) -> dict[str, JSONValue]:
        matches = requests.postings.get(self.target, []) if self.target else []
        first = bisect_right(matches, self.index)
        count = len(matches) - first
        state = "ambiguous" if count > 1 else "one_observed" if count else "none_observed"
        return {"source_index": self.index, "status": self.status,
                "source_method": _public_method(requests.methods[self.index]),
                "location_state": self.state,
                "match_state": state if self.target else "not_assessed",
                "location_header_lead_only": self.state in ("agrees", "location_header"),
                "observed_count": count if self.target else None,
                "later_unindexed_requests": len(requests.unknown) - bisect_right(
                    requests.unknown, self.index),
                "candidates": requests.sample(matches, first, self.index)}


def _collect(capture: Capture) -> tuple[_Index, list[_Evidence]]:
    if len(capture.exchanges) > _MAX_EXCHANGES:
        raise _limit()
    requests, budget = _Index(), _Budget()
    evidence: list[_Evidence] = []
    for exchange in capture.exchanges:
        base = requests.add(exchange, budget)
        response = _object(_object(exchange.raw).get("response"))
        status = response.get("status")
        if type(status) is int and status in _STATUSES:
            state, target = _reconcile(response, base, budget)
            evidence.append(_Evidence(exchange.index, status, state, target))
    requests.finish()
    return requests, evidence


def redirect_inventory(capture: Capture) -> dict[str, JSONValue]:
    """Inspect original HAR order only; never resolve a hostname or materialize a request."""
    requests, evidence = _collect(capture)
    return {"profile": "captured_redirects_v1",
            "basis": "later_source_index_and_http_target_equality_not_causality",
            "url_comparison": "resolved_ascii_http_uri_ignore_fragment_lowercase_scheme_and_host",
            "count_scope": "later_indexable_request_urls_only",
            "requests_scanned": len(capture.exchanges), "requests_unindexed": len(requests.unknown),
            "limits": {"exchanges": _MAX_EXCHANGES, "header_rows": _MAX_HEADER_ROWS,
                       "uri_characters": _MAX_URI_LENGTH, "input_characters": _MAX_CHARS,
                       "examples_per_redirect": _MAX_EXAMPLES},
            "redirects": [item.row(requests) for item in evidence]}
