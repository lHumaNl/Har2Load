"""Synthetic, offline checks: prove a population is eligible without taking a sample."""

import json
from typing import cast
from unittest.mock import patch

import pytest

from har2load.domain import Body, Capture, Exchange, Har2LoadError, JSONValue
from har2load.extraction import MAX_MATCHES, ExtractorChecker
from har2load.jsonpath_filter import (
    CANDIDATES_DIALECT,
    FILTER_DIALECT,
    MAX_FILTER_VISITS,
    is_candidate_path,
    is_native_filter,
)
from har2load.parameters import ParameterModel
from har2load.runtime_types import MAX_RUNTIME_VALUE_BYTES
from tests.test_parameters import extractor, grouping, model, variable

type _Row = dict[str, JSONValue]
WILDCARD = "$.content[*].id"
FILTER = "$.content[?(@.kind == 'chosen')].id"


def _extractor(path: str, **updates: JSONValue) -> _Row:
    definition = extractor(cardinality="random_one",
                           selector={"dialect": CANDIDATES_DIALECT, "expression": path})
    return {**definition, **updates}


def _owner(index: int, kind: str) -> _Row:
    return variable(id=f"v{index}", name=f"value{index}", value_type=kind,
                    source={"kind": "extracted", "extractor_id": "e"},
                    initialize={"event": "after_response", "exchange_id": "ex_a"})


def _evidence(text: str | None, *kinds: str, path: str = "$[*]", allow_empty: bool = False,
              view: str = "available") -> list[_Row]:
    exchange = Exchange("ex_a", 0, {}, response_body=Body("present", text=text, view_status=view))
    capture = Capture("cap", "digest", b"", (exchange, Exchange("ex_b", 1, {})))
    params = model(("extractor", _extractor(path, allow_empty=allow_empty)),
                   *(("variable", _owner(i, kind)) for i, kind in enumerate(kinds)))
    ParameterModel.validate(params, capture, grouping())
    return cast(list[_Row], ParameterModel.checks(params, capture))


def _verify(row: _Row, status: str, count: int) -> None:
    assert row["status"] == status
    assert row["match_count"] == count
    assert row["selection_policy"] == "random_one" and row["value_selected"] is False
    assert row["value"] is None and row["verification"] == "recorded_response_only"
    marker = None if row["check_kind"] == "extractor" or status == "matched" else (
        "ERROR_value" + str(row["variable_id"])[1:])
    assert row["failure_marker"] == marker


@pytest.mark.parametrize("path", [WILDCARD, FILTER, "$[*]", "$.a[0][*][?(@.tag=='')].id",
                                  "$[*][*][999999999]", "$[*]" + ".a" * 63,
                                  "$[*]." + "a" * 251])
def test_candidate_path_grammar(path: str) -> None:
    assert is_candidate_path(path)
    if "[*]" in path:
        assert not is_native_filter(path)


@pytest.mark.parametrize("path", ["$", "$.x[0]", "$.a.*", "$..a[*]", '$["a"][*]',
                                  "$[*].size()", "$[*][01]", "$[ * ]", "$[*][1:2]",
                                  "$[*][?(@.key == 1)]", "$[*][?(@.key == '${x}')]",
                                  "$[*]" + ".a" * 64, "$[*]." + "a" * 252])
def test_candidate_grammar_is_bounded_and_not_a_general_jsonpath(path: str) -> None:
    assert not is_candidate_path(path)
    with pytest.raises(Har2LoadError):
        model(("extractor", _extractor(path)))


@pytest.mark.parametrize("updates", [
    {"cardinality": "exactly_one"}, {"cardinality": "occurrence", "occurrence": 1},
    {"occurrence": 0}, {"occurrence": 1}, {"area": "response_headers"},
    {"area": "response_cookies"}, {"selector": {"dialect": FILTER_DIALECT, "expression": FILTER}},
    {"selector": {"dialect": "json_path_subset_v1", "expression": "$.x[0]"}},
    {"selector": {"dialect": "boundary_v1", "left": "<", "right": ">"}},
    {"selector": {"dialect": "name_v1", "name": "x"}, "area": "response_headers"},
])
def test_exclusive_area_dialect_and_cardinality(updates: _Row) -> None:
    definition = _extractor(WILDCARD, **updates)
    with pytest.raises(Har2LoadError):
        model(("extractor", definition))
    assert ExtractorChecker.check(definition, Exchange("ex_a", 0, {})).status == "invalid"


@pytest.mark.parametrize(("path", "count"), [(WILDCARD, 3), (FILTER, 2)])
def test_inspection_has_counts_but_no_candidate_data_or_draw(path: str, count: int) -> None:
    text = json.dumps({"content": [
        {"kind": "chosen", "id": "secret-first"}, {"kind": "other", "id": "secret-ignored"},
        {"kind": "chosen", "id": "secret-last"}]})
    with patch("random.choice", side_effect=AssertionError):
        rows = _evidence(text, "string", path=path)
        assert rows == _evidence(text, "string", path=path)
    _verify(rows[0], "matched", count)
    assert "secret-" not in json.dumps(rows)
    assert rows[0]["evidence"] == {"exchange_id": "ex_a", "area": "response_body",
                                   "selector": {"dialect": CANDIDATES_DIALECT, "expression": path}}


def test_sharing_one_extractor_checks_all_candidates_per_owner() -> None:
    rows = _evidence("[2,4,0.5]", "number", "integer", "string", "boolean", "null")
    for row, expected in zip(rows, ["matched", *["type_mismatch"] * 4], strict=True):
        _verify(row, expected, 3)


@pytest.mark.parametrize(("text", "kind", "status", "count"), [
    ('["a",42]', "string", "type_mismatch", 2), ('["1",2]', "number", "type_mismatch", 2),
    ("[1,null]", "integer", "type_mismatch", 2), ("[1,true]", "integer", "type_mismatch", 2),
    ("[true,false]", "boolean", "type_mismatch", 2), ("[null]", "null", "type_mismatch", 1),
    ("[[1,2]]", "integer", "type_mismatch", 1), ('[{}]', "string", "type_mismatch", 1),
    ('[""]', "string", "empty", 1), ("[]", "string", "missing", 0),
    ('["a","b","a"]', "string", "matched", 3), ('["a",""]', "string", "empty", 2),
    ("[-1,0,1.0,2e0]", "integer", "matched", 4), ("[1.5]", "integer", "type_mismatch", 1),
])
def test_population_status(text: str, kind: str, status: str, count: int) -> None:
    _verify(_evidence(text, kind)[0], status, count)


def test_allow_empty_and_unowned_checks() -> None:
    _verify(_evidence('["", "x"]', "string", allow_empty=True)[0], "matched", 2)
    _verify(_evidence('["x", 1]')[0], "type_mismatch", 2)
    _verify(_evidence('["x"]')[0], "matched", 1)


@pytest.mark.parametrize("unsafe", ['a"b', "c\\d", "\n", "\t", "\u0000", "\u001f"])
def test_late_candidate_requiring_escaping_invalidates_whole_set(unsafe: str) -> None:
    text = json.dumps(["first-private", unsafe, "last-private"])
    row = _evidence(text, "string")[0]
    _verify(row, "invalid", 3)
    assert "private" not in json.dumps(row)


def test_byte_limit_applies_to_multibyte_candidates_not_only_first_value() -> None:
    maximum = "é" * (MAX_RUNTIME_VALUE_BYTES // 2)
    _verify(_evidence(json.dumps(["a", maximum]), "string")[0], "matched", 2)
    _verify(_evidence(json.dumps(["a", maximum + "x"]), "string")[0], "limit_exceeded", 2)


@pytest.mark.parametrize(("token", "kind", "status"), [
    ("9007199254740991", "integer", "matched"), ("9007199254740992", "integer", "invalid"),
    ("-9007199254740993e0", "integer", "invalid"), ("1.234567890123456789", "number", "invalid"),
    ("1e9999", "number", "invalid"), ("1e-9999", "number", "invalid"),
    ("1e999999999", "integer", "limit_exceeded"), ("0e-999999999", "number", "limit_exceeded"),
    ("1" * (MAX_RUNTIME_VALUE_BYTES + 1), "number", "limit_exceeded"),
    ("0.1", "number", "invalid"), ("5e-324", "number", "invalid"),
    ("-998.875", "number", "matched"), ("12.3456789", "number", "invalid"),
])
def test_numeric_safety_without_exponent_expansion(token: str, kind: str, status: str) -> None:
    _verify(_evidence(f"[12,{token}]", kind)[0], status, 2)


@pytest.mark.parametrize(("text", "path", "status"), [
    ('{"key":["ok"]}', "$[*][0]", "invalid"),
    ('[["ok"],{"key":"unsafe"}]', "$[*][*]", "invalid"),
    ('[["ok"],null]', "$[*][*]", "invalid"),
    ('[{"id":"ok"},null]', "$[*].id", "invalid"),
    ('[{"id":"ok"},{}]', "$[*].id", "missing"),
    ('[["ok"],[]]', "$[*][0]", "missing"),
    ('{"kind":"chosen","id":"x"}', "$[?(@.kind=='chosen')].id", "invalid"),
])
def test_ambiguous_shape_never_drops_rows_to_certify_partial_success(
    text: str, path: str, status: str,
) -> None:
    _verify(_evidence(text, "string", path=path)[0], status, 0)


@pytest.mark.parametrize("row", [None, [], {"kind": None}, {}, {"kind": []}, {"kind": {}},
                                 {"kind": True}, {"kind": False}, {"kind": 7}, {"kind": 7.0}])
@pytest.mark.parametrize("literal", ["7", "true", "false"])
def test_predicate_never_silently_excludes_coercible_or_undefined_values(
    row: JSONValue, literal: str,
) -> None:
    data = [{"kind": literal, "id": "ok"}, row]
    _verify(_evidence(json.dumps(data), "string",
                      path=f"$[?(@.kind=='{literal}')].id")[0], "invalid", 0)


def test_nested_selection_traverses_only_matched_rows_and_counts_duplicates() -> None:
    data = [{"rows": [{"k": "a", "ids": [1, 1]}, {"k": "b", "ids": None}]},
            {"rows": [{"k": "a", "ids": [2]}]}]
    _verify(_evidence(json.dumps(data), "integer",
                      path="$[*].rows[?(@.k=='a')].ids[*]")[0], "matched", 3)


def test_zero_filter_matches_are_not_success_even_if_empty_strings_are_allowed() -> None:
    data = {"content": [{"kind": "other", "id": "ignored"}]}
    _verify(_evidence(json.dumps(data), "string", path=FILTER, allow_empty=True)[0], "missing", 0)


@pytest.mark.parametrize(("cardinality", "additional", "expected"), [
    ("exactly_one", {}, "multiple"), ("occurrence", {"occurrence": 2}, "matched"),
])
def test_legacy_filter_keeps_values_and_its_original_result_shape(
    cardinality: str, additional: _Row, expected: str,
) -> None:
    definition = extractor(selector={"dialect": FILTER_DIALECT, "expression": FILTER},
                           cardinality=cardinality, **additional)
    text = json.dumps({"content": [{"kind": "chosen", "id": 1}, {"kind": "chosen", "id": 2}]})
    exchange = Exchange("ex_a", 0, {}, response_body=Body("present", text=text,
                                                           view_status="available"))
    capture = Capture("cap", "digest", b"", (exchange,))
    row = cast(_Row, ParameterModel.checks(model(("extractor", definition)), capture)[0])
    assert row["status"] == expected and row["match_count"] == 2
    assert row["value"] == (2 if expected == "matched" else None)
    assert "selection_policy" not in row and "value_selected" not in row


def test_match_and_global_visit_budgets_are_independent() -> None:
    _verify(_evidence(json.dumps([0] * MAX_MATCHES), "integer")[0], "matched", MAX_MATCHES)
    _verify(_evidence(json.dumps([0] * (MAX_MATCHES + 3)), "integer")[0], "limit_exceeded",
            MAX_MATCHES + 1)
    groups = [[{"k": "x", "id": 0}], [{"k": "other"}] * MAX_FILTER_VISITS]
    _verify(_evidence(json.dumps(groups), "integer", path="$[*][?(@.k=='x')].id")[0],
            "limit_exceeded", 0)


@pytest.mark.parametrize(("text", "view", "status"), [
    (None, "available", "unavailable"), ("[1]", "nontext", "unavailable"),
    ("[1]", "invalid", "invalid"), ('[{"id":1,"id":2}]', "available", "invalid"),
    ('["\\ud800"]', "available", "invalid"), ("[NaN]", "available", "invalid"),
    ("[]", "limit_exceeded", "limit_exceeded"),
])
def test_failures_preserve_policy_without_a_value(
    text: str | None, view: str, status: str,
) -> None:
    _verify(_evidence(text, "string", view=view)[0], status, 0)
