"""Synthetic, offline checks for the decoded HTTP/1.x archive view."""

import base64
from copy import deepcopy

import pytest

from har2load.domain import Har2LoadError, JSONValue
from har2load.saz_http import encode_session

type Obj = dict[str, JSONValue]


def _entry() -> tuple[Obj, Obj, Obj]:
    request: Obj = {
        "httpVersion": "HTTP/1.1", "method": "GET", "url": "https://[::1]:8443/a?b=%20",
        "headers": [], "bodySize": -1,
    }
    response: Obj = {
        "httpVersion": "HTTP/1.0", "status": 200, "statusText": "OK", "headers": [],
        "content": {"mimeType": "text/plain", "size": 2, "text": "é"},
    }
    return {"request": request, "response": response}, request, response


def _headers(*pairs: tuple[str, str]) -> list[JSONValue]:
    return [{"name": n, "value": v} for n, v in pairs]


def _blocked(entry: Obj, code: str) -> None:
    with pytest.raises(Har2LoadError) as exc:
        encode_session(entry, 97)
    assert exc.value.code == "SAZ_" + code
    assert exc.value.exit_code == 3 and str(exc.value).startswith("Entry #97: ")
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("coding", ["gzip", "br", "deflate"])
def test_decoded_view_preserves_credentials_and_independent_header_rows(coding: str) -> None:
    entry, req, res = _entry()
    req.update(method="POST", postData={"mimeType": "application/json", "text": "{}"},
               headers=_headers(("Cookie", "k=v"), ("Content-Length", "2")))
    res["headers"] = _headers(("Content-Encoding", coding), ("Transfer-Encoding", "chunked"),
                              ("Set-Cookie", "a=1"), ("Set-Cookie", "b=2"))
    res["httpVersion"] = "HTTP/1.1"
    original = deepcopy(entry)
    client, server, secure, missing = encode_session(entry, 12)
    assert secure and not missing and entry == original
    assert client.startswith(b"POST https://[::1]:8443/a?b=%20 HTTP/1.1\r\n")
    assert b"Host: [::1]:8443\r\n" in client and b"Cookie: k=v\r\n" in client
    assert client.endswith(b"\r\n\r\n{}") and client.count(b"Content-Length: 2\r\n") == 1
    assert server == (b"HTTP/1.1 200 OK\r\nSet-Cookie: a=1\r\nSet-Cookie: b=2\r\n"
                      b"Content-Type: text/plain\r\nContent-Length: 2\r\n\r\n\xc3\xa9")


def test_base64_unarmored_without_transport_guessing() -> None:
    entry, _, res = _entry()
    res["content"] = {"encoding": "base64", "size": 2, "mimeType": "image/png", "text": "AP8="}
    server = encode_session(entry, 0)[1]
    assert b"Content-Type: image/png\r\n" in server and server.endswith(b"\r\n\r\n\x00\xff")


def test_absent_response_data_never_disguised_as_captured_empty_text() -> None:
    entry, _, res = _entry()
    res["content"] = {"size": -1}
    _, server, _, missing = encode_session(entry, 0)
    assert missing and b"X-Har2Load-Body-Status: unavailable\r\n" in server
    res["content"] = {"size": 0}
    assert not encode_session(entry, 0)[3]


@pytest.mark.parametrize(("method", "status", "length"), [
    ("HEAD", 200, "987"), ("GET", 304, "987"), ("GET", 204, None), ("GET", 103, None),
])
def test_bodyless_response_semantics(method: str, status: int, length: str | None) -> None:
    entry, req, res = _entry()
    req["method"] = method
    res.update(status=status, headers=_headers(("Content-Length", length)) if length else [],
               content={"size": -1})
    _, server, _, missing = encode_session(entry, 0)
    assert not missing and server.endswith(b"\r\n\r\n")
    assert (b"Content-Length:" in server) is (length is not None)
    if length:
        assert b"Content-Length: 987\r\n" in server


@pytest.mark.parametrize("url", [
    "https://secret@a/b", "http://secret:abc/", "http://secret:65536/", "http://secret:/",
    "http://secret/\r\nx", "http://secret/ foo", "http://secret/#x", "http://secret/a%0",
    "file://secret/x", "http://[::1]secret", "http://secret\\@a/", "http://a..secret/",
])
def test_invalid_absolute_targets(url: str) -> None:
    entry, req, _ = _entry()
    req["url"] = url
    _blocked(entry, "URL")


@pytest.mark.parametrize(("key", "value", "code"), [
    ("method", "GET\r\nsecret", "METHOD"), ("method", "CONNECT", "METHOD"),
    ("httpVersion", "h2", "VERSION"), ("headers", _headers(("secret ", "x")), "HEADER"),
    ("headers", _headers(("secret", "\x7f")), "HEADER"),
    ("headers", _headers(("Host", "other.test")), "HOST"),
    ("headers", _headers(("Host", "[::1]:8443"), ("Host", "[::1]:8443")), "HEADER_DUPLICATE"),
    ("headers", _headers(("Content-Length", "0"), ("content-length", "0")), "HEADER_DUPLICATE"),
    ("headers", _headers(("Content-Length", "+0")), "FRAMING"),
    ("headers", _headers(("Content-Length", "0"), ("Transfer-Encoding", "chunked")), "FRAMING"),
    ("headers", _headers(("Content-Encoding", "br")), "REQUEST_CODING"),
    ("postData", {"params": [{"name": "secret", "value": "a"}]}, "REQUEST_BODY"),
    ("bodySize", 2, "REQUEST_BODY"), ("method", "POST", "REQUEST_BODY"),
    ("postData", {"encoding": "base64", "text": ""}, "REQUEST_CODING"),
])
def test_request_blockers(key: str, value: JSONValue, code: str) -> None:
    entry, req, _ = _entry()
    req[key] = value
    _blocked(entry, code)


@pytest.mark.parametrize(("content", "code"), [
    ({"size": 9}, "RESPONSE_BODY"), ({"size": True}, "SIZE"), ({"size": -2}, "SIZE"),
    ({"text": "", "size": 7}, "BODY_SIZE"), ({"text": "é", "mimeType": "text/plain",
                                               "size": 1}, "BODY_SIZE"),
    ({"text": "secret", "encoding": "base64"}, "BASE64"),
    ({"text": "secret", "encoding": "gzip"}, "CONTENT_ENCODING"),
    ({"text": "secret", "mimeType": "image/png"}, "TEXT_ENCODING"),
    ({"text": "é", "mimeType": "text/plain;charset=us-ascii"}, "TEXT_ENCODING"),
    ({"text": "secret", "mimeType": "text/plain;charset=latin1"}, "TEXT_ENCODING"),
])
def test_response_body_blockers(content: Obj, code: str) -> None:
    entry, _, res = _entry()
    res["content"] = content
    _blocked(entry, code)


@pytest.mark.parametrize(("headers", "code"), [
    (_headers(("Content-Encoding", "zstd")), "RESPONSE_CODING"),
    (_headers(("Transfer-Encoding", "gzip, chunked")), "FRAMING"),
    (_headers(("Content-Length", "3")), "BODY_SIZE"),
    (_headers(("X-Har2Load-Body-Status", "secret")), "HEADER"),
])
def test_response_header_blockers(headers: list[JSONValue], code: str) -> None:
    entry, _, res = _entry()
    res["headers"] = headers
    _blocked(entry, code)


def test_compressed_base64_cannot_be_assumed_decoded_when_lengths_are_ambiguous() -> None:
    entry, _, res = _entry()
    data = b"\x1f\x8bopaque"
    res.update(content={"size": len(data), "encoding": "base64",
                        "text": base64.b64encode(data).decode("ascii")},
               headers=_headers(("Content-Encoding", "gzip"), ("Content-Length", str(len(data)))))
    _blocked(entry, "AMBIGUOUS_CODING")


def test_framed_identity_request_preserves_original_header_order_and_spelling() -> None:
    entry, req, _ = _entry()
    req.update(url="http://example.test", method="POST",
               headers=_headers(("X-Before", "a"), ("content-Length", "02"), ("X-After", "b"),
                                ("Host", "EXAMPLE.test:80")),
               postData={"text": "é", "mimeType": "text/plain; charset=UTF-8"})
    client, _, https, _ = encode_session(entry, 0)
    assert not https
    assert client == (b"POST http://example.test HTTP/1.1\r\nX-Before: a\r\n"
                      b"content-Length: 02\r\nX-After: b\r\nHost: EXAMPLE.test:80\r\n"
                      b"Content-Type: text/plain; charset=UTF-8\r\n\r\n\xc3\xa9")


@pytest.mark.parametrize("side", ["request", "response"])
def test_never_synthesize_or_silently_drop_cookie_metadata(side: str) -> None:
    entry, req, res = _entry()
    message = req if side == "request" else res
    message["cookies"] = [{"name": "secret", "value": "a"}]
    _blocked(entry, "COOKIE_HEADER")
    message["headers"] = _headers(("Cookie" if side == "request" else "Set-Cookie", "secret=a"))
    client, server, _, _ = encode_session(entry, 0)
    assert b"secret=a\r\n" in (client if side == "request" else server)


@pytest.mark.parametrize("content", [{}, None])
def test_unknown_content_labeled_unavailable_unless_framed_empty(content: Obj | None) -> None:
    entry, _, res = _entry()
    if content is None:
        del res["content"]
    else:
        res["content"] = content
    assert encode_session(entry, 0)[3]
    res["headers"] = _headers(("Content-Length", "0"))
    assert not encode_session(entry, 0)[3]


@pytest.mark.parametrize("side", ["request", "response"])
@pytest.mark.parametrize(("extra", "raw"), [
    ({"name": "sid", "value": "secret"}, "theme=dark"),
    ({"name": "sid", "value": "secret"}, "sid=wrong"),
    ({"name": "theme", "value": "dark"}, "theme=dark"),
    ({"name": "sid", "value": "secret"}, 'sid="secret"'),
])
def test_cookie_metadata_needs_distinct_raw_occurrences(side: str, extra: Obj, raw: str) -> None:
    entry, req, res = _entry()
    message = req if side == "request" else res
    field = "Cookie" if side == "request" else "Set-Cookie"
    message["cookies"] = [{"name": "theme", "value": "dark"}, extra]
    fields = _headers((field, "theme=dark"))
    if raw != "theme=dark":
        fields.extend(_headers((field, raw)))
    message["headers"] = fields
    _blocked(entry, "COOKIE_HEADER")


@pytest.mark.parametrize("line", ["theme=dark; sid=secret", "theme=dark, sid=secret"])
def test_set_cookie_attributes_or_combined_rows_do_not_count_as_cookies(line: str) -> None:
    entry, _, res = _entry()
    res.update(cookies=[{"name": "sid", "value": "secret"}], headers=_headers(("Set-Cookie", line)))
    _blocked(entry, "COOKIE_HEADER")


def test_cookie_pair_coverage_preserves_unmodified_fields_and_ignores_attribute_metadata() -> None:
    entry, req, res = _entry()
    cookies: list[JSONValue] = [{"name": "a", "value": "x==", "path": "/other"}] * 2
    req.update(cookies=cookies, headers=_headers(("Cookie", "a=x==;\ta=x==")))
    fields = _headers(("set-cookie", "a=x==; Path=/a"), ("Set-Cookie", "a=x==; Path=/b"))
    res.update(cookies=cookies, headers=fields)
    client, server, _, _ = encode_session(entry, 0)
    assert b"Cookie: a=x==;\ta=x==\r\n" in client
    assert b"set-cookie: a=x==; Path=/a\r\nSet-Cookie: a=x==; Path=/b\r\n" in server


@pytest.mark.parametrize("side", ["request", "response"])
def test_fiddler_quoted_pair_matches_only_identical_quotes(side: str) -> None:
    entry, req, res = _entry()
    obj = req if side == "request" else res
    header = "Cookie" if side == "request" else "Set-Cookie"
    obj.update(cookies=[{"name": "demo", "value": '"v=="'}],
               headers=_headers((header, 'demo="v=="')))
    client, server, _, _ = encode_session(entry, 0)
    assert f'{header}: demo="v=="\r\n'.encode() in (client if side == "request" else server)
    for bad in ['"v', 'v"', '"v,foo"', '"v\\"a"', 'v==']:
        obj["cookies"] = [{"name": "demo", "value": bad}]
        _blocked(entry, "COOKIE_HEADER")


def test_fiddler_repeated_response_media_type_is_preserved_in_view() -> None:
    entry, _, res = _entry()
    mime = "application/json, application/json"
    res.update(headers=_headers(("Content-Type", mime)),
               content={"mimeType": mime, "size": 2, "text": "{}"})
    assert b"Content-Type: application/json, application/json\r\n" in encode_session(entry, 0)[1]
    for bad in ["application/json, text/plain", "application/json,", "text/plain"]:
        res["headers"] = _headers(("Content-Type", bad))
        _blocked(entry, "TEXT_ENCODING")
    conflict = "application/json, text/plain"
    res.update(headers=_headers(("Content-Type", conflict)),
               content={"mimeType": conflict, "size": 2, "text": "{}"})
    _blocked(entry, "TEXT_ENCODING")


def test_fiddler_bare_set_cookie_retained_not_rewritten_as_a_wire_pair() -> None:
    entry, req, res = _entry()
    res.update(cookies=[{"name": "demo", "value": "demo"}],
               headers=_headers(("Set-Cookie", "demo; Path=/; Secure")))
    assert b"Set-Cookie: demo; Path=/; Secure\r\n" in encode_session(entry, 0)[1]
    for metadata in ([{"name": "demo", "value": ""}], [{"name": "Path", "value": "/"}],
                     [{"name": "demo", "value": "demo"}]*2):
        res["cookies"] = metadata
        _blocked(entry, "COOKIE_HEADER")
    res.pop("cookies")
    req.update(headers=_headers(("Cookie", "demo")), cookies=[{"name": "demo", "value": "demo"}])
    _blocked(entry, "COOKIE_HEADER")


def test_fiddler_params_only_post_not_original_even_if_encoded_length_matches() -> None:
    entry, req, _ = _entry()
    req.update(method="POST", bodySize=5, headers=_headers(("Content-Length", "5")),
               postData={"mimeType": "application/x-www-form-urlencoded",
                         "params": [{"name": "a", "value": "/"}]})
    # Both a=%2F and a=%2f fit the length and represent the same fields.
    _blocked(entry, "REQUEST_BODY")


def test_fiddler_empty_get_and_base64_response_do_not_invent_mime_or_request_framing() -> None:
    entry, req, res = _entry()
    req.update(bodySize=0, postData={"text": "", "mimeType": ""})
    res.update(bodySize=0, headers=_headers(("Content-Length", "0")),
               content={"text": "", "mimeType": "", "encoding": "base64", "size": 0})
    request, response, _, missing = encode_session(entry, 1)
    assert not missing and b"Content-" not in request
    assert response.endswith(b"Content-Length: 0\r\n\r\n") and b"Content-Type:" not in response
    for invalid in [{"size": -1}, {"text": "YQ=="}, {"encoding": "other"}]:
        original = dict(res["content"])
        res["content"].update(invalid)
        with pytest.raises(Har2LoadError):
            encode_session(entry, 1)
        res["content"] = original


@pytest.mark.parametrize(("cookies", "raw"), [
    ([{"name": "a", "value": ""}] * 2, "a="), ([{"name": "a", "value": ""}], "a=;a="),
    ([{"name": "a"}], "a="), ([None], "a="), ([{"name": "a", "value": ""}], "a"),
])
def test_cookie_proof_fails_closed_on_oversize_or_invalid_rows(
    cookies: list[JSONValue], raw: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("har2load.saz_http._ROW_LIMIT", 1)
    entry, req, _ = _entry()
    req.update(headers=_headers(("Cookie", raw)), cookies=cookies)
    _blocked(entry, "COOKIE_HEADER")


@pytest.mark.parametrize(("mime", "header"), [
    ("text/plain\r\nsecret: value", None), ('image/png;p="é"', None),
    ("image/jpeg", "image/png"), ("image/png;p=a", "image/png;p=b"),
])
def test_binary_content_still_requires_safe_consistent_mime(mime: str, header: str | None) -> None:
    entry, _, res = _entry()
    res["content"] = {"encoding": "base64", "size": 1, "mimeType": mime, "text": "YQ=="}
    if header:
        res["headers"] = _headers(("Content-Type", header))
    _blocked(entry, "TEXT_ENCODING")


@pytest.mark.parametrize(("text", "mime", "header"), [
    ("", "application/x-www-form-urlencoded", None),
    ("name=other", "application/x-www-form-urlencoded", None),
    ("name=value", "application/x-www-form-urlencoded", None),  # wrong case on the name
    ("Name=value", "multipart/form-data; boundary=b", "multipart/form-data; boundary=b"),
])
def test_nonempty_form_parameters_require_independent_agreement(
    text: str, mime: str, header: str | None,
) -> None:
    entry, req, _ = _entry()
    req["postData"] = {"text": text, "mimeType": mime,
                       "params": [{"name": "Name", "value": "value"}]}
    if header:
        req["headers"] = _headers(("Content-Type", header))
    _blocked(entry, "REQUEST_BODY")


def test_captured_urlencoded_bytes_are_retained_if_parameter_rows_agree() -> None:
    entry, req, _ = _entry()
    req["postData"] = {
        "text": "a=x%20y&a=&b=%C3%A9", "mimeType": "application/x-www-form-urlencoded",
        "params": [{"name": "a", "value": "x y"}, {"name": "a", "value": ""},
                   {"name": "b", "value": "é"}],
    }
    assert encode_session(entry, 0)[0].endswith(b"\r\n\r\na=x%20y&a=&b=%C3%A9")


@pytest.mark.parametrize(("mime", "header"), [
    ("multipart/form-data", None),
    ("multipart/form-data; boundary=one", "multipart/form-data"),
    ("multipart/form-data; boundary=one", "multipart/form-data; boundary=two"),
    ("application/json; profile=one", "application/json"),
])
def test_material_mime_parameters_are_not_lost(mime: str, header: str | None) -> None:
    entry, _, res = _entry()
    res["content"] = {"encoding": "base64", "size": 1, "mimeType": mime, "text": "YQ=="}
    if header:
        res["headers"] = _headers(("Content-Type", header))
    _blocked(entry, "TEXT_ENCODING")


@pytest.mark.parametrize(("wire", "code"), [(0, "BODY_SIZE"), (2, "AMBIGUOUS_CODING")])
def test_compressed_binary_requires_distinct_nonzero_transfer(wire: int, code: str) -> None:
    entry, _, res = _entry()
    res.update(bodySize=wire, headers=_headers(("Content-Encoding", "br")),
               content={"size": 2, "encoding": "base64", "text": "YWI="})
    _blocked(entry, code)


def test_binary_with_independent_encoded_and_decoded_sizes_is_not_decompressed() -> None:
    entry, _, res = _entry()
    res.update(bodySize=8, headers=_headers(("Content-Encoding", "br")),
               content={"size": 2, "encoding": "base64", "text": "AP8="})
    server = encode_session(entry, 500)[1]
    assert server.endswith(b"Content-Length: 2\r\n\r\n\x00\xff")
    assert b"Content-Encoding" not in server


@pytest.mark.parametrize(("coding", "data"), [
    ("gzip", b"\x1f\x8b\x08x"), ("deflate", b"\x78\x9cx"),
])
def test_ambiguous_binary_wrapper_is_not_stripped_based_on_sizes(coding: str, data: bytes) -> None:
    entry, _, res = _entry()
    res.update(bodySize=99, headers=_headers(("Content-Encoding", coding)),
               content={"size": len(data), "encoding": "base64",
                        "text": base64.b64encode(data).decode("ascii")})
    _blocked(entry, "AMBIGUOUS_CODING")


@pytest.mark.parametrize(("content", "limit", "code"), [
    ({"text": "é" * 4, "mimeType": "text/plain"}, 7, "BODY_LIMIT"),
    ({"text": "YWJjZA==", "encoding": "base64"}, 3, "BODY_LIMIT"),
    ({"text": "Yf==", "encoding": "base64"}, 8, "BASE64"),
])
def test_byte_budget_and_canonical_base64(
    content: Obj, limit: int, code: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("har2load.saz_http._BODY_LIMIT", limit)
    entry, _, res = _entry()
    res["content"] = content
    _blocked(entry, code)


@pytest.mark.parametrize("side", ["request", "response"])
def test_header_count_bound(side: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("har2load.saz_http._ROW_LIMIT", 1)
    entry, req, res = _entry()
    (req if side == "request" else res)["headers"] = _headers(("A", "1"), ("A", "2"))
    _blocked(entry, "HEADER")
