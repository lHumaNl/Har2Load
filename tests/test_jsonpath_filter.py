"""Synthetic, offline contract checks for explicit human-authored equality paths."""

import json

import pytest

from har2load.domain import Body, Exchange, Har2LoadError, JSONValue
from har2load.extraction import ExtractionResult, ExtractorChecker, validate_selector
from har2load.jsonpath_filter import FILTER_DIALECT, MAX_FILTER_VISITS, is_native_filter

BOOK_PATH = "$.store.book[?(@.category == 'fiction')].id"
ROOT_FILTER = "$[?(@.k=='x')]"


def _selector(expression: str) -> dict[str, JSONValue]:
    return {"dialect": FILTER_DIALECT, "expression": expression}


def _check(text: str, expression: str = BOOK_PATH, **updates: JSONValue) -> ExtractionResult:
    extractor: dict[str, JSONValue] = {
        "area": "response_body", "selector": _selector(expression), "cardinality": "exactly_one",
        "on_failure": "mark_error_and_continue", "allow_empty": False,
    }
    extractor.update(updates)
    exchange = Exchange("ex_a", 0, {}, response_body=Body(
        "present", text=text, view_status="available",
    ))
    return ExtractorChecker.check(extractor, exchange)


@pytest.mark.parametrize("expression", [
    BOOK_PATH, ROOT_FILTER, "$._Books[0][?(@.K1   ==   '')]", "$[999999999]" + ROOT_FILTER[1:],
    "$[?(@.x=='café 2.0_v-1')].nested[?(@.y == '区')][0]", "$[?(@.address=='Example, 2')]",
    "$[?(@.x=='" + "a" * 64 + "')]",
    ROOT_FILTER + ".a" * 63, ROOT_FILTER + "." + "a" * (255 - len(ROOT_FILTER)),
])
def test_accepted_grammar(expression: str) -> None:
    assert is_native_filter(expression)
    validate_selector("response_body", _selector(expression))


@pytest.mark.parametrize("expression", [
    "", "$", "$.simple[0]", " " + ROOT_FILTER, ROOT_FILTER + " ", ROOT_FILTER + ";$.secret",
    "$..items" + ROOT_FILTER[1:], "$.*" + ROOT_FILTER[1:], ROOT_FILTER + "[0:2]",
    ROOT_FILTER + "[0,1]", ROOT_FILTER + "[-1]", ROOT_FILTER + "[01]", ROOT_FILTER + "[+1]",
    ROOT_FILTER + "[1000000000]", ROOT_FILTER + ".size()", ROOT_FILTER + "['field']",
    ROOT_FILTER + ".名", "$[?(@.名 == 'x')]", "$[?(@.k.a == 'x')]", "$[?(@.k != 'x')]",
    "$[?(@.k =~ /x/)]", "$[?(@.k == 'x' || @.j == 'y')]", "$[?(@.k)]",
    "$[?(@.k == 1)]", "$[?(@.k == true)]", "$[?(@.k == null)]", '$[?(@.k == "x")]',
    "$[?(@.k == ${v})]", "$[?(@.k == 'a;b')]", "$[?(@.k == '${v}')]",
    "$[?(@.k == '${__f()}')]", r"$[?(@.k=='a\'b')]", r"$[?(@.k=='a\\b')]",
    """$[?(@.k=='a"b')]""", "$[?(@.k\t== 'x')]", "$[?(@.k=='x\ny')]",
    "$[?(@.k=='\x00')]", "$[?(@.k=='\x7f')]", "$[?(@.k=='\u0085')]", "$[?(@.k=='\ud800')]",
    "$[?(@.k=='\u202e')]", "$[?(@.k=='\u00a0')]", "$[?(@.k=='" + "x" * 65 + "')]",
    ROOT_FILTER + ".a" * 64, ROOT_FILTER + "." + "a" * (256 - len(ROOT_FILTER)),
])
def test_rejected_grammar(expression: str) -> None:
    assert not is_native_filter(expression)
    with pytest.raises(Har2LoadError) as error:
        validate_selector("response_body", _selector(expression))
    assert error.value.code == "PARAMETER_INVALID"


@pytest.mark.parametrize(("area", "selector"), [
    ("response_body", {"dialect": "json_path_subset_v1", "expression": BOOK_PATH}),
    ("response_body", {"dialect": FILTER_DIALECT, "expression": "$.x"}),
    ("response_body", {**_selector(BOOK_PATH), "extra": None}),
    ("response_body", {"dialect": FILTER_DIALECT, "expression": None}),
    *[(area, _selector(BOOK_PATH)) for area in ("response_headers", "request_body",
                                                "response_cookies", "sub_sample")],
])
def test_explicit_dialect_and_response_body_only(area: str, selector: JSONValue) -> None:
    with pytest.raises(Har2LoadError):
        validate_selector(area, selector)


def test_example_matches_only_exact_string_and_existing_leaf() -> None:
    data = {"store": {"book": [None, [], {"category": ["fiction"], "id": "wrong"},
                               {"category": "fiction"}, {"category": "FICTION", "id": "wrong"},
                               {"category": "fiction", "id": None}]}}
    assert _check(json.dumps(data)) == ExtractionResult("matched", None, 1)


@pytest.mark.parametrize(("options", "expected"), [
    ({}, ExtractionResult("multiple", None, 3)),
    ({"cardinality": "occurrence", "occurrence": 1}, ExtractionResult("empty", None, 3)),
    ({"cardinality": "occurrence", "occurrence": 1, "allow_empty": True},
     ExtractionResult("matched", "", 3)),
    ({"cardinality": "occurrence", "occurrence": 2}, ExtractionResult("matched", "second", 3)),
    ({"cardinality": "occurrence", "occurrence": 3}, ExtractionResult("matched", "third", 3)),
    ({"cardinality": "occurrence", "occurrence": 4}, ExtractionResult("missing", None, 3)),
])
def test_nested_filter_order_and_cardinality(options: dict[str, JSONValue],
                                             expected: ExtractionResult) -> None:
    path = ROOT_FILTER + ".rows[?(@.name == 'café')].ids[0]"
    groups = [
        {"k": "x", "rows": [{"name": "café", "ids": [""]}, {"name": "café", "ids": ["second"]}]},
        {"k": "y", "rows": [{"name": "café", "ids": ["not included"]}]},
        {"k": "x", "rows": [{"name": "café", "ids": []}, {"name": "café", "ids": ["third"]}]},
    ]
    assert _check(json.dumps(groups), path, **options) == expected


@pytest.mark.parametrize("text", [
    "null", "0", "[]", '{"k":"7"}', '[{"k":7},{"k":true},{}]', '[{"k":"7","id":9}]',
])
def test_missing_including_wrong_types(text: str) -> None:
    assert _check(text, "$[?(@.k=='7')].value") == ExtractionResult("missing")


def test_nonstring_predicate_value_is_not_coerced() -> None:
    assert _check('[{"k":7,"id":1},{"k":"7","id":2}]', "$[?(@.k=='7')].id") == (
        ExtractionResult("matched", 2, 1)
    )


def test_rejects_invalid_recorded_json_and_selector() -> None:
    assert _check('[{"k":"x","k":"x"}]', ROOT_FILTER) == ExtractionResult("invalid")
    assert _check("[]", ROOT_FILTER + ";$.id") == ExtractionResult("invalid")


@pytest.mark.parametrize(("size", "status", "count"), [
    (1000, "matched", 1000), (1001, "limit_exceeded", 1001), (2000, "limit_exceeded", 1001),
])
def test_final_match_limit_even_for_first_occurrence(size: int, status: str, count: int) -> None:
    text = json.dumps([{"k": "x"}] * size)
    result = _check(text, ROOT_FILTER + ".k", cardinality="occurrence", occurrence=1)
    assert result == ExtractionResult(status, "x" if status == "matched" else None, count)


def test_wide_intermediate_arrays_are_not_final_matches() -> None:
    rows = [{"k": "x"}] * 1200 + [{"k": "x", "id": 1}]
    assert _check(json.dumps(rows), ROOT_FILTER + ".id") == ExtractionResult("matched", 1, 1)


def test_budget_is_global_across_nested_arrays_and_discards_partial_output() -> None:
    groups = [{"k": "x", "rows": [{"k": "x"}]}]
    groups.extend({"k": "x", "rows": [None] * 100} for _ in range(MAX_FILTER_VISITS // 100))
    path = ROOT_FILTER + ".rows" + ROOT_FILTER[1:]
    assert _check(json.dumps(groups), path, cardinality="occurrence", occurrence=1) == (
        ExtractionResult("limit_exceeded")
    )


def test_budget_includes_every_nonmatching_row() -> None:
    for size, status in [(MAX_FILTER_VISITS - 1, "missing"), (MAX_FILTER_VISITS, "limit_exceeded")]:
        assert _check(json.dumps([None] * size), ROOT_FILTER) == ExtractionResult(status)
