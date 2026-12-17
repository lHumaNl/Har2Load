"""Closed polling predicates shared by recorded evidence and native rendering.

Missing fields (including traversal through a non-object) behave like JSON null:
only explicit ``equals null`` matches them. Presence does not test truthiness.
Numeric operands are safe integers; never round recorded numbers to fit.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from har2load.domain import Har2LoadError, JSONValue
from har2load.values import MAX_JSON_DEPTH, check_text, parse_json_text

type _Scalar = str | int | bool | None
MAX_PATH_LENGTH = 256
MAX_LITERAL_LENGTH = 256
MAX_CHOICES = 16
MAX_SAFE_INTEGER = (1 << 53) - 1
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_PRESENCE = ("exists", "not_null")
_EQUALITY = ("equals", "not_equals", "in")
_ORDER = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_OPERATORS = {
    "response_json": (*_PRESENCE, *_EQUALITY, *_ORDER, "length_gt"),
    "response_code": _EQUALITY,
    "response_text": ("contains",),
}


@dataclass(frozen=True)
class _Condition:
    source: str
    operator: str
    path: tuple[str, ...]
    operands: tuple[_Scalar, ...]

    @property
    def tests_presence(self) -> bool:
        return self.operator in _PRESENCE or self.operands == (None,)


def _invalid() -> Har2LoadError:
    return Har2LoadError("POLLING_CONDITION_INVALID", "Invalid typed polling condition.", 3)


def _evidence() -> Har2LoadError:
    return Har2LoadError("POLLING_EVIDENCE", "Unusable recorded polling response.", 3)


def _path(value: JSONValue) -> tuple[str, ...]:
    if value == "$":
        return ()
    if not isinstance(value, str) or len(value) > MAX_PATH_LENGTH or not value.startswith("$."):
        raise _invalid()
    fields = tuple(value[2:].split("."))
    if len(fields) > MAX_JSON_DEPTH or not all(_FIELD.fullmatch(field) for field in fields):
        raise _invalid()
    return fields


def _status(value: JSONValue) -> int | None:
    return value if type(value) is int and 100 <= value <= 599 else None


def _string(value: JSONValue, *, text: bool) -> str:
    if (not isinstance(value, str) or len(value) > MAX_LITERAL_LENGTH
            or not value.isprintable() or "${" in value):
        raise _invalid()
    # Keep JMESPath JSON literals free of delimiters and escape sequences.
    if (text and not value) or (not text and any(c in value for c in '`"\\')):
        raise _invalid()
    return value


def _operand(source: str, op: str, value: JSONValue) -> _Scalar:
    if source == "response_text":
        return _string(value, text=True)
    if source == "response_code":
        status = _status(value)
        if status is None:
            raise _invalid()
        return status
    if type(value) is int and -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
        if op != "length_gt" or value >= 0:
            return value
    if op in _EQUALITY:
        if isinstance(value, bool) or (value is None and op != "in"):
            return value
        return _string(value, text=False)
    raise _invalid()


def _operands(source: str, op: str, value: JSONValue) -> tuple[_Scalar, ...]:
    if op in _PRESENCE:
        return ()
    if op != "in":
        return (_operand(source, op, value),)
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_CHOICES:
        raise _invalid()
    return tuple(_operand(source, op, v) for v in value)


def _parse(value: JSONValue) -> _Condition:
    if not isinstance(value, dict):
        raise _invalid()
    source, op = value.get("source"), value.get("operator")
    if (not isinstance(source, str) or not isinstance(op, str)
            or op not in _OPERATORS.get(source, ())):
        raise _invalid()
    fields = {"source", "operator"}
    if source == "response_json":
        fields.add("path")
    if op not in _PRESENCE:
        fields.add("value")
    if value.keys() != fields:
        raise _invalid()
    path = _path(value["path"]) if "path" in fields else ()
    return _Condition(source, op, path, _operands(source, op, value.get("value")))


def validate(value: JSONValue) -> None:
    """Validate the exact source-specific schema without consulting a response."""
    _parse(value)


def _selected(text: str, path: tuple[str, ...]) -> JSONValue:
    try:
        actual = parse_json_text(text)
    except Har2LoadError:
        raise _evidence() from None
    for field in path:
        actual = actual.get(field) if isinstance(actual, dict) else None
    return actual


def _equal(plan: _Condition, actual: JSONValue) -> bool:
    if isinstance(actual, (dict, list)):
        return False
    # In Python True == 1, unlike a typed JSON comparison.
    found = any(type(actual) is type(v) and actual == v for v in plan.operands)
    return not found if plan.operator == "not_equals" else found


def _test_json(plan: _Condition, actual: JSONValue) -> bool:
    op = plan.operator
    if plan.tests_presence:
        return actual is None if op == "equals" else actual is not None
    if actual is None:
        return False
    expected = plan.operands[0]
    if op == "length_gt":
        return isinstance(actual, list) and isinstance(expected, int) and len(actual) > expected
    if isinstance(actual, Decimal):
        if actual.copy_abs() > MAX_SAFE_INTEGER or actual != actual.to_integral_value():
            raise _evidence()
        actual = int(actual)
    if op in _EQUALITY:
        return _equal(plan, actual)
    if type(actual) is not int or type(expected) is not int:
        return False
    return {"gt": actual > expected, "gte": actual >= expected,
            "lt": actual < expected, "lte": actual <= expected}[op]


def matches(value: JSONValue, *, status: int, text: str | None) -> bool:
    """Evaluate only the selected evidence; a status predicate needs no body."""
    plan = _parse(value)
    if plan.source == "response_code":
        if _status(status) is None:
            raise _evidence()
        return _equal(plan, status)
    if not isinstance(text, str):
        raise _evidence()
    if plan.source == "response_json":
        return _test_json(plan, _selected(text, plan.path))
    try:
        check_text(text)
    except Har2LoadError:
        raise _evidence() from None
    needle = plan.operands[0]
    return isinstance(needle, str) and needle in text


def _literal(value: _Scalar) -> str:
    return "`" + json.dumps(value, ensure_ascii=False) + "`"


def _expression(plan: _Condition) -> str:
    path = ".".join(plan.path) or "@"
    op = plan.operator
    if plan.tests_presence:
        comparison = "==" if op == "equals" else "!="
        return f"{path} {comparison} `null`"
    if op in ("equals", "in"):
        return " || ".join(f"{path} == {_literal(v)}" for v in plan.operands)
    literal = _literal(plan.operands[0])
    if op == "not_equals":
        return (f"{path} != `null` && type({path}) != 'object' && type({path}) != 'array'"
                f" && {path} != {literal}")
    if op == "length_gt":
        return f"type({path}) == 'array' && length({path}) > {literal}"
    return f"type({path}) == 'number' && {path} {_ORDER[op]} {literal}"


def _code_pattern(plan: _Condition) -> str:
    choices = "|".join(str(v) for v in plan.operands)
    if plan.operator == "not_equals":
        return rf"^(?!{choices}$)[1-5][0-9]{{2}}$"
    return f"^(?:{choices})$"


def _text_pattern(text: str) -> str:
    # Avoid backslash-dollar and doubled backslashes in a JMeter property.
    escapes = {c: "\\" + c for c in ".^*+?{}[]|()"}
    escapes.update({"$": r"\x24", "\\": r"\x5c"})
    return "".join(escapes.get(c, c) for c in text)


def native(value: JSONValue) -> tuple[str, str]:
    """Return a boolean expression or a search pattern, never a caller expression."""
    plan = _parse(value)
    if plan.source == "response_json":
        return "jmespath", _expression(plan)
    if plan.source == "response_code":
        return "code", _code_pattern(plan)
    return "text", _text_pattern(str(plan.operands[0]))
