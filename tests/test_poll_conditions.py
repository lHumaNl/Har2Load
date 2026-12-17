"""Synthetic evidence and structural native output; no JMeter or script execution."""

import re
from decimal import Decimal

import pytest

from har2load.domain import Har2LoadError, JSONValue
from har2load.poll_conditions import (
    MAX_CHOICES,
    MAX_LITERAL_LENGTH,
    MAX_PATH_LENGTH,
    MAX_SAFE_INTEGER,
    matches,
    native,
    validate,
)
from har2load.values import MAX_JSON_DEPTH, MAX_TEXT_BYTES

type Row = dict[str, JSONValue]


def _json(op: str, operand: JSONValue, path: str = "$") -> Row:
    return {"source": "response_json", "path": path, "operator": op, "value": operand}


def _presence(op: str, path: str = "$") -> Row:
    return {"source": "response_json", "path": path, "operator": op}


def _code(op: str, operand: JSONValue) -> Row:
    return {"source": "response_code", "operator": op, "value": operand}


def _text(operand: JSONValue) -> Row:
    return {"source": "response_text", "operator": "contains", "value": operand}


@pytest.mark.parametrize(("op", "value", "body", "expected"), [
    ("equals", True, "true", True), ("equals", True, "1", False),
    ("equals", 1, "true", False), ("equals", 1, '"1"', False),
    ("equals", "true", "true", False), ("equals", False, "0", False),
    ("equals", "", '""', True), ("equals", -4, "-4.0", True),
    ("not_equals", False, "0", True), ("not_equals", 1, "1", False),
    ("not_equals", "queued", '"finished"', True), ("not_equals", "a", "[]", False),
    ("not_equals", 1, "{}", False), ("not_equals", None, "[]", True),
    ("in", ["done", 1, False], "true", False), ("in", ["done", 1, False], "0", False),
    ("in", ["done", 1, False], '"done"', True), ("in", ["done", 1, False], "1", True),
    ("in", ["done", 1, False], "false", True), ("in", ["done", 1, False], '"1"', False),
    ("gt", 0, "true", False), ("gte", 1, '"2"', False),
    ("lt", 1, "false", False), ("lte", 1, "[]", False),
    ("length_gt", 0, "[]", False), ("length_gt", 0, "[null]", True),
    ("length_gt", 1, "[1]", False), ("length_gt", 1, "[1,2]", True),
    ("length_gt", 0, '"abc"', False), ("length_gt", 0, '{"x":1}', False),
])
def test_json_types_do_not_coerce(op: str, value: JSONValue, body: str, expected: bool) -> None:
    assert matches(_json(op, value), status=202, text=body) is expected


@pytest.mark.parametrize(("op", "symbol", "results"), [
    ("lt", "<", [True, False, False]), ("lte", "<=", [True, True, False]),
    ("gt", ">", [False, False, True]), ("gte", ">=", [False, True, True]),
])
def test_ordering(op: str, symbol: str, results: list[bool]) -> None:
    condition = _json(op, -1, "$.job._i2")
    bodies = ['{"job":{"_i2":-2}}', '{"job":{"_i2":-1}}', '{"job":{"_i2":0}}']
    assert [matches(condition, status=200, text=body) for body in bodies] == results
    assert native(condition) == ("jmespath", f"type(job._i2) == 'number' && job._i2 {symbol} `-1`")


@pytest.mark.parametrize("op", ["exists", "not_null"])
def test_presence_is_not_truthiness(op: str) -> None:
    condition = _presence(op)
    for body in ("false", "0", '""', "[]", "{}"):
        assert matches(condition, status=200, text=body) is True
    assert native(condition) == ("jmespath", "@ != `null`")


@pytest.mark.parametrize(("path", "body"), [
    ("$", "null"), ("$.job.state", "null"), ("$.job.state", "{}"),
    ("$.job.state", '{"job":false}'), ("$.job.state", '{"job":{"state":null}}'),
])
def test_missing_or_null_requires_explicit_equals_null(path: str, body: str) -> None:
    assert matches(_json("equals", None, path), status=200, text=body) is True
    for op in ("exists", "not_null"):
        assert matches(_presence(op, path), status=200, text=body) is False
    cases: list[tuple[str, JSONValue]] = [
        ("equals", False), ("not_equals", None), ("not_equals", "queued"),
        ("in", [False, 1]), ("length_gt", 0), ("gt", 0), ("lte", 0),
    ]
    for op, value in cases:
        assert matches(_json(op, value, path), status=200, text=body) is False


@pytest.mark.parametrize(("condition", "expression"), [
    (_json("equals", None), "@ == `null`"),
    (_json("not_equals", None), "@ != `null`"),
    (_json("equals", True), "@ == `true`"),
    (_json("equals", "true"), '@ == `"true"`'),
    (_json("equals", "l'été", "$.result"), "result == `\"l'été\"`"),
    (_json("in", [1, False, "ok"]), '@ == `1` || @ == `false` || @ == `"ok"`'),
    (_json("not_equals", "busy", "$.job.state"),
     "job.state != `null` && type(job.state) != 'object' && type(job.state) != 'array'"
     ' && job.state != `"busy"`'),
    (_json("length_gt", 0), "type(@) == 'array' && length(@) > `0`"),
])
def test_boolean_expression(condition: Row, expression: str) -> None:
    assert native(condition) == ("jmespath", expression)


@pytest.mark.parametrize(("condition", "success"), [
    (_code("equals", 200), {200}), (_code("in", [200, 202]), {200, 202}),
    (_code("not_equals", 202), set(range(100, 600)) - {202}),
])
def test_status_is_a_whole_code_and_does_not_read_text(condition: Row, success: set[int]) -> None:
    target, pattern = native(condition)
    assert target == "code"
    for status in range(100, 600):
        assert matches(condition, status=status, text=None) is (status in success)
        assert bool(re.search(pattern, str(status))) is (status in success)
    for malformed in ("", "1200", "2020", "000", "600", "Error 200", "200 OK"):
        assert not re.search(pattern, malformed)


@pytest.mark.parametrize("needle", [
    "done.", "a+b?", "(?i)^a.*$", "[ok]{2}|failed", r"\d+\1", r"\E.*\Q", "$5", "✓ ready",
])
def test_text_is_literal_in_both_paths(needle: str) -> None:
    condition = _text(needle)
    target, pattern = native(condition)
    assert target == "text"
    for text in ("", "done!", "A", "aaab", "failed", "12", "✓ READY", f"prefix\n{needle}\nend"):
        assert matches(condition, status=200, text=text) is (needle in text)
        assert bool(re.search(pattern, text)) is (needle in text)


@pytest.mark.parametrize("value", [
    None, 1, [], {}, {"source": "response_json"}, _presence("equals"),
    {**_json("equals", 1), "source": []}, {**_json("equals", 1), "operator": {}},
    {**_json("equals", 1), "source": "request_json"}, {**_json("equals", 1), "path": None},
    {**_json("equals", 1), "expression": "@"}, {**_text("x"), "path": "$"},
    {**_code("equals", 200), "path": "$"}, {"source": "response_json", "operator": "exists"},
    _json("exists", None), _json("not_null", False), _json("contains", "x"),
    _json("equals", []), _json("equals", {}), _json("not_equals", 1.0),
    _json("gte", Decimal(1)), _json("gt", True), _json("lt", "1"), _json("lte", None),
    _json("length_gt", False), _json("length_gt", -1), _json("gt", MAX_SAFE_INTEGER + 1),
    _json("equals", -MAX_SAFE_INTEGER - 1), _json("in", [MAX_SAFE_INTEGER + 1]),
    _json("in", []), _json("in", "x"), _json("in", [None]), _json("in", [["ok"]]),
    _json("in", [1] * (MAX_CHOICES + 1)), _json("in", [True, "${private}"]),
    _json("equals", "` || `true"), _json("equals", '"'), _json("equals", "\\"),
    _code("equals", 99), _code("equals", 600), _code("equals", "200"), _code("equals", 200.0),
    _code("gt", 200), _code("in", 200), _code("in", [200, True]), _code("not_equals", [202]),
    _text(None), _text(""), _text(False), _text("${__eval(private)}"), _text("\n"),
    _text("\ud800"), _text("x" * (MAX_LITERAL_LENGTH + 1)),
    *[_presence("exists", path) for path in (
        "", "@", "$.", "$..a", "$.*", "$[0]", "$.a[0]", "$.0a", "$.x\n", "$.x || @", "$.${x}",
        "$.x()", "$." + "a" * 65, "$" + ".a" * (MAX_JSON_DEPTH + 1), "$" + ".abc" * 64,
    )],
])
def test_all_entry_points_reject_malformed_conditions(value: JSONValue) -> None:
    for operation in (validate, native, lambda v: matches(v, status=200, text=None)):
        with pytest.raises(Har2LoadError) as error:
            operation(value)
        assert error.value.code == "POLLING_CONDITION_INVALID"
        assert error.value.exit_code == 3
        assert "private" not in str(error.value)


def test_inclusive_limits() -> None:
    path = "$" + ".abc" * 63 + ".ab"
    assert len(path) == MAX_PATH_LENGTH
    validate(_json("in", ["x" * MAX_LITERAL_LENGTH] * MAX_CHOICES, path))
    validate(_presence("exists", "$" + ".x" * MAX_JSON_DEPTH))
    validate(_presence("exists", "$." + "x" * 64))
    for number in (-MAX_SAFE_INTEGER, MAX_SAFE_INTEGER):
        assert matches(_json("equals", number), status=200, text=str(number))
    assert matches(_text("x" * MAX_LITERAL_LENGTH), status=200, text="x" * MAX_TEXT_BYTES)


@pytest.mark.parametrize("status", [0, 99, 600, True])
def test_invalid_status_is_not_a_negative_match(status: int) -> None:
    with pytest.raises(Har2LoadError) as error:
        matches(_code("not_equals", 202), status=status, text=None)
    assert error.value.code == "POLLING_EVIDENCE"


@pytest.mark.parametrize("body", [
    None, "", "private", '{"a":1,"a":2}', '"\\ud800"', "NaN", "1.5", "1e999999999",
    str(MAX_SAFE_INTEGER + 1), str(-MAX_SAFE_INTEGER - 1),
    "[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1),
])
def test_invalid_json_or_numeric_evidence_is_not_pending(body: str | None) -> None:
    with pytest.raises(Har2LoadError) as error:
        matches(_json("gt", 1), status=200, text=body)
    assert error.value.code == "POLLING_EVIDENCE"
    assert "private" not in str(error.value)


@pytest.mark.parametrize("body", [None, "\ud800", "é" * (MAX_TEXT_BYTES // 2 + 1)])
def test_unusable_body_for_either_source(body: str | None) -> None:
    for condition in (_text("x"), _presence("exists")):
        with pytest.raises(Har2LoadError) as error:
            matches(condition, status=200, text=body)
        assert error.value.code == "POLLING_EVIDENCE"
