"""Synthetic, offline acceptance checks of the HTTP/1.x preparation copy."""

import hashlib
import json
import os
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from har2load.domain import Har2LoadError
from har2load.http1_convert import convert_http1

type Row = dict[str, Any]
HOST = "Private.invalid:8443"
PATH = "/a%2fb?x=a+b&x=a%20b&y=&"
URL = f"https://{HOST}{PATH}"


def header(name: str, value: str, **extra: Any) -> Row:
    return {"name": name, "value": value, **extra}


def exchange(version: str = "HTTP/2", pseudo: bool = False) -> Row:
    req = [header(":method", "POST"), header(":scheme", "https"),
           header(":path", PATH), header(":authority", HOST)] if pseudo else []
    res = [header(":status", "599")] if pseudo else []
    return {"comment": "private label", "request": {"method": "POST", "url": URL,
            "httpVersion": version, "headers": req, "postData": {"text": "private body"}},
            "response": {"httpVersion": version, "status": 599, "headers": res,
                         "content": {"size": 1, "text": "x"}}}


def source(tmp_path: Path, *entries: Row) -> Path:
    path = tmp_path / "source.har"
    path.write_text(json.dumps({"log": {"entries": entries}}, indent=2), encoding="utf-8")
    return path


def test_version_and_pseudo_axes_and_idempotence(tmp_path: Path) -> None:
    entries = [exchange(v, p) for v, p in product(("HTTP/1.1", "HTTP/2"), (False, True))]
    path, out = source(tmp_path, *entries), tmp_path / "view.har"
    report: Any = convert_http1(path, None)
    data = report["data"]
    assert (report["operation"], report["status"]) == ("convert.http1", "ok")
    assert list(tmp_path.iterdir()) == [path]
    assert (data["unchanged_count"], data["convertible_count"], data["blocked_count"]) == (1, 3, 0)
    for side in ("request", "response"):
        assert data["version_counts"][side] == {"http/1.1": 2, "http/2": 2}
        assert data["pseudo_header_entry_counts_by_version"][side] == {"http/1.1": 1, "http/2": 1}
    assert convert_http1(path, out)["data"] == data | {"write_performed": True}
    converted = json.loads(out.read_bytes())["log"]["entries"]
    assert converted[0] == entries[0]
    for row in converted[1:]:
        assert row["request"]["headers"] == [header("Host", HOST)]
        assert row["response"]["headers"] == []
        assert row["request"]["httpVersion"] == row["response"]["httpVersion"] == "HTTP/1.1"
    again: Any = convert_http1(out, None)
    assert again["data"]["capture_sha256"] == again["data"]["output_sha256"]


_LEXICAL = (
    b'\xef\xbb\xbf{\r\n "log" : {"entries":[{"response":'
    b'{"content":{"size":1,"text":"\\u0078"},"headers":[{"name":"Set-Cookie","value":"a=1"},'
    b'{"value":"499","name":":status"},{"value":"b=2", "name":"sET-coOKie",'
    b'"_n":0.123456789012345678901234500}],"status":499,"httpVersion":"h2"},'
    b'"request":{"http\\u0056ersion":"HTTP/2.0","method":"POST","url":"https://EX.test/?",'
    b'"headers":[{"name":":authority","value":"\\u0045X.test","comment":"keep me"},'
    b'{"name":":path","value":"/?"}],"postData":{"text":"HTTP/2.0"}},'
    b'"time":-0.00e+123,"comment":"\\u0061","_tail":[null,900719925474099300001]}]},'
    b'"_marker":"httpVersion"}\r\n'
)


def test_exact_bytes_and_sha_and_permissions(tmp_path: Path) -> None:
    path, out = tmp_path / "in.har", tmp_path / "out.har"
    path.write_bytes(_LEXICAL)
    expected = (_LEXICAL.replace(b'"httpVersion":"h2"', b'"httpVersion":"HTTP/1.1"')
                .replace(b'\\u0056ersion":"HTTP/2.0"', b'\\u0056ersion":"HTTP/1.1"')
                .replace(b'":authority"', b'"Host"')
                .replace(b',{"name":":path","value":"/?"}', b"")
                .replace(b'{"value":"499","name":":status"},', b""))
    check: Any = convert_http1(path, None)
    result: Any = convert_http1(path, out)
    assert out.read_bytes() == expected and path.read_bytes() == _LEXICAL
    assert hashlib.sha256(_LEXICAL).hexdigest() == (
        "4bb519c8a1b8407ee813af2ae04269779aca29718abf8998690c5c03ee104b30")
    assert hashlib.sha256(expected).hexdigest() == (
        "d897ab7fcd7caf3ada006a61a4007ad2c2b059755a8e8922bb5ad7d4251f63ff")
    for report in (check, result):
        assert report["data"]["capture_sha256"] == hashlib.sha256(_LEXICAL).hexdigest()
        assert report["data"]["output_sha256"] == hashlib.sha256(expected).hexdigest()
    if os.name == "posix":
        assert out.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(("side", "key", "value", "code"), [
    ("request", "method", "CONNECT", "TUNNEL_UNSUPPORTED"),
    ("request", "method", "T R", "METHOD_INVALID"),
    ("request", "url", "https://u@private.invalid/", "AUTHORITY_INVALID"),
    ("request", "url", "https://foo.invalid:65536/", "AUTHORITY_INVALID"),
    ("request", "url", "https://0177.1/", "AUTHORITY_INVALID"),
    ("request", "url", "https://h.invalid/a%2", "URL_INVALID"),
    ("request", "url", "https://h.invalid/a#frag", "URL_INVALID"),
    ("request", "url", "https://h.invalid/a\n", "URL_INVALID"),
    ("request", "url", "https://h.invalid/\ud800", "URL_INVALID"),
    ("request", "url", "https://h.invalid\\evil/a", "AUTHORITY_INVALID"),
    ("request", "url", "wss://h.invalid/", "URL_INVALID"),
    ("request", "httpVersion", "h3", "VERSION_UNSUPPORTED"),
    ("response", "httpVersion", [], "VERSION_UNSUPPORTED"),
    ("response", "status", 0, "STATUS_INVALID"),
    ("response", "status", None, "STATUS_INVALID"),
    ("response", "status", "200", "STATUS_INVALID"),
    ("response", "status", True, "STATUS_INVALID"),
    ("response", "status", 101, "TRANSPORT_UNSUPPORTED"),
    ("response", "statusText", "header\r\nbad", "STATUS_TEXT_INVALID"),
    ("response", "headers", {}, "HEADERS_INVALID"),
    ("response", "content", {"mimeType": "application/grpc+proto"}, "GRPC_UNSUPPORTED"),
    ("request", "postData", {"mimeType": "APPLICATION/GRPC"}, "GRPC_UNSUPPORTED"),
    ("response", "_trailers", [header("X-End", "v")], "TRANSPORT_UNSUPPORTED"),
])
def test_no_partial_output(tmp_path: Path, side: str, key: str, value: Any, code: str) -> None:
    ordinary, bad = exchange("HTTP/1.0"), exchange()
    bad[side][key] = value
    path, out = source(tmp_path, ordinary, bad, exchange()), tmp_path / "view.har"
    check: Any = convert_http1(path, None)
    assert check == convert_http1(path, out)
    assert not out.exists() and check["status"] == "error"
    data = check["data"]
    assert data["output_sha256"] is None and not data["write_performed"]
    assert (data["unchanged_count"], data["convertible_count"], data["blocked_count"]) == (1, 1, 1)
    assert data["blocker_counts"] == {"HTTP1_" + code: 1}
    suffix = "/mimeType" if code == "GRPC_UNSUPPORTED" else ""
    assert check["diagnostics"][0]["location"] == f"/log/entries/1/{side}/{key}{suffix}"
    assert "private" not in json.dumps(check)


@pytest.mark.parametrize(("side", "fields", "code"), [
    ("request", [(":status", "599")], "PSEUDO_INVALID"),
    ("response", [(":scheme", "https")], "PSEUDO_INVALID"),
    ("request", [(":method", "POST")] * 2, "PSEUDO_INVALID"),
    ("request", [(":protocol", "websocket")], "PSEUDO_INVALID"),
    ("request", [(":Method", "POST")], "PSEUDO_INVALID"),
    ("request", [(":authority", "Private.invalid")], "AUTHORITY_CONFLICT"),
    ("request", [("host", HOST), ("Host", HOST)], "SINGLETON_DUPLICATE"),
    ("request", [("host", "Private.invalid:443")], "HOST_CONFLICT"),
    ("request", [(":path", "/a%2Fb?x=a+b&x=a%20b&y=&")], "PSEUDO_CONFLICT"),
    ("request", [(":path", PATH.replace("+", "%20"))], "PSEUDO_CONFLICT"),
    ("request", [(":path", PATH[:-1])], "PSEUDO_CONFLICT"),
    ("request", [(":method", "post")], "PSEUDO_CONFLICT"),
    ("request", [(":scheme", "http")], "SCHEME_CONFLICT"),
    ("response", [(":status", "598")], "PSEUDO_CONFLICT"),
    ("response", [(":status", "0599")], "PSEUDO_CONFLICT"),
    ("request", [("a b", "v")], "HEADER_NAME_INVALID"),
    ("response", [("ok", "a\x00b")], "HEADER_VALUE_INVALID"),
    ("response", [("Content-Type", "application/grpc; x=y")], "GRPC_UNSUPPORTED"),
    ("request", [("TE", "trailers")], "TRANSPORT_UNSUPPORTED"),
    ("response", [("Trailer", "x")], "TRANSPORT_UNSUPPORTED"),
    ("request", [("Upgrade", "websocket")], "TRANSPORT_UNSUPPORTED"),
])
def test_indexed_field_block(tmp_path: Path, side: str, fields: list[tuple[str, str]],
                             code: str) -> None:
    row = exchange()
    row[side]["headers"] = [header(k, v) for k, v in fields]
    result: Any = convert_http1(source(tmp_path, row), None)
    assert result["data"]["blocker_counts"] == {"HTTP1_" + code: 1}
    index = len(fields) - 1
    assert result["diagnostics"][0]["location"].startswith(f"/log/entries/0/{side}/headers/{index}")


@pytest.mark.parametrize(("url", "authority", "pseudo_path"), [
    ("HTTPS://EXample.invalid:443?", "example.invalid", "/?"),
    ("http://example.invalid", "example.invalid:80", "/"),
    ("https://[::1]:9443?q=", "[0:0:0:0:0:0:0:1]:9443", "/?q="),
])
def test_validated_existing_host_is_not_rewritten(tmp_path: Path, url: str, authority: str,
                                                 pseudo_path: str) -> None:
    row = exchange()
    row["request"]["url"] = url
    host = header("hOSt", authority, comment="keep")
    row["request"]["headers"] = [header(":authority", authority), host,
                                 header(":path", pseudo_path)]
    out = tmp_path / "view.har"
    assert convert_http1(source(tmp_path, row), out)["status"] == "ok"
    assert json.loads(out.read_bytes())["log"]["entries"][0]["request"]["headers"] == [host]


def test_cannot_discard_pseudo_extensions(tmp_path: Path) -> None:
    row = exchange(pseudo=True)
    row["request"]["headers"][0]["_extra"] = {"x": 1}
    result: Any = convert_http1(source(tmp_path, row), None)
    assert result["data"]["blocker_counts"] == {"HTTP1_PSEUDO_METADATA_UNREPRESENTABLE": 1}


def test_mixed_versions_and_no_status_phrase_invention(tmp_path: Path) -> None:
    row = exchange("HTTP/1.0")
    row["response"]["httpVersion"] = "h2"
    row["request"]["headers"] = [header("Connection", "keep-alive")]
    out = tmp_path / "view.har"
    result: Any = convert_http1(source(tmp_path, row), out)
    assert result["status"] == "ok" and result["data"]["convertible_count"] == 1
    record = json.loads(out.read_bytes())["log"]["entries"][0]
    assert record["request"] == row["request"]  # Do not synthesize Host on a plain HTTP/1.0 side.
    assert record["response"]["httpVersion"] == "HTTP/1.1"
    assert "statusText" not in record["response"]


def test_unconverted_response_keeps_http1_framing(tmp_path: Path) -> None:
    row = exchange("HTTP/1.1")
    row["request"]["httpVersion"] = "HTTP/2"
    row["response"]["headers"] = [header("Transfer-Encoding", "chunked")]
    out = tmp_path / "view.har"
    assert convert_http1(source(tmp_path, row), out)["status"] == "ok"
    assert json.loads(out.read_bytes())["log"]["entries"][0]["response"] == row["response"]


@pytest.mark.parametrize(("version", "pseudo"), [("HTTP/1.1", True), ("HTTP/2", False)])
def test_split_request_cookie_cannot_be_collapsed(tmp_path: Path, version: str, pseudo: bool
                                                 ) -> None:
    row = exchange(version, pseudo)
    fields = row["request"]["headers"]
    fields.extend([header("Cookie", "a=1"), header("cOoKiE", "b=2")])
    out = tmp_path / "view.har"
    report: Any = convert_http1(source(tmp_path, row), out)
    assert report["data"]["blocker_counts"] == {"HTTP1_SPLIT_COOKIE_UNSUPPORTED": 1}
    assert report["diagnostics"][0]["location"] == f"/log/entries/0/request/headers/{len(fields)-1}"
    assert not out.exists()


def test_generated_copy_must_fit_same_structural_budget(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    path, out = source(tmp_path, exchange()), tmp_path / "view.har"
    # This fixture has 71 structural tokens. Inserting a Host row adds nine.
    monkeypatch.setattr("har2load.http1_render._TOKEN_LIMIT", 79)
    check: Any = convert_http1(path, None)
    assert convert_http1(path, out) == check and not out.exists()
    assert check["status"] == "error" and check["data"]["convertible_count"] == 1
    assert check["data"]["output_blocker"] == "HTTP1_OUTPUT_LIMIT"
    monkeypatch.setattr("har2load.http1_render._TOKEN_LIMIT", 80)
    report: Any = convert_http1(path, out)
    replay: Any = convert_http1(out, None)
    assert report["status"] == replay["status"] == "ok"
    assert replay["data"]["output_sha256"] == report["data"]["output_sha256"]


def test_generated_host_must_fit_final_field_count(tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("har2load.http1_plan._MAX_HEADER_ROWS", 2)
    row = exchange()
    row["request"]["headers"] = [header("X-Item", "1"), header("X-Item", "2")]
    out = tmp_path / "view.har"
    report: Any = convert_http1(source(tmp_path, row), out)
    assert report["data"]["blocker_counts"] == {"HTTP1_HEADER_LIMIT": 1}
    assert not out.exists()


def test_no_overwrite_symlink_or_same_path(tmp_path: Path) -> None:
    path = source(tmp_path, exchange())
    raw = path.read_bytes()
    alias = tmp_path / "alias.har"
    alias.symlink_to(path)
    for dest in (path, alias):
        with pytest.raises(Har2LoadError) as err:
            convert_http1(path, dest)
        assert err.value.code == "HTTP1_DESTINATION_EXISTS"
    assert path.read_bytes() == raw and alias.is_symlink()
    assert set(tmp_path.iterdir()) == {path, alias}


def test_duplicate_json_rejection_in_extension(tmp_path: Path) -> None:
    path, out = tmp_path / "source.har", tmp_path / "out.har"
    path.write_bytes(_LEXICAL.replace(b'"_tail":[', b'"_tail":null,"_tail":['))
    with pytest.raises(Har2LoadError) as err:
        convert_http1(path, out)
    assert err.value.code == "HAR_DUPLICATE_KEY" and not out.exists()


@pytest.mark.parametrize(("side", "key", "value"), [
    ("request", "method", "CONNECT"), ("response", "status", 101),
    ("request", "headers", [header("Upgrade", "websocket")]),
    ("response", "content", {"mimeType": "application/grpc+json"}),
])
def test_nonordinary_h1_transport_not_passed_through(tmp_path: Path, side: str, key: str,
                                                     value: Any) -> None:
    row = exchange("HTTP/1.1")
    row[side][key] = value
    result: Any = convert_http1(source(tmp_path, row), None)
    assert result["status"] == "error" and result["data"]["blocked_count"] == 1


@pytest.mark.parametrize("extra", [b"[" * 128 + b"0" + b"]" * 128, b"[" + b"0," * 500_000 + b"0]"])
def test_parser_allocation_limits(tmp_path: Path, extra: bytes, monkeypatch: pytest.MonkeyPatch
                                  ) -> None:
    path = tmp_path / "source.har"
    path.write_bytes(b'{"log":{"entries":[]},"extra":' + extra + b"}")
    monkeypatch.setattr("har2load.http1_convert.load_entries", lambda _: pytest.fail("unbounded"))
    with pytest.raises(Har2LoadError) as err:
        convert_http1(path, None)
    assert err.value.code == "HTTP1_JSON_LIMIT"


def test_literal_json_punctuation_is_not_structure(tmp_path: Path) -> None:
    row = exchange()
    row["_uninterpreted"] = '[{,:\\"' * 100_000
    out = tmp_path / "copy.har"
    result = convert_http1(source(tmp_path, row), out)
    assert result["status"] == "ok"
    copied = json.loads(out.read_bytes())["log"]["entries"][0]
    assert copied["_uninterpreted"] == row["_uninterpreted"]
