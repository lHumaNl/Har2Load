"""Bounded HTTP/1.x messages for an offline, decoded SAZ *view*, not a replay.

Absolute ASCII targets, ASCII HTTP fields and embedded bodies only. Text requires
UTF-8/ASCII or a textual MIME default. A base64 body with a content coding needs
both its decoded size and a different encoded byte count. We never decompress
or recover omitted bytes from external files or cookie arrays. A separately
marked, opt-in view can canonically serialize ordered URL-encoded POST fields.
"""

import base64
import binascii
import ipaddress
import re
from collections import Counter
from dataclasses import dataclass
from typing import Never
from urllib.parse import parse_qsl, urlencode

from har2load.domain import Har2LoadError, JSONValue
from har2load.media import mime_signature

type _Obj = dict[str, JSONValue]
type _Pairs = list[tuple[str, str]]
type _Issues = list[str] | None
_BODY_LIMIT = 16 * 1024 * 1024
_REVIEW_BODY_LIMIT = 32 * 1024 * 1024
_HEAD_LIMIT = 1024 * 1024
_FIELD_LIMIT = 64 * 1024
_ROW_LIMIT = 1000
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_COOKIE_OCTETS = r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*"
_COOKIE_VALUE = re.compile(rf'(?:{_COOKIE_OCTETS}|"{_COOKIE_OCTETS}")')
_VALUE = re.compile(r"[\x20-\x7e\t]*")
_URL = re.compile(r"(https?)://([^/?#]+)([/?][A-Za-z0-9._~!$&'()*+,;=:@/?%-]*)?", re.I | re.A)
_AUTH = re.compile(r"(\[[a-fA-F0-9:.]+\]|[a-zA-Z0-9.-]+)(?::([0-9]{1,5}))?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_MEDIA_NAME = r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}"
_MEDIA = re.compile(rf"{_MEDIA_NAME}/{_MEDIA_NAME}")
_BOUNDARY = re.compile(r"[0-9A-Za-z'()+_,./:=? -]{0,69}[0-9A-Za-z'()+_,./:=?-]")
_BAD_ESCAPE = re.compile(r"%(?![a-fA-F0-9]{2})")
_MARKER = "X-Har2Load-Body-Status"
_FRAMING = {"content-length", "transfer-encoding", "content-encoding"}
_TEXT_TYPES = {"application/json", "application/xml", "application/javascript",
               "application/x-www-form-urlencoded"}
_FAILURE_FIELDS = {"httpVersion", "status", "statusText", "headers", "cookies", "content",
                   "redirectURL", "bodySize", "headersSize", "_transferSize", "_failureText",
                   "comment"}


class _Block(Exception):
    def __init__(self, code: str, reason: str) -> None:
        self.code, self.reason = code, reason


def _fail(code: str, reason: str) -> Never:
    raise _Block(code, reason)


def _object(value: JSONValue) -> _Obj:
    if not isinstance(value, dict):
        _fail("STRUCTURE", "Required message object is missing or invalid.")
    return value


def _matches(value: JSONValue, pattern: re.Pattern[str], code: str, reason: str) -> str:
    if not isinstance(value, str) or len(value) > _FIELD_LIMIT or not pattern.fullmatch(value):
        _fail(code, reason)
    return value


def _version(obj: _Obj) -> str:
    version = obj.get("httpVersion")
    if not isinstance(version, str) or version not in ("HTTP/1.0", "HTTP/1.1"):
        _fail("VERSION", "Only HTTP/1.0 and HTTP/1.1 messages are supported.")
    return version


def _size(obj: _Obj, key: str) -> int:
    size = obj.get(key, -1)
    if type(size) is not int or size < -1:
        _fail("SIZE", "Body size is not a valid HAR byte count.")
    return size


def _check_size(actual: int, *counts: int) -> None:
    if any(n != -1 and n != actual for n in counts):
        _fail("BODY_SIZE", "Declared body size disagrees with captured bytes.")


def _hostname(host: str) -> str:
    try:
        if host.startswith("["):
            return str(ipaddress.IPv6Address(host[1:-1]))
        name = host.lower().removesuffix(".")
        if len(name) <= 253 and all(_LABEL.fullmatch(label) for label in name.split(".")):
            # Do not let a client reinterpret alternate IPv4 spellings as a different host.
            if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", name.rsplit(".", 1)[-1]):
                return str(ipaddress.IPv4Address(name))
            return name
    except ValueError:
        pass
    _fail("URL", "URL authority contains an invalid host.")


def _authority(value: str, secure: bool) -> tuple[str, int]:
    match = _AUTH.fullmatch(value)
    if not match:
        _fail("URL", "URL authority is malformed or unsupported.")
    port = int(match[2]) if match[2] is not None else (443 if secure else 80)
    if not 1 <= port <= 65535:
        _fail("URL", "URL authority contains an invalid port.")
    return _hostname(match[1]), port


def _target(req: _Obj, pairs: _Pairs) -> tuple[str, bool]:
    url = req.get("url")
    if not isinstance(url, str) or len(url) > _FIELD_LIMIT or not (match := _URL.fullmatch(url)):
        _fail("URL", "Expected a safe absolute HTTP or HTTPS URL.")
    if _BAD_ESCAPE.search(url):
        _fail("URL", "URL contains an incomplete percent escape.")
    secure, authority = match[1].lower() == "https", match[2]
    target = _authority(authority, secure)
    host = _single(pairs, "host")
    if host is None:
        pairs.append(("Host", authority))
    elif _authority(host, secure) != target:
        _fail("HOST", "Host header disagrees with URL authority.")
    return url, secure


def _cookie_pair(name: JSONValue, value: JSONValue) -> tuple[str, str]:
    return (
        _matches(name, _TOKEN, "COOKIE_HEADER", "Cookie name cannot be verified."),
        _matches(value, _COOKIE_VALUE, "COOKIE_HEADER", "Cookie value cannot be verified."),
    )


def _wire_cookies(pairs: _Pairs, field: str) -> Counter[tuple[str, str]]:
    found: Counter[tuple[str, str]] = Counter()
    remaining = _ROW_LIMIT
    for key, raw in pairs:
        if key.lower() != field:
            continue
        count = raw.count(";") + 1 if field == "cookie" else 1
        remaining -= count
        if remaining < 0:
            _fail("COOKIE_HEADER", "Cookie pair count exceeds the verification limit.")
        segments = raw.split(";") if field == "cookie" else [raw.partition(";")[0]]
        for segment in segments:
            name, sep, value = segment.strip(" \t").partition("=")
            if not sep:
                if field != "set-cookie":
                    _fail("COOKIE_HEADER", "Raw cookie pair cannot be verified.")
                # Fiddler mirrors a bare first Set-Cookie token in both HAR
                # fields. Match its projection for coverage only; send the
                # original header to the viewer, never synthesize name=name.
                value = name
            found[_cookie_pair(name, value)] += 1
    return found


def _review_cookie_bounds(cookies: list[JSONValue], pairs: _Pairs, field: str) -> None:
    # A failed comparison may be reported, but row/field budgets are never optional.
    count = sum(v.count(";") + 1 if field == "cookie" else 1
                for n, v in pairs if n.lower() == field)
    if count > _ROW_LIMIT:
        _fail("COOKIE_HEADER", "Cookie pair count exceeds the verification limit.")
    for row in cookies:
        if not isinstance(row, dict):
            _fail("COOKIE_HEADER", "Cookie metadata row cannot be verified.")
        for key in ("name", "value"):
            _matches(row.get(key), _VALUE, "COOKIE_HEADER", "Invalid cookie metadata string.")


def _check_cookie_header(obj: _Obj, pairs: _Pairs, field: str, issues: _Issues) -> None:
    """Prove pair coverage only: cookie attributes are not evidence of wire pairs."""
    cookies = obj.get("cookies", [])
    if not isinstance(cookies, list) or len(cookies) > _ROW_LIMIT:
        _fail("COOKIE_HEADER", "Invalid or oversized cookie metadata list.")
    if not cookies:
        return
    if issues is not None:
        _review_cookie_bounds(cookies, pairs, field)
    try:
        _cover_cookies(cookies, pairs, field)
    except _Block:
        if issues is None:
            raise
        issues.append("request_cookie_mismatch" if field == "cookie"
                      else "response_cookie_mismatch")


def _cover_cookies(cookies: list[JSONValue], pairs: _Pairs, field: str) -> None:
    found = _wire_cookies(pairs, field)
    for row in cookies:
        if not isinstance(row, dict):
            _fail("COOKIE_HEADER", "Cookie metadata row cannot be verified.")
        pair = _cookie_pair(row.get("name"), row.get("value"))
        if found[pair] <= 0:
            _fail("COOKIE_HEADER", "Cookie metadata lacks a matching raw header occurrence.")
        found[pair] -= 1


def _headers(obj: _Obj, cookie_field: str, issues: _Issues) -> _Pairs:
    rows = obj.get("headers")
    if not isinstance(rows, list) or len(rows) > _ROW_LIMIT:
        _fail("HEADER", "Header list is missing, invalid or too large.")
    pairs: _Pairs = []
    size = 0
    for row in rows:
        field = _object(row)
        name = _matches(field.get("name"), _TOKEN, "HEADER", "Invalid HTTP field name.")
        value = _matches(field.get("value"), _VALUE, "HEADER", "Invalid HTTP field value.")
        if name.lower() in {_MARKER.lower(), "trailer"}:
            _fail("HEADER", "Reserved view marker or unsupported trailer declaration.")
        size += len(name) + len(value) + 4
        if size > _HEAD_LIMIT:
            _fail("HEADER", "HTTP fields exceed the aggregate size limit.")
        pairs.append((name, value))
    _check_cookie_header(obj, pairs, cookie_field, issues)
    return pairs


def _single(pairs: _Pairs, name: str) -> str | None:
    values = [v.strip(" \t") for n, v in pairs if n.lower() == name]
    if len(values) > 1:
        _fail("HEADER_DUPLICATE", "Repeated singleton HTTP field is ambiguous.")
    return values[0] if values else None


@dataclass(frozen=True)
class _Frame:
    length: int
    chunked: bool
    coding: str
    mime: str | None


def _frame(pairs: _Pairs, version: str) -> _Frame:
    length = _single(pairs, "content-length")
    transfer = _single(pairs, "transfer-encoding")
    coding = _single(pairs, "content-encoding")
    if length is not None and not re.fullmatch(r"[0-9]{1,19}", length):
        _fail("FRAMING", "Content-Length is not a bounded decimal byte count.")
    if transfer is not None and (
        transfer.lower() != "chunked" or length is not None or version != "HTTP/1.1"
    ):
        _fail("FRAMING", "Unsupported or conflicting HTTP transfer framing.")
    return _Frame(
        int(length) if length is not None else -1, transfer is not None,
        coding.lower() if coding is not None else "identity", _single(pairs, "content-type"),
    )


def _mime_parts(raw: JSONValue) -> tuple[str, dict[str, str]]:
    value = _matches(raw, _VALUE, "TEXT_ENCODING", "Unsafe MIME declaration.")
    if not (spec := mime_signature(value)) or not _MEDIA.fullmatch(spec[0]):
        _fail("TEXT_ENCODING", "Malformed MIME declaration.")
    params = dict(spec[1])
    if (charset := params.get("charset")) is not None:
        params["charset"] = {"us-ascii": "ascii", "utf8": "utf-8"}.get(charset, charset)
    return spec[0], params


def _mime(obj: _Obj, header: str | None) -> tuple[str, str | None]:
    media, parameters = _mime_parts(obj["mimeType"]) if "mimeType" in obj else ("", {})
    if header is not None:
        actual, params = _mime_parts(header)
        if (media and media != actual) or not parameters.items() <= params.items():
            _fail("TEXT_ENCODING", "Content-Type omits or conflicts with HAR MIME metadata.")
        media, parameters = actual, params
    if media.startswith("multipart/") and not _BOUNDARY.fullmatch(parameters.get("boundary", "")):
        _fail("TEXT_ENCODING", "Missing or invalid multipart boundary.")
    return media, parameters.get("charset")


def _text_bytes(text: str, media: str, charset: str | None, limit: int) -> bytes:
    if len(text) > limit:
        _fail("BODY_LIMIT", "Embedded body exceeds the byte limit.")
    textual = media.startswith("text/") or media.endswith(("+json", "+xml")) or media in _TEXT_TYPES
    if (text and charset is None and not textual) or charset not in (None, "ascii", "utf-8"):
        _fail("TEXT_ENCODING", "Cannot establish supported text encoding.")
    try:
        body = text.encode(charset or "utf-8")
    except UnicodeEncodeError:
        _fail("TEXT_ENCODING", "Body text cannot be encoded with the indicated charset.")
    if len(body) > limit:
        _fail("BODY_LIMIT", "Embedded body exceeds the byte limit.")
    return body


def _base64(text: str, limit: int) -> bytes:
    if len(text) > 4 * ((limit + 2) // 3):
        _fail("BODY_LIMIT", "Embedded body exceeds the byte limit.")
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error):
        _fail("BASE64", "Invalid embedded base64 body.")
    if len(data) > limit:
        _fail("BODY_LIMIT", "Embedded body exceeds the byte limit.")
    if base64.b64encode(data).decode("ascii") != text:
        _fail("BASE64", "Noncanonical embedded base64 body.")
    return data


def _form_row(row: JSONValue) -> tuple[str, str]:
    if not isinstance(row, dict) or len(row) > 3 or set(row) - {"name", "value", "comment"}:
        _fail("REQUEST_BODY", "Unsupported request form parameter.")
    name, value = row.get("name"), row.get("value")
    if not isinstance(name, str) or not isinstance(value, str):
        _fail("REQUEST_BODY", "Invalid request form parameter.")
    return name, value


def _check_params(rows: JSONValue, text: str, media: str, charset: str | None) -> None:
    if not isinstance(rows, list) or len(rows) > _ROW_LIMIT:
        _fail("REQUEST_BODY", "Invalid request form parameter list.")
    if not rows:
        return
    if (media != "application/x-www-form-urlencoded" or charset not in (None, "ascii", "utf-8")
            or len(text) > _FIELD_LIMIT or not text.isascii() or _BAD_ESCAPE.search(text)):
        _fail("REQUEST_BODY", "Cannot verify form parameters against embedded text.")
    try:
        actual = parse_qsl(text, keep_blank_values=True, strict_parsing=True, errors="strict",
                           encoding=charset or "utf-8", max_num_fields=_ROW_LIMIT)
    except ValueError:
        _fail("REQUEST_BODY", "Invalid embedded form text.")
    if actual != [_form_row(row) for row in rows]:
        _fail("REQUEST_BODY", "Form parameters disagree with embedded request text.")


def reconstruct_form(entry: _Obj, index: int) -> _Obj:
    """Return original row unless a params-only form was privately materialized."""
    req = entry.get("request")
    post = req.get("postData") if isinstance(req, dict) else None
    if not isinstance(req, dict) or not isinstance(post, dict) or "text" in post:
        return entry
    try:
        rows = post.get("params")
        if (req.get("method") != "POST" or not isinstance(rows, list)
                or not 1 <= len(rows) <= _ROW_LIMIT
                or set(post) - {"mimeType", "params", "comment"}):
            _fail("REQUEST_BODY", "Cannot reconstruct this request body from form fields.")
        media, params = _mime_parts(post.get("mimeType"))
        charset = params.get("charset", "utf-8")
        if media != "application/x-www-form-urlencoded" or charset not in ("ascii", "utf-8"):
            _fail("REQUEST_BODY", "Expected an ASCII/UTF-8 URL-encoded form.")
        pairs = [_form_row(row) for row in rows]
        if sum(len(n)+len(v) for n,v in pairs) > _FIELD_LIMIT:
            _fail("BODY_LIMIT", "Form exceeds the reconstruction limit.")
        text = urlencode(pairs, encoding=charset)
        # Standard request validation independently checks MIME, round-trip pairs,
        # raw header consistency, both declared sizes and framing before publication.
        return {**entry, "request": {**req, "postData": {**post, "text": text}}}
    except UnicodeError:
        raise Har2LoadError("SAZ_TEXT_ENCODING", f"Entry #{index}: unencodable form field.", 3
                            ) from None
    except _Block as exc:
        raise Har2LoadError(f"SAZ_{exc.code}", f"Entry #{index}: {exc.reason}", 3) from None


def _payload(
    text: str, obj: _Obj, frame: _Frame, pairs: _Pairs, *, request: bool = False,
    armored: bool = False, review: bool = False,
) -> bytes:
    if (not request and frame.mime and obj.get("mimeType") == frame.mime
            and frame.mime.count(",") == 1 and ";" not in frame.mime):
        # Some Classic exports mirror "type/subtype, type/subtype" in both
        # places. Interpret only identical bare types; keep the wire field.
        left, right = (part.strip(" \t").lower() for part in frame.mime.split(","))
        if left != right or not _MEDIA.fullmatch(left) or left.startswith("multipart/"):
            _fail("TEXT_ENCODING", "Ambiguous repeated response media type.")
        media, charset = left, None
    else:
        media, charset = _mime(obj, frame.mime)
    if request and "params" in obj:
        _check_params(obj["params"], text, media, charset)
    limit = _REVIEW_BODY_LIMIT if review else _BODY_LIMIT
    body = _base64(text, limit) if armored else _text_bytes(text, media, charset, limit)
    captured_mime = obj.get("mimeType")
    if body and frame.mime is None and isinstance(captured_mime, str):
        pairs.append(("Content-Type", captured_mime))
    return body


def _normalized(pairs: _Pairs, length: int) -> _Pairs:
    kept = [(n, v) for n, v in pairs if n.lower() not in _FRAMING]
    if length >= 0:
        kept.append(("Content-Length", str(length)))
    return kept


def _wire(line: str, pairs: _Pairs, body: bytes) -> bytes:
    lines = [line, *(f"{n}: {v}" for n, v in pairs), "", ""]
    return "\r\n".join(lines).encode("ascii") + body


def _request_body(req: _Obj, method: str, frame: _Frame, pairs: _Pairs) -> bytes:
    size = _size(req, "bodySize")
    if frame.coding != "identity":
        _fail("REQUEST_CODING", "Encoded request bodies are unsupported.")
    if "postData" not in req:
        may_omit = method in ("GET", "HEAD") and frame.mime is None
        unknown = size == -1 and frame.length == -1 and not may_omit
        if size > 0 or frame.length > 0 or frame.chunked or unknown:
            _fail("REQUEST_BODY", "Request payload is unavailable.")
        return b""
    post = _object(req["postData"])
    if "encoding" in post or "_encoding" in post:
        _fail("REQUEST_CODING", "Unsupported request payload encoding.")
    text = post.get("text")
    if not isinstance(text, str):
        _fail("REQUEST_BODY", "Request payload is not embedded text.")
    body = _payload(text, post, frame, pairs, request=True)
    if frame.chunked and size == 0 and body:
        _fail("BODY_SIZE", "Declared empty transfer cannot contain the request payload.")
    _check_size(len(body), frame.length, -1 if frame.chunked else size)
    return body


def _request(req: _Obj, issues: _Issues = None) -> tuple[bytes, str, bool]:
    version = _version(req)
    method = _matches(req.get("method"), _TOKEN, "METHOD", "Invalid HTTP method token.")
    if method == "CONNECT":
        _fail("METHOD", "Tunnel requests do not support an absolute HTTP target.")
    pairs = _headers(req, "cookie", issues)
    url, secure = _target(req, pairs)
    frame = _frame(pairs, version)
    # Fiddler exports this exact placeholder even on unframed, bodyless GETs.
    placeholder = (method == "GET" and _size(req, "bodySize") == 0
                   and req.get("postData") == {"mimeType": "", "text": ""}
                   and frame.mime is None and not frame.chunked and frame.length in (-1, 0)
                   and _single(pairs, "content-encoding") is None)
    body = b"" if placeholder else _request_body(req, method, frame, pairs)
    if frame.chunked:
        pairs = _normalized(pairs, len(body))
    elif not placeholder and frame.length < 0 and "postData" in req:
        pairs.append(("Content-Length", str(len(body))))
    return _wire(f"{method} {url} {version}", pairs, body), method, secure


def _encoding(content: _Obj) -> bool:
    if "encoding" not in content:
        return False
    if content["encoding"] != "base64":
        _fail("CONTENT_ENCODING", "Unsupported HAR content representation.")
    return True


def _looks_coded(body: bytes, coding: str) -> bool:
    if coding == "gzip":
        return body.startswith(b"\x1f\x8b\x08")
    if coding == "deflate" and len(body) >= 2:
        # RFC 1950 CMF/FLG header. A matching prefix is ambiguous, not proof.
        return body[0] & 15 == 8 and body[0] <= 0x78 and int.from_bytes(body[:2]) % 31 == 0
    return False


def _verify_representation(
    body: bytes, frame: _Frame, size: int, wire_size: int, armored: bool,
) -> None:
    _check_size(len(body), size)
    if frame.coding == "identity":
        _check_size(len(body), frame.length, wire_size)
        return
    encoded = frame.length if frame.length >= 0 else wire_size
    if encoded == 0 and body:
        _fail("BODY_SIZE", "Declared empty transfer cannot contain the captured payload.")
    # A binary blob could itself be coded transport data. Require independent
    # decoded and distinct encoded sizes; never try a speculative decompressor.
    if armored and (min(size, encoded) < 0 or encoded == size or _looks_coded(body, frame.coding)):
        _fail("AMBIGUOUS_CODING", "Cannot establish decoded binary representation.")


def _embedded(
    content: _Obj, frame: _Frame, pairs: _Pairs, size: int, wire_size: int, armored: bool,
    *, review: bool = False,
) -> bytes:
    text = content.get("text")
    if not isinstance(text, str):
        _fail("RESPONSE_BODY", "Response content text is invalid.")
    body = _payload(text, content, frame, pairs, armored=armored, review=review)
    _verify_representation(body, frame, size, wire_size, armored)
    return body


def _no_payload(content: _Obj, size: int, transferred: int) -> tuple[bytes, bool]:
    _check_size(0, size, transferred)
    if "text" in content and content["text"] != "":
        _fail("RESPONSE_BODY", "HTTP semantics forbid the captured response payload.")
    return b"", False


def _review_transfer(res: _Obj, issues: list[str]) -> int:
    count = res.get("bodySize", -1)
    if type(count) is not int:
        _fail("SIZE", "Response bodySize is not an integer.")
    if count < -1:
        issues.append("response_body_size_ignored")
    return max(count, -1)


def _review_content(content: _Obj, frame: _Frame, empty: bool, issues: list[str]) -> _Obj:
    if content.get("mimeType") != "x-unknown":
        return content
    if not empty or frame.mime is not None:
        _fail("TEXT_ENCODING", "Unknown MIME placeholder is not an empty, untyped payload.")
    issues.append("empty_unknown_mime")
    return {k: v for k, v in content.items() if k != "mimeType"}


def _review_missing(size: int, frame: _Frame, transferred: int) -> bool:
    # A chunked transfer count can include framing for a genuinely empty body.
    hint = -1 if frame.chunked else transferred
    return max(size, frame.length, hint) > 0 or (size < 0 and frame.length != 0)


def _review_body(content: _Obj, frame: _Frame, pairs: _Pairs, size: int, transferred: int,
                 bodyless: bool, armored: bool, issues: list[str]) -> tuple[bytes, bool]:
    absent = "text" not in content
    missing = not bodyless and absent and _review_missing(size, frame, transferred)
    empty = content.get("text") == "" or (absent and not missing)
    if not missing:
        content = _review_content(content, frame, empty, issues)
    if bodyless:
        if transferred > 0:
            issues.append("response_body_size_ignored")
        return _no_payload(content, size, -1)
    if frame.length >= 0 and transferred >= 0 and frame.length != transferred:
        issues.append("response_body_size_ignored")
    if absent:
        if missing:
            # Nothing to decode or type. Preserve the actual HTTP fields;
            # HAR MIME hints need not be interpreted on a marked body gap.
            issues.append("response_body_unavailable")
        elif armored:
            issues.append("empty_encoded_body_without_text")
        return b"", missing
    return _review_embedded(content, frame, pairs, size, transferred, armored, issues), False


def _review_embedded(content: _Obj, frame: _Frame, pairs: _Pairs, size: int, transferred: int,
                     armored: bool, issues: list[str]) -> bytes:
    if _strict_empty(content, frame, size, 0):
        body = b""
        if transferred != 0:
            issues.append("response_body_size_ignored")
    else:
        # This profile treats bodySize as advisory: it cannot also use it to
        # prove that a base64 blob under Content-Encoding was decoded.
        body = _embedded(content, frame, pairs, size, -1, armored, review=True)
    if (not frame.chunked and frame.coding == "identity" and transferred >= 0
            and len(body) != transferred) or (transferred == 0 and body):
        issues.append("response_body_size_ignored")
    if len(body) > _BODY_LIMIT:
        issues.append("extended_response_body_limit")
    return body


def _strict_empty(content: _Obj, frame: _Frame, size: int, transferred: int) -> bool:
    return (content.get("mimeType") == "" and content.get("text") == ""
            and size == transferred == 0 and frame.mime is None
            and not frame.chunked and frame.length in (-1, 0) and frame.coding == "identity")


def _response_body(res: _Obj, frame: _Frame, pairs: _Pairs, bodyless: bool,
                   issues: _Issues) -> tuple[bytes, bool]:
    raw = res.get("content")
    content = {} if raw is None else _object(raw)
    size = _size(content, "size")
    transferred = _size(res, "bodySize") if issues is None else _review_transfer(res, issues)
    armored = _encoding(content)
    if frame.coding not in ("identity", "gzip", "deflate", "br"):
        _fail("RESPONSE_CODING", "Unsupported response content coding.")
    if issues is not None:
        return _review_body(content, frame, pairs, size, transferred, bodyless, armored, issues)
    if bodyless:
        return _no_payload(content, size, transferred)
    wire_size = -1 if frame.chunked else transferred
    if frame.length >= 0:
        _check_size(frame.length, wire_size)
    if _strict_empty(content, frame, size, transferred):
        # _encoding already validated plain/base64; both decode "" to zero bytes.
        return b"", False
    if "text" in content:
        return _embedded(content, frame, pairs, size, wire_size, armored), False
    if max(size, wire_size, frame.length) > 0 or armored:
        _fail("RESPONSE_BODY", "Indicated response payload is unavailable.")
    return b"", size < 0 and frame.length != 0


def _response_fields(pairs: _Pairs, no_length: bool, metadata_only: bool, length: int) -> _Pairs:
    if metadata_only:
        # Representation metadata, not framing for the absent body.
        return [(n, v) for n, v in pairs if n.lower() != "transfer-encoding"]
    return _normalized(pairs, -1 if no_length else length)


def _response(res: _Obj, method: str, issues: _Issues = None) -> tuple[bytes, bool]:
    version, status = _version(res), res.get("status")
    if type(status) is not int or not 100 <= status <= 599:
        _fail("STATUS", "Invalid HTTP response status code.")
    reason = _matches(res.get("statusText"), _VALUE, "STATUS", "Invalid HTTP reason phrase.")
    pairs = _headers(res, "set-cookie", issues)
    frame = _frame(pairs, version)
    no_length = status < 200 or status == 204
    forbidden = no_length or status == 205
    metadata_only = not forbidden and (method == "HEAD" or status == 304)
    body, missing = _response_body(res, frame, pairs, forbidden or metadata_only, issues)
    if forbidden and frame.length > 0:
        _fail("FRAMING", "Status forbids the indicated response length.")
    if missing:
        pairs.append((_MARKER, "unavailable"))
    pairs = _response_fields(pairs, no_length, metadata_only, len(body))
    return _wire(f"{version} {status} {reason}", pairs, body), missing


def encode_session(entry: dict[str, JSONValue], index: int) -> tuple[bytes, bytes, bool, bool]:
    """Return client/server bytes, HTTPS flag and explicit unavailable-response flag."""
    try:
        client, method, secure = _request(_object(entry.get("request")))
        server, missing = _response(_object(entry.get("response")), method)
    except _Block as exc:
        raise Har2LoadError(f"SAZ_{exc.code}", f"Entry #{index}: {exc.reason}", 3) from None
    return client, server, secure, missing


def _no_response(res: _Obj, issues: list[str]) -> bool:
    if type(res.get("status")) is not int or res["status"] != -1:
        return False
    _version(res)
    reason = res.get("_failureText")
    content = _object(res.get("content", {}))
    if (not isinstance(reason, str) or len(reason) > _FIELD_LIMIT or not reason.strip()
            or res.keys() - _FAILURE_FIELDS or res.get("headers") != [] or res.get("cookies") != []
            or res.get("statusText") != "" or res.get("redirectURL", "") != ""
            or _review_transfer(res, issues) > 0 or _size(res, "headersSize") > 0
            or _size(res, "_transferSize") > 0 or _size(content, "size") > 0
            or set(content) - {"size", "mimeType"} or content.get("mimeType", "") not in
            ("", "x-unknown")):
        _fail("STATUS", "Uncorroborated failure sentinel or conflicting response evidence.")
    issues.append("response_unavailable")
    return True


def encode_review_session(
    entry: _Obj, index: int,
) -> tuple[bytes, bytes, bool, bool, tuple[str, ...]]:
    """Encode an offline review row; an absent response is distinct from a missing body."""
    issues: list[str] = []
    try:
        client, method, secure = _request(_object(entry.get("request")), issues)
        res = _object(entry.get("response"))
        server, missing = (b"", False) if _no_response(res, issues) else _response(
            res, method, issues)
    except _Block as exc:
        raise Har2LoadError(f"SAZ_{exc.code}", f"Entry #{index}: {exc.reason}", 3) from None
    return client, server, secure, missing, tuple(dict.fromkeys(issues))
