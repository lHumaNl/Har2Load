"""Synthetic, offline checks of the typed selector and its rendered grammar."""

from decimal import Decimal

import pytest

from har2load.domain import Har2LoadError, JSONValue
from har2load.jmespath_selector import (
    DIALECT,
    MAX_CONDITIONS,
    MAX_MATCHES,
    MAX_PATH_LENGTH,
    MAX_PROJECT_FIELDS,
    Row,
    expression,
    matches,
    validate,
)
from har2load.values import MAX_JSON_DEPTH, parse_json_text

_AVAILABLE: Row = {"field": "available", "op": "==", "value": True}
_OPEN: Row = {"field": "closed", "op": "!=", "value": True}
_PROJECT: Row = {"roomId": "id", "booked": False, "visible": True}


def _selector(path: str = "$", **options: JSONValue) -> Row:
    return {"dialect": DIALECT, "path": path, **options}


def test_maximum_after_filter_uses_whole_response() -> None:
    obj = parse_json_text('{"content": ['
                          '{"available": false, "seats": 99, "id": "unavailable"},'
                          '{"available": true, "seats": 2, "id": "small"},'
                          '{"available": true, "seats": 10, "id": "large"}]}')
    selector = _selector("$.content", where=[_AVAILABLE], max_by="seats", field="id")
    validate(selector)
    assert DIALECT == "jmespath_v1"
    assert expression(selector) == "max_by(content[?available == `true`], &seats).id"
    assert matches(obj, selector) == ["large"]


def test_minimum_with_whole_variable_and_projection() -> None:
    obj = parse_json_text('[{"seats": -1.5, "id": "x"}, {"seats": -2, "id": "y"}]')
    selector = _selector(variable_id="RoomList", min_by="seats", document=True, project=_PROJECT)
    assert expression(selector) == (
        "min_by(@, &seats).{roomId: id, booked: `false`, visible: `true`}")
    assert matches(obj, selector) == [{"roomId": "y", "booked": False, "visible": True}]


def test_single_object_projection_cannot_expand_siblings() -> None:
    selector = _selector("$[0].rooms[1]", variable_id="rooms", document=True, project=_PROJECT)
    obj = parse_json_text('[{"rooms": [{"id":"a"}, {"id":"b", "seats":2}]}]')
    assert expression(selector) == "[0].rooms[1].{roomId: id, booked: `false`, visible: `true`}"
    assert matches(obj, selector) == [{"roomId": "b", "booked": False, "visible": True}]


def test_array_filter_retains_order_and_duplicate_rows() -> None:
    selector = _selector(where=[_AVAILABLE, _OPEN], field="id")
    one: Row = {"id": "b", "available": True, "closed": False}
    rows: list[JSONValue] = [one, {**one, "closed": True}, {**one, "id": "a"}, one]
    assert expression(selector) == "@[?available == `true` && closed != `true`].id"
    assert matches(rows, selector) == ["b", "a", "b"]


def test_filter_projects_objects_not_a_single_wrapped_array() -> None:
    selector = _selector("$.rooms", where=[_OPEN], project={"key": "id"}, document=True)
    obj = parse_json_text('{"rooms": [{"id":"a", "closed":false}, {"closed":true},'
                          '{"id":"c", "closed":false}]}')
    assert expression(selector) == "rooms[?closed != `true`].{key: id}"
    assert matches(obj, selector) == [{"key": "a"}, {"key": "c"}]


def test_expand_only_the_final_array_once() -> None:
    assert expression(_selector()) == "@"
    assert matches({"ids": ["a", "b"]}, _selector(field="ids")) == ["a", "b"]
    assert matches([["a"], ["b"]], _selector(document=True)) == [["a"], ["b"]]
    rows: list[JSONValue] = [{"closed": False, "ids": ["a", "b"]}]
    assert matches(rows, _selector(where=[_OPEN], field="ids", document=True)) == [["a", "b"]]
    assert matches([{"seats": 2, "ids": ["a", "b"]}],
                   _selector(max_by="seats", field="ids")) == ["a", "b"]


def test_boolean_false_is_not_null_or_a_field_reference() -> None:
    selector = _selector(where=[{"field": "closed", "op": "==", "value": False}], field="id")
    assert expression(selector) == "@[?closed == `false`].id"
    assert matches([{"closed": False, "id": False}], selector)[0] is False


def test_no_matches_for_empty_candidates() -> None:
    assert matches([], _selector(min_by="seats")) == []
    assert matches([{"closed": True}], _selector(where=[_OPEN], field="id")) == []
    assert matches([{"closed": True}], _selector(where=[_OPEN], max_by="seats")) == []


@pytest.mark.parametrize("extra", [
    {"dialect": "json_chain_v1"}, {"expression": "@"}, {"path": None}, {"path": ""},
    {"path": "$..x"}, {"path": "$.*"}, {"path": "$[01]"}, {"path": "$[1234567890]"},
    {"path": "$[-1]"}, {"path": '$["x"]'}, {"path": "$.x[?a]"}, {"path": "$.x | y"},
    {"path": "$.x\n"}, {"path": "$.a" + ".a" * MAX_JSON_DEPTH},
    {"path": "$." + "a" * (MAX_PATH_LENGTH - 1)}, {"variable_id": "${x}"},
    {"variable_id": "a" * 65}, {"variable_id": None}, {"field": "id.sub"}, {"field": ""},
    {"field": []}, {"max_by": "x)"}, {"min_by": None}, {"max_by": "x", "min_by": "y"},
    {"document": 1}, {"document": False}, {"project": _PROJECT},
    {"document": True, "field": "id", "project": _PROJECT},
    {"document": True, "project": {}}, {"document": True, "project": []},
    {"document": True, "project": {"x": 1}}, {"document": True, "project": {"x": "${id}"}},
    {"document": True, "project": {"x: y": "id"}},
    {"document": True, "project": {f"k{i}": True for i in range(MAX_PROJECT_FIELDS + 1)}},
    {"where": []}, {"where": None}, {"where": [_OPEN] * (MAX_CONDITIONS + 1)},
    {"where": [False]}, {"where": [{**_OPEN, "variable_id": "x"}]},
    {"where": [{**_OPEN, "field": "a || b"}]}, {"where": [{**_OPEN, "op": ">"}]},
    {"where": [{**_OPEN, "value": 1}]}, {"where": [{**_OPEN, "value": "true"}]},
    {"where": [{"field": "closed", "op": "==", "variable_id": "closed"}]},
])
def test_invalid_selectors_fail_on_every_entry_point(extra: Row) -> None:
    selector = {**_selector(), **extra}
    for operation in (validate, expression, lambda s: matches([], s)):
        with pytest.raises(Har2LoadError) as error:
            operation(selector)
        assert error.value.code == "PARAMETER_INVALID"


def test_missing_required_keys_and_boundary_lengths() -> None:
    incomplete: list[Row] = [{"dialect": DIALECT}, {"path": "$"}]
    for selector in incomplete:
        with pytest.raises(Har2LoadError):
            validate(selector)
    validate(_selector("$." + "x" * (MAX_PATH_LENGTH - 2)))
    validate(_selector("$" + ".a" * MAX_JSON_DEPTH, variable_id="a" * 64))
    validate(_selector("$[999999999]", where=[_OPEN] * MAX_CONDITIONS, document=True,
                       project={f"k{i}": True for i in range(MAX_PROJECT_FIELDS)}))


@pytest.mark.parametrize(("obj", "selector"), [
    ({}, _selector("$.missing")), ([], _selector("$[0]")),
    ([{}], _selector(where=[_OPEN])), ([{}], _selector(max_by="seats")),
    ([{"closed": False, "id": "a"}, {"closed": False}], _selector(where=[_OPEN], field="id")),
    ({}, _selector(project=_PROJECT, document=True)),
])
def test_missing_is_not_null_or_a_silently_dropped_row(obj: JSONValue, selector: Row) -> None:
    with pytest.raises(Har2LoadError) as error:
        matches(obj, selector)
    assert error.value.code == "EXTRACTION_MISSING"


@pytest.mark.parametrize(("obj", "selector"), [
    (None, _selector()), ([None], _selector()), ({"id": None}, _selector(field="id")),
    ({"id": None}, _selector(project=_PROJECT, document=True)),
    ([{"id": "a"}], _selector(project=_PROJECT, document=True)),
    ([{"id": "a"}], _selector(field="id")), ({"closed": False}, _selector(where=[_OPEN])),
    ([{"closed": 0}], _selector(where=[_OPEN])), ([{"closed": None}], _selector(where=[_OPEN])),
    ([{"closed": False, "id": None}], _selector(where=[_OPEN], field="id")),
    ([{"available": False, "closed": "false"}], _selector(where=[_AVAILABLE, _OPEN])),
    ([{"seats": 2}, {"seats": 2.0}], _selector(max_by="seats")),
    ([{"seats": 2**53}, {"seats": 2**53 + 1}], _selector(max_by="seats")),
    ([{"seats": Decimal("1e400")}], _selector(min_by="seats")),
])
def test_ambiguous_evidence_is_invalid(obj: JSONValue, selector: Row) -> None:
    with pytest.raises(Har2LoadError) as error:
        matches(obj, selector)
    assert error.value.code == "PARAMETER_INVALID"


@pytest.mark.parametrize("score", [
    True, None, "99", [], {}, float("inf"), float("nan"), Decimal("NaN"),
])
def test_ranking_checks_every_candidate(score: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as error:
        matches([{"seats": 99}, {"seats": score}], _selector(max_by="seats"))
    assert error.value.code == "PARAMETER_INVALID"


def test_array_limit_applies_before_filtering_and_final_expansion() -> None:
    rows: list[JSONValue] = [{"closed": True}] * MAX_MATCHES
    assert matches(rows, _selector(where=[_OPEN])) == []
    rows.append({"closed": False})
    for selector in (_selector(), _selector(where=[_OPEN]), _selector(min_by="seats")):
        with pytest.raises(Har2LoadError) as error:
            matches(rows, selector)
        assert error.value.code == "JSON_LIMIT_EXCEEDED"
