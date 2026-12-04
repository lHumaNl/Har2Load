"""Compatibility checks for an offline HAR representation, not a wire translator."""

import ipaddress
import re
from dataclasses import dataclass, field

from har2load.domain import JSONValue

type Obj = dict[str, JSONValue]
SIDES = ("request", "response")
HTTP11 = "HTTP/1.1"
_H1 = {"http/1.0", "http/1.1"}
_H2 = {"h2", "http/2", "http/2.0"}
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_VALUE = re.compile(r"[\t\x20-\x7e\x80-\xff]*")
_URL = re.compile(r"(https?)://([^/?#]+)([/?][a-z0-9._~!$&'()*+,;=:@/?%-]*)?", re.I | re.A)
_AUTH = re.compile(r"(\[[a-fA-F0-9:.]+\]|[a-zA-Z0-9.-]+)(?::([0-9]{1,5}))?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_UNSUPPORTED_FIELDS = {"connection", "proxy-connection", "keep-alive", "transfer-encoding",
                       "upgrade", "http2-settings", "trailer", "te"}
_PSEUDO = {"request": {":scheme", ":method", ":path", ":authority"}, "response": {":status"}}
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_MAX_HEADER_ROWS = 4096


class Block(Exception):
    """Only fixed diagnostic codes and source-relative pointers leave the planner."""

    def __init__(self, code: str, pointer: str) -> None:
        self.code = "HTTP1_" + code
        self.pointer = pointer


def version(part: Obj) -> str:
    value = part.get("httpVersion")
    if not isinstance(value, str):
        return "missing" if "httpVersion" not in part else "unsupported"
    return value.lower() if value.lower() in _H1 | _H2 else "unsupported"


def has_pseudo(part: Obj) -> bool:
    rows = part.get("headers")
    return isinstance(rows, list) and any(
        isinstance(r, dict) and isinstance(n := r.get("name"), str) and n.startswith(":")
        for r in rows)


def _host(host: str) -> str:
    if host.startswith("["):
        return str(ipaddress.IPv6Address(host[1:-1]))
    name = host.lower().removesuffix(".")
    if len(name) > 253 or not all(_LABEL.fullmatch(label) for label in name.split(".")):
        raise ValueError
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", name.rsplit(".", 1)[-1]):
        return str(ipaddress.IPv4Address(name)) + host[len(name):]
    return host.lower()  # A trailing root dot is observable; do not silently strip it.


def _authority(value: str, scheme: str, pointer: str) -> tuple[str, int]:
    try:
        match = _AUTH.fullmatch(value)
        if not match:
            raise ValueError
        port = int(match[2]) if match[2] else (443 if scheme == "https" else 80)
        if not 1 <= port <= 65535:
            raise ValueError
        return _host(match[1]), port
    except ValueError:
        raise Block("AUTHORITY_INVALID", pointer) from None


@dataclass(frozen=True)
class Target:
    scheme: str
    authority: str
    origin: tuple[str, int]
    path: str
    method: str


def _target(request: Obj) -> Target:
    url, method = request.get("url"), request.get("method")
    if not isinstance(method, str) or not _TOKEN.fullmatch(method):
        raise Block("METHOD_INVALID", "/request/method")
    if not isinstance(url, str) or not (m := _URL.fullmatch(url)) or _BAD_ESCAPE.search(url):
        raise Block("URL_INVALID", "/request/url")
    scheme, authority, path = m[1].lower(), m[2], m[3] or ""
    # Do not parse/re-encode the query: even a trailing empty '?' is significant.
    return Target(scheme, authority, _authority(authority, scheme, "/request/url"),
                  path if path.startswith("/") else "/" + path, method)


@dataclass
class SidePlan:
    rewrite_version: bool
    removed: set[int] = field(default_factory=set)
    rename_authority: int | None = None
    append_host: str | None = None


type Plan = dict[str, SidePlan]


def _pairs(part: Obj, side: str) -> list[tuple[str, str, Obj]]:
    rows = part.get("headers")
    if not isinstance(rows, list):
        raise Block("HEADERS_INVALID", f"/{side}/headers")
    if len(rows) > _MAX_HEADER_ROWS:
        raise Block("HEADER_LIMIT", f"/{side}/headers")
    pairs = []
    for i, row in enumerate(rows):
        loc = f"/{side}/headers/{i}"
        if not isinstance(row, dict):
            raise Block("HEADER_INVALID", loc)
        name, value = row.get("name"), row.get("value")
        if not isinstance(name, str) or not (name.startswith(":") or _TOKEN.fullmatch(name)):
            raise Block("HEADER_NAME_INVALID", loc + "/name")
        if not isinstance(value, str) or not _VALUE.fullmatch(value):
            raise Block("HEADER_VALUE_INVALID", loc + "/value")
        pairs.append((name, value, row))
    return pairs


def _grpc(value: JSONValue) -> bool:
    return isinstance(value, str) and value.partition(";")[0].strip().lower().partition("+")[0] in {
        "application/grpc", "application/grpc-web", "application/grpc-web-text"}


def _supported(part: Obj, side: str, *, converting: bool) -> None:
    if "_webSocketMessages" in part:
        raise Block("TRANSPORT_UNSUPPORTED", f"/{side}/_webSocketMessages")
    for key in ("trailers", "_trailers"):
        if converting and key in part and part[key] != []:
            raise Block("TRANSPORT_UNSUPPORTED", f"/{side}/{key}")
    body = "postData" if side == "request" else "content"
    metadata = part.get(body)
    if isinstance(metadata, dict) and _grpc(metadata.get("mimeType")):
        raise Block("GRPC_UNSUPPORTED", f"/{side}/{body}/mimeType")


def _transport_field(key: str, value: str, loc: str, *, converting: bool) -> None:
    if (key == "upgrade" or key.startswith("sec-websocket-")
            or converting and key in _UNSUPPORTED_FIELDS):
        raise Block("TRANSPORT_UNSUPPORTED", loc)
    if key.startswith("grpc-") or (key == "content-type" and _grpc(value)):
        raise Block("GRPC_UNSUPPORTED", loc)


def _ordinary(name: str, value: str, seen: set[str], target: Target | None, loc: str) -> None:
    key = name.lower()
    _transport_field(key, value, loc, converting=True)
    if key in ("host", "content-length") and key in seen:
        raise Block("SINGLETON_DUPLICATE", loc)
    if target is not None and key == "cookie" and key in seen:
        raise Block("SPLIT_COOKIE_UNSUPPORTED", loc)
    if key == "content-length" and not re.fullmatch(r"[0-9]+", value.strip(" \t")):
        raise Block("LENGTH_INVALID", loc)
    if key == "host" and target is not None:
        if _authority(value.strip(" \t"), target.scheme, loc) != target.origin:
            raise Block("HOST_CONFLICT", loc)
    seen.add(key)


def _pseudo(name: str, value: str, target: Target | None, status: int, loc: str) -> None:
    if target is None:
        if value != str(status):  # The only allowed response pseudo-field is :status.
            raise Block("PSEUDO_CONFLICT", loc)
    elif name == ":authority":
        if _authority(value, target.scheme, loc) != target.origin:
            raise Block("AUTHORITY_CONFLICT", loc)
    elif name == ":scheme":
        if value.lower() != target.scheme:
            raise Block("SCHEME_CONFLICT", loc)
    elif value != {":method": target.method, ":path": target.path}[name]:
        raise Block("PSEUDO_CONFLICT", loc)


def _pseudo_edit(plan: SidePlan, name: str, row: Obj, index: int, has_host: bool, loc: str) -> None:
    if name == ":authority" and not has_host:
        plan.rename_authority = index  # Preserve the row, extensions and escaped value verbatim.
    elif row.keys() - {"name", "value"}:
        raise Block("PSEUDO_METADATA_UNREPRESENTABLE", loc)
    else:
        plan.removed.add(index)


def _insert_host(plan: SidePlan, target: Target, count: int) -> None:
    if plan.rename_authority is None:
        if count - len(plan.removed) >= _MAX_HEADER_ROWS:
            raise Block("HEADER_LIMIT", "/request/headers")
        plan.append_host = target.authority


def _side_plan(part: Obj, side: str, status: int) -> SidePlan:
    target = _target(part) if side == "request" else None
    pairs = _pairs(part, side)
    has_host = any(n.lower() == "host" for n, _, _ in pairs)
    plan = SidePlan(part["httpVersion"] != HTTP11)
    seen: set[str] = set()
    for i, (name, value, row) in enumerate(pairs):
        loc = f"/{side}/headers/{i}"
        if not name.startswith(":"):
            _ordinary(name, value, seen, target, loc)
            continue
        if name not in _PSEUDO[side] or name in seen:
            raise Block("PSEUDO_INVALID", loc)
        seen.add(name)
        _pseudo(name, value, target, status, loc)
        _pseudo_edit(plan, name, row, i, has_host, loc)
    if target is not None and not has_host:
        _insert_host(plan, target, len(pairs))
    return plan


def _status(response: Obj, *, converting: bool) -> int:
    status = response.get("status")
    if type(status) is not int or not 100 <= status <= 599:
        raise Block("STATUS_INVALID", "/response/status")
    reason = response.get("statusText", "")
    if converting and (not isinstance(reason, str) or not _VALUE.fullmatch(reason)):
        raise Block("STATUS_TEXT_INVALID", "/response/statusText")
    return status


def _reject_tunnel(entry: Obj, parts: dict[str, Obj]) -> None:
    if "_webSocketMessages" in entry or entry.get("_resourceType") == "websocket":
        raise Block("TRANSPORT_UNSUPPORTED", "")
    method = parts["request"].get("method")
    if isinstance(method, str) and method.upper() == "CONNECT":
        raise Block("TUNNEL_UNSUPPORTED", "/request/method")
    if parts["response"].get("status") == 101:
        raise Block("TRANSPORT_UNSUPPORTED", "/response/status")


def plan_entry(entry: Obj, parts: dict[str, Obj]) -> Plan | None:
    _reject_tunnel(entry, parts)
    changed: dict[str, Obj] = {}
    for side, part in parts.items():
        if version(part) not in _H1 | _H2:
            raise Block("VERSION_UNSUPPORTED", f"/{side}/httpVersion")
        if not isinstance(part.get("headers"), list):
            raise Block("HEADERS_INVALID", f"/{side}/headers")
        converting = version(part) in _H2 or has_pseudo(part)
        _supported(part, side, converting=converting)
        if converting:
            changed[side] = part
        else:
            for i, (name, value, _) in enumerate(_pairs(part, side)):
                _transport_field(name.lower(), value, f"/{side}/headers/{i}", converting=False)
    if not changed:
        return None
    status = _status(parts["response"], converting="response" in changed)
    return {side: _side_plan(part, side, status) for side, part in changed.items()}
