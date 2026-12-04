"""Body gaps have their own results and never authorize changing recorded payloads."""

import json
from pathlib import Path
from typing import Any

import pytest

from har2load.http1_convert import convert_http1
from tests.test_http1_convert import Row, exchange, header, source


@pytest.mark.parametrize(("content", "extras", "warnings", "absent"), [
    ({}, {}, ["TEXT_ABSENT"], 1),
    ({"size": 0}, {}, ["TEXT_ABSENT"], 1),
    ({"size": 5}, {"bodySize": 0}, ["TEXT_ABSENT"], 1),
    ({"size": 0}, {"bodySize": 5}, ["TEXT_ABSENT", "TRANSFER_CONFLICT"], 1),
    ({"size": 0, "text": ""}, {}, [], 0),
    ({"size": 9, "text": ""}, {}, ["SIZE_CONFLICT"], 0),
    ({"size": 0, "text": "x"}, {}, ["SIZE_CONFLICT"], 0),
    ({"size": 1, "text": "ö", "mimeType": "text/plain;charset=utf-8"}, {}, ["SIZE_CONFLICT"], 0),
    ({"size": 1, "text": "ö", "mimeType": "text/plain;charset=latin1"}, {}, [], 0),
    ({"size": 0, "text": ""}, {"bodySize": 1}, ["TRANSFER_CONFLICT"], 0),
    ({"size": 1, "text": "eA==", "encoding": "base64"},
     {"bodySize": 10, "headers": [header("Content-Length", "1")]}, [], 0),
    ({"size": 2, "text": "ö", "mimeType": "text/plain;charset=utf-8"},
     {"bodySize": 11, "headers": [header("Content-Length", "2")]}, [], 0),
    ({"size": 1, "text": "x"}, {"headers": [header("Content-Length", "43")]},
     ["TRANSFER_CONFLICT"], 0),
    ({"size": 1, "text": "x"}, {"bodySize": 12, "headers": [header("Content-Encoding", "gzip")]},
     [], 0),
    ({"size": 1, "text": "x"}, {"bodySize": 0, "_fromDiskCache": True}, [], 0),
    ({"size": 1, "text": "eA==", "encoding": "base64"}, {}, [], 0),
    ({"size": 2, "text": "eA==", "encoding": "base64"}, {}, ["SIZE_CONFLICT"], 0),
    ({"size": 1, "text": "//==", "encoding": "base64"}, {}, ["INVALID_ENCODING"], 0),
    ({"size": 1, "text": 1}, {}, ["INVALID_TEXT"], 0),
    ({"size": 1, "text": "\ud800"}, {}, ["INVALID_TEXT"], 0),
    ({"size": 1, "_file": "/not/read"}, {}, ["TEXT_ABSENT", "EXTERNAL_CONTENT"], 1),
    ({"size": 0}, {"status": 204}, [], 1),
    ({"size": 1, "text": "x"}, {"status": 204}, ["BODYLESS_CONFLICT"], 0),
    ({"size": 1, "text": "x"}, {"_failureText": "private reason"}, ["FAILED_REQUEST"], 0),
])
def test_body_evidence_is_separate(tmp_path: Path, content: Row, extras: Row,
                                   warnings: list[str], absent: int) -> None:
    row = exchange()
    row["response"].update(content=content, **extras)
    path, out = source(tmp_path, row), tmp_path / "view.har"
    result: Any = convert_http1(path, out)
    assert result["status"] == ("completed_with_diagnostics" if warnings else "ok")
    assert result["data"]["body_warning_counts"] == {"HTTP1_BODY_" + w: 1 for w in warnings}
    assert result["data"]["response_text_absent_count"] == absent
    assert result["data"]["blocked_count"] == 0
    written = json.loads(out.read_bytes())["log"]["entries"][0]["response"]
    assert written["content"] == content
    assert written.get("bodySize") == extras.get("bodySize")


def test_ordinary_unknown_status_is_not_repaired(tmp_path: Path) -> None:
    row = exchange("HTTP/1.1")
    row["response"]["status"] = 0
    path, out = source(tmp_path, row), tmp_path / "out.har"
    result: Any = convert_http1(path, out)
    assert out.read_bytes() == path.read_bytes()
    assert result["data"]["unchanged_count"] == 1
    assert result["data"]["body_warning_counts"] == {"HTTP1_BODY_STATUS_UNKNOWN": 1}


def test_body_previews_cannot_hide_blocker_and_totals_are_exact(tmp_path: Path) -> None:
    row = exchange()
    del row["response"]["content"]["text"]
    blocked = exchange()
    blocked["response"]["status"] = 0
    result: Any = convert_http1(source(tmp_path, *([row] * 40), blocked), None)
    assert result["truncated"] and result["continuation"] is None
    assert result["diagnostics"][0]["location"] == "/log/entries/40/response/status"
    assert result["data"]["body_warning_counts"]["HTTP1_BODY_TEXT_ABSENT"] == 40
    assert result["data"]["convertible_count"] == 40 and result["data"]["blocked_count"] == 1
