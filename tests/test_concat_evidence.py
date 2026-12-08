"""Recorded checks bound the complete ID list without publishing its contents."""

import json
from typing import cast

import pytest

from har2load.domain import Body, Capture, Exchange, Har2LoadError, JSONValue
from har2load.extraction import MAX_MATCHES
from har2load.jsonpath_filter import CANDIDATES_DIALECT, FILTER_DIALECT, MAX_FILTER_VISITS
from har2load.parameters import ParameterModel
from har2load.runtime_types import MAX_RUNTIME_VALUE_BYTES
from tests.test_parameters import extractor, grouping, model, validate, variable

type _Row = dict[str, JSONValue]
_FILTER = "$.rows[?(@.kind == 'enabled')].id"


def _concat(path: str = "$[*]", **changes: JSONValue) -> _Row:
    record = extractor(cardinality="all_concat", on_failure="native_concat",
                       selector={"dialect": CANDIDATES_DIALECT, "expression": path})
    return {**record, **changes}


def _owner(key: str = "e", **changes: JSONValue) -> _Row:
    record = variable(name="ids_ALL", source={"kind": "extracted", "extractor_id": key},
                      initialize={"event": "after_response", "exchange_id": "ex_a"})
    return {**record, **changes}


def _row(text: str | None, path: str = "$[*]", *, view: str = "available",
         owned: bool = True) -> _Row:
    response = Body("present", text=text, view_status=view)
    capture = Capture("cap", "digest", b"", (Exchange("ex_a", 0, {}, response_body=response),
                                             Exchange("ex_b", 1, {})))
    params = model(("extractor", _concat(path)), *([("variable", _owner())] if owned else []))
    ParameterModel.validate(params, capture, grouping())
    row, = ParameterModel.checks(params, capture)
    return cast(_Row, row)


def _verify(row: _Row, status: str, count: int) -> None:
    assert row["status"] == status and row["match_count"] == count
    assert row["selection_policy"] == "all_concat" and row["value_selected"] is False
    assert row["value"] is None and row["failure_marker"] is None
    assert row["verification"] == "recorded_response_only"


@pytest.mark.parametrize(("path", "count"), [("$.rows[*].id", 4), (_FILTER, 3)])
@pytest.mark.parametrize("owned", [True, False])
def test_complete_pool_counts_duplicates_and_never_publishes_values(
    path: str, count: int, owned: bool,
) -> None:
    text = json.dumps({"rows": [{"kind": "enabled", "id": "private-" + char}
                              for char in ("z", "a", "z")] + [{"kind": "off", "id": "private-b"}]})
    row = _row(text, path, owned=owned)
    _verify(row, "matched", count)
    assert "private-" not in json.dumps(row)


@pytest.mark.parametrize(("text", "status", "count"), [
    ("[]", "missing", 0), ('["x", ""]', "empty", 2), ('["x", "a,b"]', "invalid", 2),
    (r'["x","a\\b"]', "invalid", 2), (r'["x","a\"b"]', "invalid", 2),
    (r'["x","a\tb"]', "invalid", 2), (r'["x","\u001f"]', "invalid", 2),
    ('["x","a\x7fb"]', "invalid", 0), (r'["x","\ud800"]', "invalid", 0),
    ("[1,null]", "type_mismatch", 2), ("[false,true]", "type_mismatch", 2),
    ('[1,"1"]', "type_mismatch", 2), ("[1,[1]]", "type_mismatch", 2),
    ("[1,{}]", "type_mismatch", 2), ("[-0,0]", "matched", 2),
    ("[-9007199254740991,9007199254740991]", "matched", 2),
    ("[-9007199254740992]", "invalid", 1), ("[0,9007199254740992]", "invalid", 2),
    ("[0,1.0,2]", "type_mismatch", 3), ("[1,3e0]", "type_mismatch", 2),
    ("[1,2.1e1]", "type_mismatch", 2), ("[1,0e90000]", "type_mismatch", 2),
    ("[1,1.5]", "type_mismatch", 2), ("[1,NaN]", "invalid", 0),
    ('["a", "b", "c,"]', "invalid", 3), ('["a",1,"a"]', "type_mismatch", 3),
])
def test_validates_every_member_without_coercions(text: str, status: str, count: int) -> None:
    _verify(_row(text), status, count)


def test_total_byte_limit_counts_utf8_and_implicit_commas() -> None:
    suffix = "é" * ((MAX_RUNTIME_VALUE_BYTES - 2) // 2)
    _verify(_row(json.dumps(["a", suffix])), "matched", 2)
    _verify(_row(json.dumps(["aa", suffix])), "limit_exceeded", 2)


@pytest.mark.parametrize(("text", "path", "status"), [
    ('[{"id":"a"},{}]', "$[*].id", "missing"),
    ('[{"id":"a"},null]', "$[*].id", "invalid"),
    ('{"a":"id"}', "$[*]", "invalid"),
    ('{"rows":[{"kind":"enabled","id":"a"},{"kind":7,"id":1}]}', _FILTER, "invalid"),
    ('{"rows":[{"kind":"enabled","id":"a"},{"kind":"ena\x7fbled","id":1}]}', _FILTER, "invalid"),
    ('{"rows":[{"kind":"off","id":7}]}', _FILTER, "missing"),
    ('[{"id":1,"id":2}]', "$[*].id", "invalid"),
])
def test_no_partial_success_after_late_matcher_or_parser_failure(
    text: str, path: str, status: str,
) -> None:
    _verify(_row(text, path), status, 0)


def test_pool_count_and_visit_budgets_are_not_truncated_success() -> None:
    _verify(_row(json.dumps([1] * MAX_MATCHES)), "matched", MAX_MATCHES)
    _verify(_row(json.dumps([1] * (MAX_MATCHES + 2))), "limit_exceeded", MAX_MATCHES + 1)
    rows = [{"kind": "enabled", "id": 7}] + [{"kind": "off"}] * MAX_FILTER_VISITS
    _verify(_row(json.dumps({"rows": rows}), _FILTER), "limit_exceeded", 0)


@pytest.mark.parametrize(("view", "status"), [("invalid", "invalid"),
                                              ("limit_exceeded", "limit_exceeded"),
                                              ("available", "unavailable")])
def test_missing_body_preserves_concat_policy(view: str, status: str) -> None:
    _verify(_row(None, view=view), status, 0)


@pytest.mark.parametrize("updates", [
    {"allow_empty": True}, {"occurrence": 1}, {"on_failure": "mark_error_and_continue"},
    {"area": "response_headers"}, {"selector": {"dialect": FILTER_DIALECT, "expression": _FILTER}},
    {"selector": {"dialect": "json_path_subset_v1", "expression": "$.x"}},
    {"cardinality": "random_one"}, {"cardinality": "exactly_one"},
    {"cardinality": "occurrence", "occurrence": 1},
])
def test_exclusive_area_dialect_and_failure_contract(updates: _Row) -> None:
    with pytest.raises(Har2LoadError):
        model(("extractor", _concat(**updates)))


@pytest.mark.parametrize("updates", [{}, {"cardinality": "occurrence", "occurrence": 1}])
def test_native_concat_failure_is_not_an_option_for_scalar_paths(updates: _Row) -> None:
    with pytest.raises(Har2LoadError):
        model(("extractor", extractor(on_failure="native_concat", **updates)))


@pytest.mark.parametrize("updates", [{"name": "_ALL"}, {"name": "ids"}, {"name": "ids_all"},
                                     {"value_type": "integer"}, {"value_type": "number"}])
def test_invalid_owned_export_is_a_model_error(updates: _Row) -> None:
    with pytest.raises(Har2LoadError):
        validate(model(("variable", _owner(**updates)), ("extractor", _concat())))


def test_separate_named_exports_require_separate_extractors() -> None:
    records = (("variable", _owner()), ("extractor", _concat()))
    with pytest.raises(Har2LoadError):
        validate(model(*records, ("variable", _owner(id="v2", name="more_ALL"))))
    validate(model(*records, ("variable", _owner("e2", id="v2", name="more_ALL")),
                   ("extractor", _concat(id="e2"))))
