"""Independent response-body evidence warnings; never synthesize or read external bytes."""

import base64
import binascii
import re
from collections.abc import Iterator

from har2load.domain import JSONValue
from har2load.http1_plan import Obj

_UTF8 = re.compile(r';\s*charset\s*=\s*(?:"utf-8"|utf-8)\s*(?:;|$)', re.I | re.A)
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _count(value: JSONValue) -> int:
    return value if type(value) is int and value >= 0 else -1


def _fields(response: Obj) -> Iterator[tuple[str, str]]:
    rows = response.get("headers")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                name, value = row.get("name"), row.get("value")
                if isinstance(name, str) and isinstance(value, str):
                    yield name.lower(), value.strip(" \t").lower()


def _transfer_comparable(entry: Obj, response: Obj, content: Obj) -> bool:
    if entry.get("cache") or content.get("compression") or response.get("_transferSize") == 0:
        return False
    flags = ("_fromCache", "_fromDiskCache", "_fromMemoryCache", "_servedFromCache",
             "_fromServiceWorker")
    if any(part.get(key) for part in (entry, response) for key in flags):
        return False
    return not any(name in ("transfer-encoding", "content-encoding") and value != "identity"
                   for name, value in _fields(response))


def _embedded_count(content: Obj, text: str) -> int | None:
    if "encoding" in content:
        if content["encoding"] != "base64":
            raise ValueError
        data = base64.b64decode(text, validate=True)
        if base64.b64encode(data).decode("ascii") != text:
            raise ValueError
        return len(data)
    mime = content.get("mimeType")
    if not text or isinstance(mime, str) and _UTF8.search(mime):
        return len(text.encode("utf-8"))
    return None  # The captured character string alone does not establish a byte count.


def _size_conflict(size: int, embedded: int | None, text: str) -> bool:
    if size < 0:
        return False
    return (size == 0) != (text == "") or embedded is not None and size != embedded


def _transfer_conflict(entry: Obj, response: Obj, content: Obj, embedded: int | None) -> bool:
    if not _transfer_comparable(entry, response, content):
        return False
    size = _count(content.get("size")) if embedded is None else embedded
    transferred = _count(response.get("bodySize"))
    if size < 0:
        return False
    # Recorder transfer counts may include protocol overhead. A nonzero
    # difference alone does not contradict a nonempty decoded representation.
    if size == 0 and transferred > 0:
        return True
    return any(name == "content-length" and (value.lstrip("0") or "0") != str(size)
               for name, value in _fields(response))


def _bodyless(request: Obj, response: Obj) -> bool:
    status = response.get("status")
    return request.get("method") == "HEAD" or (
        type(status) is int and (100 <= status < 200 or status in (204, 205, 304)))


def _text_issues(entry: Obj, response: Obj, content: Obj, bodyless: bool) -> Iterator[str]:
    text = content.get("text")
    if not isinstance(text, str):
        if "text" in content or not bodyless:
            yield "INVALID_TEXT" if "text" in content else "TEXT_ABSENT"
        return
    if _SURROGATE.search(text):
        yield "INVALID_TEXT"
        return
    try:
        actual = _embedded_count(content, text)
    except (ValueError, binascii.Error):
        yield "INVALID_ENCODING"
        return
    if _size_conflict(_count(content.get("size")), actual, text):
        yield "SIZE_CONFLICT"
    if not bodyless and _count(content.get("size")) < 0:
        yield "SIZE_UNKNOWN"
    if not bodyless and _transfer_conflict(entry, response, content, actual):
        yield "TRANSFER_CONFLICT"


def _outcome_issues(entry: Obj, request: Obj, response: Obj) -> Iterator[str]:
    status = response.get("status")
    if type(status) is not int or not 100 <= status <= 599:
        yield "STATUS_UNKNOWN"
    if any("_failureText" in p or "_error" in p or p.get("_wasAborted") is True
           for p in (entry, request, response)):
        yield "FAILED_REQUEST"


def body_issues(entry: Obj, request: Obj, response: Obj) -> Iterator[str]:
    yield from _outcome_issues(entry, request, response)
    content = response.get("content", {})
    if not isinstance(content, dict):
        yield "CONTENT_INVALID"
        return
    if any(key in content for key in ("_file", "_sha1")):
        yield "EXTERNAL_CONTENT"
    if any(key in obj and (type(obj[key]) is not int or _count(obj[key]) < 0 and obj[key] != -1)
           for obj, key in ((content, "size"), (response, "bodySize"))):
        yield "INVALID_SIZE"
    bodyless = _bodyless(request, response)
    if bodyless and (content.get("text") or _count(content.get("size")) > 0
                     or _count(response.get("bodySize")) > 0):
        yield "BODYLESS_CONFLICT"
    if ("text" not in content and not bodyless
            and _transfer_conflict(entry, response, content, None)):
        yield "TRANSFER_CONFLICT"
    yield from _text_issues(entry, response, content, bodyless)
