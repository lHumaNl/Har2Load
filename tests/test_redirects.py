"""Synthetic, value-free evidence from the immutable capture only."""

import json
from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest

from har2load import redirects
from har2load.domain import Capture, Har2LoadError
from har2load.importer import HarImporter

BASE = "https://example.invalid/sensitive/key/start?old=secret"
TARGET = "https://example.invalid/sensitive/key/next?token=private"


def entry(url: Any = BASE, method: Any = "POST", status: Any = 200, **fields: Any) -> Any:
    return {"request": {"method": method, "url": url}, "response": {"status": status, **fields}}


def capture(*entries: Any) -> Capture:
    return HarImporter().parse(json.dumps({"log": {"entries": entries}}).encode())


def rows(*entries: Any) -> Any:
    return redirects.redirect_inventory(capture(*entries))["redirects"]


def header(value: Any) -> dict[str, Any]:
    return {"name": "lOcAtIoN", "value": value}


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_nonadjacent_observation_preserves_both_methods_and_is_only_a_lead(status: int) -> None:
    origin = entry(status=status, headers=[header("\tnext?token=private#one ")],
                   redirectURL=TARGET + "#two")
    source = capture(entry(TARGET), origin, entry(), entry(TARGET + "#three", "GET"))
    before = deepcopy(source)
    result: Any = redirects.redirect_inventory(source)
    assert source == before
    assert result["basis"] == "later_source_index_and_http_target_equality_not_causality"
    row, = result["redirects"]
    assert (row["source_index"], row["status"], row["source_method"]) == (1, status, "POST")
    assert row["location_state"] == "agrees" and row["match_state"] == "one_observed"
    assert row["location_header_lead_only"] is True
    assert row["candidates"] == [{"source_index": 3, "method": "GET", "same_method": False}]
    assert all(secret not in json.dumps(result) for secret in ("example.invalid", "key/", "token=",
                                                                "secret", "private", "#one"))


@pytest.mark.parametrize("status", [200, 300, 304, 305, 306, 309, 302.0, "302", [], None])
def test_only_selected_integer_status_codes(status: Any) -> None:
    assert rows(entry(status=status, redirectURL=TARGET)) == []


@pytest.mark.parametrize(("fields", "state"), [
    ({}, "missing"), ({"redirectURL": ""}, "missing"),
    ({"headers": [header(TARGET)], "redirectURL": "/different"}, "conflict"),
    ({"headers": [header(TARGET), header(TARGET)], "redirectURL": TARGET}, "duplicate_location"),
    ({"headers": [header("")]}, "invalid"), ({"headers": [header(None)]}, "invalid"),
    ({"headers": None, "redirectURL": TARGET}, "invalid"),
    ({"headers": [{}], "redirectURL": TARGET}, "invalid"),
    ({"headers": [{"name": "Location ", "value": "/else"}], "redirectURL": TARGET}, "invalid"),
    ({"headers": [header(TARGET)], "redirectURL": None}, "invalid"),
])
def test_no_guessing_from_incomplete_or_conflicting_declarations(fields: Any, state: str) -> None:
    row, = rows(entry(status=302, **fields), entry(TARGET))
    assert row["location_state"] == state and row["match_state"] == "not_assessed"
    assert row["observed_count"] is None and not row["candidates"]


@pytest.mark.parametrize("value", ["not a url", "http:foo", "///x", "//h:99999", "javascript:x",
                                   "/a\\b", "%zz", "/a\nb", "https://[::1]junk/x", "/${token}"])
def test_unsupported_or_malformed_reference_never_matches(value: str) -> None:
    row, = rows(entry(status=303, redirectURL=value))
    assert row["location_state"] == "invalid" and row["match_state"] == "not_assessed"


@pytest.mark.parametrize(("reference", "expected"), [
    ("?x=%2F+x", "/dir//a/start?x=%2F+x"), ("?", "/dir//a/start?"),
    ("#fragment", "/dir//a/start?private"), ("../next//id", "/dir//next//id"),
    ("/x/../y", "/y"), ("//new.invalid/x", "https://new.invalid/x"),
])
def test_reference_resolution_preserves_significant_delimiters(
    reference: str, expected: str,
) -> None:
    host = "https://example.invalid"
    url = expected if expected.startswith("https:") else host + expected
    row, = rows(entry(host + "/dir//a/start?private", status=302, redirectURL=reference),
                entry(url))
    assert row["location_state"] == "redirect_url" and row["match_state"] == "one_observed"
    assert row["location_header_lead_only"] is False


def test_no_earlier_or_self_match_and_later_unknowns_are_disclosed() -> None:
    row, = rows(entry(), entry(status=308, headers=[header(BASE)], redirectURL=""), entry(None))
    assert row["location_state"] == "location_header" and row["match_state"] == "none_observed"
    assert row["observed_count"] == 0 and row["later_unindexed_requests"] == 1


def test_ambiguity_retains_exact_count_but_bounds_examples_and_omits_custom_method() -> None:
    entries = [entry(TARGET, "secretMethod")] * 40
    row, = rows(entry(method="secretMethod", status=307, redirectURL=TARGET), *entries)
    assert row["observed_count"] == 40 and row["match_state"] == "ambiguous"
    assert 0 < len(row["candidates"]) < 40 and row["source_method"] == "other"
    assert "secretMethod" not in str(row)
    assert all(candidate["same_method"] for candidate in row["candidates"])


def test_eligibility_uses_source_indices_even_if_supplied_tuple_order_is_different() -> None:
    source = capture(entry(TARGET), entry(status=302, redirectURL=TARGET),
                     entry(TARGET), entry(TARGET))
    result: Any = redirects.redirect_inventory(replace(source, exchanges=source.exchanges[::-1]))
    row, = result["redirects"]
    assert [c["source_index"] for c in row["candidates"]] == [2, 3]


def test_exact_url_spelling_method_evidence_and_unrelated_opaque_headers() -> None:
    target = "/%2f?x=a+b&y=2"
    host = "https://example.invalid"
    row, = rows(entry(status=302, headers=[{"name": "Other", "value": []}, header(target)]),
                entry(host + "/%2F?x=a+b&y=2"), entry(host + "/%2f?y=2&x=a%20b"),
                entry(host + target, "secret\nmethod"))
    assert row["candidates"] == [{"source_index": 3, "method": "unknown", "same_method": None}]
    assert "secret" not in str(row)


def test_host_case_does_not_break_nonadjacent_match_or_erase_path_case() -> None:
    row, = rows(entry("https://Example.INVALID/start", status=303, headers=[header("/Finish")],
                      redirectURL="https://example.invalid/Finish"),
                entry("https://EXAMPLE.INVALID/finish"), entry("https://EXAMPLE.INVALID/Finish"))
    assert row["location_state"] == "agrees" and row["match_state"] == "one_observed"
    assert [c["source_index"] for c in row["candidates"]] == [2]


def test_missing_base_never_invents_an_origin_for_relative_references() -> None:
    relative, absolute = rows(entry(None, status=301, redirectURL="/next"),
                              entry(None, status=301, redirectURL=TARGET), entry(TARGET))
    assert relative["location_state"] == "invalid" and relative["match_state"] == "not_assessed"
    assert absolute["match_state"] == "one_observed"


def test_many_to_many_counts_are_exact_without_expanding_all_pairs() -> None:
    size = 1024
    result: Any = redirects.redirect_inventory(capture(*[entry(status=302, redirectURL=BASE)]*size))
    cap = result["limits"]["examples_per_redirect"]
    for i, row in enumerate(result["redirects"]):
        assert row["observed_count"] == size - i - 1
        assert len(row["candidates"]) == min(cap, size - i - 1)


@pytest.mark.parametrize("limit", ["_MAX_EXCHANGES", "_MAX_HEADER_ROWS", "_MAX_CHARS",
                                    "_MAX_URI_LENGTH"])
def test_budgets_fail_without_partial_negative_evidence(limit: str, monkeypatch: Any) -> None:
    monkeypatch.setattr(redirects, limit, 0)
    with pytest.raises(Har2LoadError) as caught:
        rows(entry(status=302, headers=[header("secret")]))
    assert caught.value.code == "REDIRECT_INVENTORY_LIMIT" and caught.value.exit_code == 3
    assert "secret" not in str(caught.value)
