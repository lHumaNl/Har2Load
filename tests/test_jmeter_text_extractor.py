"""Synthetic pattern checks only; Python matching is not a native JMeter test."""

import re

import pytest

from har2load.domain import JSONValue
from har2load.jmeter_text_extractor import lower

_QUERY: dict[str, JSONValue] = {
    "dialect": "query_token_v1", "key": "state", "variable_id": "var_location"}
_ROW: dict[str, JSONValue] = {
    "area": "response_body", "selector": _QUERY, "cardinality": "exactly_one",
    "allow_empty": False, "on_failure": "mark_error_and_continue"}


def test_location_counts_empty_lines_without_crossing_or_splitting_fields() -> None:
    selected = lower({**_ROW, "area": "response_headers", "allow_empty": True,
                      "selector": {"dialect": "name_v1", "name": "Location"},
                      "cardinality": "occurrence", "occurrence": 3}, "string")
    assert selected is not None and selected.match_number == 3
    pattern = dict(selected.settings)["regex"]
    assert pattern.startswith("(?im)^Location:") and r"\s" not in pattern
    padding = " \t" * 100_000
    headers = (f"Location:\nLOCATION:{padding}\r\nOther: Location: ignored\n"
               f" Location: ignored\nlOcAtIoN:\t a{padding}b{padding}\r\nLocation:x")
    assert re.findall(pattern, headers) == ["", "", f"a{padding}b", "x"]


def test_query_token_uses_first_capture_and_leaves_scope_to_attachment() -> None:
    selected = lower(_ROW, "string")
    assert selected is not None and selected.component == "RegexExtractor"
    assert dict(selected.properties("token")) == {
        "RegexExtractor.useHeaders": "false",
        "RegexExtractor.regex": r"[?&]state=([A-Za-z0-9._~-]+)(?=[&#]|$)",
        "RegexExtractor.template": "$1$", "RegexExtractor.match_number": "1",
        "RegexExtractor.refname": "token", "RegexExtractor.default": "ERROR_token"}


@pytest.mark.parametrize(("suffix", "expected"), [
    ("?state=A0._~-z", ["A0._~-z"]), ("?a=b&state=abc&b=c", ["abc"]),
    ("?state=xyz#section", ["xyz"]), ("?state=&other=1", []), ("?state=abc%20", []),
    ("?state=abc+def", []), ("?state=abc=", []), ("?state=abcé", []),
    ("?State=abc", []), ("?mystate=abc", []), ("/state=abc", []),
])
def test_query_token_matches_only_whole_unencoded_tokens(suffix: str, expected: list[str]) -> None:
    selected = lower(_ROW, "string")
    assert selected is not None
    assert re.findall(dict(selected.settings)["regex"], "/redirect" + suffix) == expected


@pytest.mark.parametrize("changes", [
    {"area": "response_headers"}, {"allow_empty": True}, {"occurrence": 2},
    {"cardinality": "occurrence", "occurrence": 1}, {"on_failure": "ignore"},
    {"selector": {**_QUERY, "variable_id": ""}}, {"selector": {**_QUERY, "key": ".*"}},
    {"selector": {**_QUERY, "key": "k" * 65}}, {"selector": {**_QUERY, "key": "1x"}},
])
def test_query_token_rejects_unsupported_shapes(changes: dict[str, JSONValue]) -> None:
    assert lower({**_ROW, **changes}, "string") is None


def test_query_token_requires_string_and_uses_the_declared_key() -> None:
    assert lower(_ROW, "integer") is None
    key = "K_42" + "a" * 60
    selected = lower({**_ROW, "selector": {**_QUERY, "key": key}}, "string")
    assert selected is not None
    assert re.findall(dict(selected.settings)["regex"], f"?{key}=ok&state=no") == ["ok"]
