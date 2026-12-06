"""Synthetic checks of the opt-in decoded review view and its strict boundary."""

from copy import deepcopy

import pytest

from har2load.domain import Har2LoadError, JSONValue
from har2load.saz_http import encode_review_session, encode_session
from tests.test_saz_http import Obj, _entry, _headers

_UNAVAILABLE = b"X-Har2Load-Body-Status: unavailable\r\n"


def _failure() -> tuple[Obj, Obj]:
    entry, _, res = _entry()
    res.update(status=-1, statusText="", _failureText="private reason", headers=[], cookies=[],
               bodySize=-1, content={"size": -1, "mimeType": "x-unknown"})
    return entry, res


def test_ordinary_entry_is_byte_identical_and_unmodified() -> None:
    entry, _, _ = _entry()
    before = deepcopy(entry)
    assert encode_review_session(entry, 9) == (*encode_session(entry, 9), ())
    assert entry == before


@pytest.mark.parametrize("count", [-42, 0, 7])
def test_noisy_integer_size_does_not_override_validated_bytes(count: int) -> None:
    entry, _, res = _entry()
    res.update(bodySize=count, headers=_headers(("Content-Length", "2")))
    before = deepcopy(entry)
    _, server, _, missing, issues = encode_review_session(entry, 0)
    assert server.endswith(b"Content-Length: 2\r\n\r\n\xc3\xa9") and not missing
    assert issues == ("response_body_size_ignored",) and entry == before
    with pytest.raises(Har2LoadError):
        encode_session(entry, 0)


def test_cookie_disagreement_preserves_raw_fields_and_never_uses_metadata_values() -> None:
    entry, req, res = _entry()
    req.update(headers=_headers(("cOOkie", 'one="a"'), ("Cookie", "two=b")),
               cookies=[{"name": "one", "value": "a"}])
    res.update(headers=_headers(("Set-Cookie", "a=1; Path=/"), ("set-cookie", "a=2; Path=/b")),
               cookies=[{"name": "private", "value": "unused"}], bodySize=-19)
    before = deepcopy(entry)
    client, server, _, _, issues = encode_review_session(entry, 0)
    assert b'cOOkie: one="a"\r\nCookie: two=b\r\n' in client
    assert b"Set-Cookie: a=1; Path=/\r\nset-cookie: a=2; Path=/b\r\n" in server
    assert b"private" not in server and before == entry
    assert issues == ("request_cookie_mismatch", "response_cookie_mismatch",
                      "response_body_size_ignored")
    with pytest.raises(Har2LoadError):
        encode_session(entry, 0)


def test_cookie_metadata_without_wire_header_is_reported_not_materialized() -> None:
    entry, req, _ = _entry()
    req["cookies"] = [{"name": "a", "value": "b"}]
    client, _, _, _, issues = encode_review_session(entry, 0)
    assert b"Cookie:" not in client and issues == ("request_cookie_mismatch",)


@pytest.mark.parametrize("row", [None, {"name": "a"}, {"name": "a", "value": True}])
def test_cookie_mismatch_cannot_hide_malformed_later_row(row: JSONValue) -> None:
    entry, req, _ = _entry()
    req["cookies"] = [{"name": "first", "value": "unmatched"}, row]
    with pytest.raises(Har2LoadError) as exc:
        encode_review_session(entry, 0)
    assert exc.value.code == "SAZ_COOKIE_HEADER"


def test_cookie_pair_limit_survives_earlier_unparseable_token(monkeypatch: pytest.MonkeyPatch
                                                            ) -> None:
    monkeypatch.setattr("har2load.saz_http._ROW_LIMIT", 2)
    entry, req, _ = _entry()
    req.update(headers=_headers(("Cookie", "invalid"), ("Cookie", "a=1;b=2")),
               cookies=[{"name": "a", "value": "1"}])
    with pytest.raises(Har2LoadError):
        encode_review_session(entry, 0)


def test_empty_mime_placeholder_is_not_emitted_as_content_type() -> None:
    entry, _, res = _entry()
    res.update(bodySize=8, content={"size": 0, "mimeType": "x-unknown", "encoding": "base64",
                                    "text": ""})
    _, server, _, missing, issues = encode_review_session(entry, 0)
    assert server.endswith(b"Content-Length: 0\r\n\r\n") and b"Content-Type:" not in server
    assert not missing and issues == ("empty_unknown_mime", "response_body_size_ignored")
    with pytest.raises(Har2LoadError):
        encode_session(entry, 0)


def test_empty_chunked_length_can_include_transfer_framing() -> None:
    entry, _, res = _entry()
    res.update(httpVersion="HTTP/1.1", bodySize=5, content={"size": 0},
               headers=_headers(("Transfer-Encoding", "chunked")))
    assert encode_review_session(entry, 0) == (*encode_session(entry, 0), ())


def test_absent_base64_text_with_corroborating_empty_length_is_not_a_gap() -> None:
    entry, _, res = _entry()
    res.update(bodySize=0, content={"size": 0, "encoding": "base64"},
               headers=_headers(("Content-Length", "0")))
    _, server, _, missing, issues = encode_review_session(entry, 0)
    assert not missing and _UNAVAILABLE not in server
    assert issues == ("empty_encoded_body_without_text",)


@pytest.mark.parametrize(("size", "count", "length", "missing"), [
    (-1, -1, None, True), (0, 0, None, False), (14, -1, None, True),
    (0, 14, None, True), (-1, 0, "0", False), (-1, -1, "14", True),
])
def test_missing_text_never_fabricates_body_or_hides_gap(size: int, count: int, length: str | None,
                                                       missing: bool) -> None:
    entry, _, res = _entry()
    res.update(bodySize=count, content={"size": size},
               headers=_headers(("Content-Length", length)) if length else [])
    _, server, _, gap, issues = encode_review_session(entry, 0)
    assert server.endswith(b"Content-Length: 0\r\n\r\n")
    assert (_UNAVAILABLE in server) is missing and gap is missing
    assert ("response_body_unavailable" in issues) is missing


@pytest.mark.parametrize(("method", "status", "length"), [
    ("HEAD", 200, "13"), ("GET", 304, "13"), ("GET", 204, None), ("GET", 205, "0"),
])
def test_bodyless_semantics_keep_representation_metadata(method: str, status: int,
                                                       length: str | None) -> None:
    entry, req, res = _entry()
    req["method"] = method
    res.update(status=status, headers=_headers(("Content-Length", length)) if length else [],
               bodySize=13, content={"size": -1})
    _, server, _, missing, issues = encode_review_session(entry, 0)
    assert not missing and _UNAVAILABLE not in server and issues == ("response_body_size_ignored",)
    if length:
        assert f"Content-Length: {length}\r\n".encode() in server


def test_corroborated_failure_has_no_server_message_not_even_a_synthetic_status() -> None:
    entry, _ = _failure()
    before = deepcopy(entry)
    client, server, https, missing, issues = encode_review_session(entry, 13)
    assert client.startswith(b"GET ") and https and not missing and server == b""
    assert issues == ("response_unavailable",) and entry == before
    with pytest.raises(Har2LoadError) as exc:
        encode_session(entry, 13)
    assert exc.value.code == "SAZ_STATUS"


@pytest.mark.parametrize(("key", "value"), [
    ("_failureText", None), ("_failureText", " "), ("headers", None),
    ("headers", _headers(("X-Test", "x"))), ("cookies", [{"name": "a", "value": "b"}]),
    ("content", {"size": 2}), ("content", {"text": "x"}), ("content", {"_file": "not opened"}),
    ("content", {"encoding": "unknown"}), ("statusText", "OK"), ("bodySize", 1),
    ("httpVersion", "h2"), ("redirectURL", "https://example.test/"), ("headersSize", 12),
    ("_transferSize", 22), ("status", -1.0), ("status", 0), ("status", -2),
    ("_rawHeaders", "HTTP/1.1 200 OK\r\n"), ("cookies", None),
])
def test_failure_sentinel_requires_independent_evidence(key: str, value: JSONValue) -> None:
    entry, res = _failure()
    res[key] = value
    with pytest.raises(Har2LoadError) as exc:
        encode_review_session(entry, 7)
    assert str(exc.value).startswith("Entry #7: ") and "private reason" not in str(exc.value)


@pytest.mark.parametrize(("field", "value"), [
    ("bodySize", False), ("bodySize", "2"), ("content", {"text": None}),
    ("content", {"size": -2}), ("content", {"mimeType": "text/plain", "size": 4, "text": "a"}),
    ("content", {"mimeType": "x-unknown", "text": "x"}),
    ("content", {"mimeType": '"x-unknown"', "text": ""}),
    ("content", {"encoding": "unknown", "text": ""}),
    ("content", {"encoding": "base64", "text": "ZB=="}),
    ("headers", _headers(("Content-Length", "3"))),
    ("headers", _headers(("Content-Length", "2"), ("Transfer-Encoding", "chunked"))),
    ("headers", _headers(("Content-Encoding", "unknown"))),
    ("headers", _headers(("X-Field", "bad\r\nInjected: yes"))),
])
def test_review_does_not_relax_unrelated_response_errors(field: str, value: JSONValue) -> None:
    entry, _, res = _entry()
    res[field] = value
    with pytest.raises(Har2LoadError):
        encode_review_session(entry, 0)


def test_placeholder_conflicting_type_or_quoted_url_are_not_repaired() -> None:
    entry, req, res = _entry()
    res.update(content={"size": 0, "mimeType": "x-unknown", "text": ""},
               headers=_headers(("Content-Type", "text/plain")))
    with pytest.raises(Har2LoadError):
        encode_review_session(entry, 0)
    res["headers"] = []
    req["url"] = '"https://example.test/"'
    with pytest.raises(Har2LoadError):
        encode_review_session(entry, 0)


@pytest.mark.parametrize(("data", "size", "wire"), [
    ("YQ==", 1, None), ("YQ==", 1, 1), ("H4sI", 3, 5), ("YQ==", 2, 5),
])
def test_coded_binary_still_needs_decoded_size_and_distinct_transfer_evidence(
    data: str, size: int, wire: int | None,
) -> None:
    entry, _, res = _entry()
    fields = _headers(("Content-Encoding", "gzip"))
    if wire is not None:
        fields.extend(_headers(("Content-Length", str(wire))))
    res.update(bodySize=-59, headers=fields, content={"encoding": "base64", "text": data,
                                                      "size": size})
    with pytest.raises(Har2LoadError):
        encode_review_session(entry, 0)


def test_validated_binary_with_independent_lengths_survives_noisy_body_size() -> None:
    entry, _, res = _entry()
    res.update(bodySize=0, headers=_headers(("Content-Encoding", "gzip"), ("Content-Length", "9")),
               content={"encoding": "base64", "text": "YQ==", "size": 1})
    _, server, _, missing, issues = encode_review_session(entry, 0)
    assert not missing and server.endswith(b"Content-Length: 1\r\n\r\na")
    assert issues == ("response_body_size_ignored",)


def test_review_does_not_use_noisy_body_size_to_prove_binary_was_decoded() -> None:
    entry, _, res = _entry()
    res.update(bodySize=99, headers=_headers(("Content-Encoding", "br")),
               content={"encoding": "base64", "text": "YQ==", "size": 1})
    with pytest.raises(Har2LoadError) as exc:
        encode_review_session(entry, 0)
    assert exc.value.code == "SAZ_AMBIGUOUS_CODING"


def test_base64_budget_is_checked_after_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("har2load.saz_http._REVIEW_BODY_LIMIT", 4)
    entry, _, res = _entry()
    res["content"] = {"encoding": "base64", "size": 4, "text": "YWJjZA=="}
    assert encode_review_session(entry, 0)[1].endswith(b"\r\n\r\nabcd")
    res["content"] = {"encoding": "base64", "size": 5, "text": "YWJjZGU="}
    with pytest.raises(Har2LoadError) as exc:
        encode_review_session(entry, 0)
    assert exc.value.code == "SAZ_BODY_LIMIT"


def test_limits_are_opt_in_and_apply_only_to_the_decoded_response() -> None:
    entry, req, res = _entry()
    limit = 32 * 1024 * 1024
    content: Obj = {"mimeType": "text/plain", "text": "a" * limit}
    res["content"] = content
    assert encode_review_session(entry, 0)[4] == ("extended_response_body_limit",)
    with pytest.raises(Har2LoadError) as exc:
        encode_session(entry, 0)
    assert exc.value.code == "SAZ_BODY_LIMIT"
    content["text"] = "a" * (limit + 1)
    with pytest.raises(Har2LoadError) as exc:
        encode_review_session(entry, 0)
    assert exc.value.code == "SAZ_BODY_LIMIT"
    req["postData"] = {"mimeType": "text/plain", "text": "a" * (limit // 2 + 1)}
    res.pop("content")
    with pytest.raises(Har2LoadError) as exc:
        encode_review_session(entry, 0)
    assert exc.value.code == "SAZ_BODY_LIMIT"
