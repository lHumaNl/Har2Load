"""Private HAR inventory and explicit, index-only compilation into a select.har plan."""

import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from har2load import har_selection as selection
from har2load.domain import Har2LoadError, JSONValue
from har2load.http1_body import body_issues
from har2load.presentation import envelope
from har2load.private_output import inside_input, publish_new
from har2load.serialization import canonical_bytes
from har2load.workspace import MAX_CAPTURE_BYTES

type Obj = dict[str, JSONValue]
type Decision = tuple[str, str]
type Route = tuple[str, str, str]

_INVENTORY_LIMIT = MAX_CAPTURE_BYTES
_FIELD_LIMIT = 65_536
_REDIRECTS = (301, 302, 303, 307, 308)
_RESOURCE_TYPES = frozenset(
    "document stylesheet image media font script texttrack xhr fetch eventsource websocket "
    "manifest preflight ping beacon worker sharedworker serviceworker".split()
)
_MIME_CATEGORIES = {
    "text/html": "document", "application/xhtml+xml": "document", "text/css": "stylesheet",
    "application/javascript": "script", "text/javascript": "script", "application/json": "json",
}
_REQUIRED = {"schema_version", "source_sha256", "index_base", "rules"}
_OPTIONAL = {"default", "entry_count"}


def _limit() -> Har2LoadError:
    return Har2LoadError("INVENTORY_LIMIT", "Inventory exceeds its metadata size limit.", 3)


def _obj(value: JSONValue) -> Obj:
    return value if isinstance(value, dict) else {}


def _text(value: JSONValue) -> str | None:
    if not isinstance(value, str):
        return None
    if len(value) > _FIELD_LIMIT:
        raise _limit()
    return value


def _location(value: JSONValue) -> tuple[str | None, str | None]:
    # Never fall back to the original string: even a non-HTTP URL can contain a full body.
    url = _text(value)
    if url and "\\" not in url and not any(ord(c) <= 32 for c in url):
        try:
            parts = urlsplit(url)
            if parts.scheme in ("http", "https", "ws", "wss") and parts.hostname:
                _ = parts.port
                authority = parts.netloc.rpartition("@")[2]
                return f"{parts.scheme}://{authority}", parts.path or "/"
        except ValueError:
            pass
    return None, None


def _category(resource: str | None, mime: str | None) -> str:
    kind = (resource or "").lower()
    if kind in _RESOURCE_TYPES:
        return kind
    media = (mime or "").lower()
    major = media.partition("/")[0]
    if major in ("image", "font"):
        return major
    if major in ("audio", "video"):
        return "media"
    if media.endswith("+json"):
        return "json"
    return _MIME_CATEGORIES.get(media, "other")


def _names(rows: JSONValue) -> list[str]:
    if not isinstance(rows, list):
        return []
    names = [name for row in rows if (name := _text(_obj(row).get("name"))) is not None]
    if sum(map(len, names)) > _FIELD_LIMIT:
        raise _limit()
    return names


def _cookies(message: Obj, header_names: set[str], header: str) -> bool:
    rows = message.get("cookies")
    return header in header_names or (isinstance(rows, list) and bool(rows))


def _signals(request: Obj, response: Obj) -> Obj:
    sent = {s.lower() for s in _names(request.get("headers"))}
    received = {s.lower() for s in _names(response.get("headers"))}
    status = response.get("status")
    target = response.get("redirectURL")
    return {
        "status": status if type(status) is int else None,
        "redirect": (type(status) is int and status in _REDIRECTS)
                    or (isinstance(target, str) and bool(target)) or "location" in received,
        "request_cookie": _cookies(request, sent, "cookie"),
        "response_cookie": _cookies(response, received, "set-cookie"),
    }


def _availability(body: Obj) -> str:
    """Recorded representation only; issues are independent of text presence."""
    if "text" in body:
        text = body["text"]
        if not isinstance(text, str):
            return "invalid"
        return "present" if text else "empty"
    if "_file" in body or "_sha1" in body:
        return "external"
    if isinstance(body.get("params"), list):
        return "params"
    return "unavailable"


def _row(index: int, entry: Obj) -> Obj:
    request, response = _obj(entry.get("request")), _obj(entry.get("response"))
    post, content = _obj(request.get("postData")), _obj(response.get("content"))
    origin, route = _location(request.get("url"))
    mime = (_text(content.get("mimeType")) or "").partition(";")[0].strip() or None
    return {
        "index": index, "comment": _text(entry.get("comment")),
        "method": _text(request.get("method")), "origin": origin, "route": route,
        "category": _category(_text(entry.get("_resourceType")), mime), "mime": mime,
        "request_body": _availability(post), "response_body": _availability(content),
        "body_issues": [*body_issues(entry, request, response)],
        "query_keys": [*_names(request.get("queryString"))],
        "form_keys": [*_names(post.get("params"))],
        **_signals(request, response),
    }


def _compact(start: int, end: int) -> JSONValue:
    if start == end:
        return start
    return [start, end]


def _ranges(indices: list[int]) -> list[JSONValue]:
    result: list[JSONValue] = []
    start = end = indices[0]
    for index in indices[1:]:
        if index != end + 1:
            result.append(_compact(start, end))
            start = index
        end = index
    result.append(_compact(start, end))
    return result


def _groups(rows: list[Obj]) -> tuple[list[Obj], list[Obj]]:
    categories: dict[str, list[int]] = {}
    routes: dict[Route, list[int]] = {}
    for i, row in enumerate(rows):
        categories.setdefault(str(row["category"]), []).append(i)
        method, origin, route = row["method"], row["origin"], row["route"]
        row["route_count"] = None
        if isinstance(method, str) and isinstance(origin, str) and isinstance(route, str):
            routes.setdefault((method, origin, route), []).append(i)
    route_groups: list[Obj] = []
    for (method, origin, route), ids in routes.items():
        for i in ids:
            rows[i]["route_count"] = len(ids)
        route_groups.append({"method": method, "origin": origin, "route": route,
                             "count": len(ids), "indices": _ranges(ids)})
    return [{"category": key, "count": len(ids), "indices": _ranges(ids)}
            for key, ids in categories.items()], route_groups


def _render(pins: Obj, rows: list[Obj]) -> bytes:
    # One row per line permits bounded private review without loading the entire JSON.
    categories, routes = _groups(rows)
    result = bytearray(canonical_bytes(pins)[:-1])
    for key, items in (("categories", categories), ("routes", routes), ("entries", rows)):
        result.extend(f',\n"{key}":['.encode())
        for i, item in enumerate(items):
            result.extend(b",\n" if i else b"\n")
            result.extend(canonical_bytes(item))
            if len(result) > _INVENTORY_LIMIT:
                raise _limit()
        result.extend(b"]")
    result.extend(b"}\n")
    if len(result) > _INVENTORY_LIMIT:
        raise _limit()
    return bytes(result)


def _destinations(inputs: tuple[Path, ...], *outputs: Path | None) -> None:
    try:
        seen: set[tuple[int, int, str]] = set()
        for path in outputs:
            if path is None:
                continue
            selection._unlinked(path)
            parent = path.parent.stat()
            name = unicodedata.normalize("NFC", path.name).casefold()
            key = parent.st_dev, parent.st_ino, name
            if key in seen or inside_input(path, inputs) or path.exists():
                raise Har2LoadError("SELECTION_DESTINATION_EXISTS",
                                    "Use distinct new output files.", 4)
            if not path.parent.is_dir():
                raise OSError
            seen.add(key)
    except (OSError, ValueError, RuntimeError):
        raise Har2LoadError("SELECTION_WRITE_FAILED", "Invalid output destination.", 5) from None


def _pins(digest: str) -> Obj:
    return {"schema_version": "1.0", "index_base": 0, "source_sha256": digest}


def inventory(source: Path, output: Path, *, draft: Path | None = None) -> Obj:
    raw = selection._read(source, MAX_CAPTURE_BYTES)
    entries = selection._entries(raw)
    pins: Obj = {**_pins(selection._digest(raw)), "entry_count": len(entries)}
    _destinations((source,), output, draft)
    rendered = _render(pins, [_row(i, _obj(entry)) for i, entry in enumerate(entries)])
    publish_new(output, rendered, prefix="INVENTORY")
    draft_hash = None
    if draft is not None:
        template = canonical_bytes({
            **pins, "rules": [{"action": None, "reason": "", "indices": []}],
        })
        publish_new(draft, template, prefix="INVENTORY")
        draft_hash = selection._digest(template)
    return envelope("inventory", {
        **pins, "output_sha256": selection._digest(rendered), "draft_sha256": draft_hash,
        "write_performed": True, "redaction": "off", "contains_sensitive_data": True,
    })


def _decision(value: JSONValue, *, rule: bool) -> Decision:
    keys = {"action", "reason", "indices"} if rule else {"action", "reason"}
    if not isinstance(value, dict) or set(value) != keys:
        raise selection._invalid()
    action, reason = value["action"], value["reason"]
    if not isinstance(action, str) or action not in ("keep", "exclude"):
        raise selection._invalid()
    if not isinstance(reason, str) or not selection._REASON.fullmatch(reason):
        raise selection._invalid()
    return action, reason


def _span(value: JSONValue, count: int) -> range:
    if isinstance(value, list) and len(value) == 2:
        start, end = value
    else:
        start = end = value
    if type(start) is not int or type(end) is not int or not 0 <= start <= end < count:
        raise selection._invalid()
    return range(start, end + 1)


def _choices(doc: Obj, count: int) -> list[Decision | None]:
    rules = doc["rules"]
    if not isinstance(rules, list) or len(rules) > count:
        raise selection._invalid()
    choices: list[Decision | None] = [None] * count
    for rule in rules:
        choice = _decision(rule, rule=True)
        indices = _obj(rule).get("indices")
        if not isinstance(indices, list) or not 1 <= len(indices) <= count:
            raise selection._invalid()
        for span in indices:
            for index in _span(span, count):
                if choices[index] is not None:
                    raise selection._invalid()
                choices[index] = choice
    return choices


def _decisions(doc: Obj, count: int) -> list[JSONValue]:
    default = _decision(doc["default"], rule=False) if "default" in doc else None
    decisions: list[JSONValue] = []
    previous = None
    current: Obj = {}
    for index, choice in enumerate(_choices(doc, count)):
        decision = choice or default
        if decision is None:
            raise selection._invalid()
        if decision != previous:
            current = {"start": index, "action": decision[0], "reason": decision[1]}
            decisions.append(current)
            previous = decision
        current["end"] = index
    return decisions


def _compile(doc: Obj, digest: str, count: int) -> tuple[bytes, int]:
    if not _REQUIRED <= doc.keys() <= _REQUIRED | _OPTIONAL or doc["schema_version"] != "1.0":
        raise selection._invalid()
    if type(doc["index_base"]) is not int or doc["index_base"] != 0:
        raise selection._invalid()
    if type(doc.get("entry_count", count)) is not int:
        raise selection._invalid()
    if doc["source_sha256"] != digest or doc.get("entry_count", count) != count:
        raise selection._mismatch()
    rendered = canonical_bytes({**_pins(digest), "decisions": _decisions(doc, count)})
    if len(rendered) > selection._PLAN_LIMIT:
        raise Har2LoadError("SELECTION_LIMIT", "Compiled plan exceeds its size limit.", 3)
    # Check the emitted bytes through the very same parser and range checks as select.har.
    kept = selection._indices(selection._object(rendered), count, digest)
    return rendered, len(kept)


def prepare_selection(source: Path, plan: Path, output: Path | None) -> Obj:
    raw = selection._read(source, MAX_CAPTURE_BYTES)
    compact = selection._read(plan, selection._PLAN_LIMIT)
    digest, count = selection._digest(raw), len(selection._entries(raw))
    rendered, kept = _compile(selection._object(compact), digest, count)
    if output is not None:
        _destinations((source, plan), output)
        publish_new(output, rendered, prefix="SELECTION")
    return envelope("select.plan", {
        "source_sha256": digest, "compact_sha256": selection._digest(compact),
        "plan_sha256": selection._digest(rendered), "entry_count": count,
        "kept_count": kept, "excluded_count": count - kept, "write_performed": output is not None,
        "redaction": "off", "contains_sensitive_data": True,
    })
