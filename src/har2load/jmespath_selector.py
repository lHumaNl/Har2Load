"""A closed subset of JMESPath for offline evidence and native expression rendering.

The caller supplies one whole parsed JSON value and owns source selection, export
types, byte limits and cardinality. Only the final array contributes multiple matches.
"""

import math
import re
from dataclasses import dataclass
from decimal import Decimal

from har2load.domain import Har2LoadError, JSONValue
from har2load.values import MAX_JSON_DEPTH, matches_type

type Row = dict[str, JSONValue]
type _Path = tuple[str | int, ...]
type _Projection = tuple[tuple[str, str | bool], ...]

DIALECT = "jmespath_v1"
MAX_MATCHES = 1000
MAX_PATH_LENGTH = 256
MAX_CONDITIONS = 4
MAX_PROJECT_FIELDS = 16
_KEYS = frozenset({"dialect", "path", "variable_id", "where", "max_by", "min_by",
                   "field", "project", "document"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_STEP = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(0|[1-9][0-9]{0,8})\]")


@dataclass(frozen=True)
class _Condition:
    field: str
    op: str
    value: bool


@dataclass(frozen=True)
class _Selector:
    path: _Path
    where: tuple[_Condition, ...]
    rank: tuple[str, str] | None
    field: str | None
    project: _Projection


def _invalid() -> Har2LoadError:
    return Har2LoadError("PARAMETER_INVALID", "Invalid typed JMESPath selection.", 3)


def _name(value: JSONValue) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise _invalid()
    return value


def _path(value: JSONValue) -> _Path:
    if not isinstance(value, str) or len(value) > MAX_PATH_LENGTH or not value.startswith("$"):
        raise _invalid()
    steps: list[str | int] = []
    position = 1
    while position < len(value):
        step = _STEP.match(value, position)
        if not step or len(steps) == MAX_JSON_DEPTH:
            raise _invalid()
        steps.append(step[1] if step[1] is not None else int(step[2]))
        position = step.end()
    return tuple(steps)


def _condition(item: JSONValue) -> _Condition:
    if not isinstance(item, dict) or item.keys() != {"field", "op", "value"}:
        raise _invalid()
    op, value = item["op"], item["value"]
    if not isinstance(op, str) or op not in ("==", "!=") or not isinstance(value, bool):
        raise _invalid()
    return _Condition(_name(item["field"]), op, value)


def _conditions(value: JSONValue) -> tuple[_Condition, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_CONDITIONS:
        raise _invalid()
    return tuple(_condition(item) for item in value)


def _projection(value: JSONValue) -> _Projection:
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_PROJECT_FIELDS:
        raise _invalid()
    return tuple((_name(key), src if isinstance(src, bool) else _name(src))
                 for key, src in value.items())


def _validate_options(selector: Row) -> None:
    if not isinstance(selector, dict) or not selector.keys() <= _KEYS:
        raise _invalid()
    if selector.get("dialect") != DIALECT or selector.get("document", True) is not True:
        raise _invalid()
    if "variable_id" in selector:
        _name(selector["variable_id"])
    if "project" in selector and ("field" in selector or "document" not in selector):
        raise _invalid()


def _rank(selector: Row) -> tuple[str, str] | None:
    if "max_by" in selector and "min_by" in selector:
        raise _invalid()
    for key in ("max_by", "min_by"):
        if key in selector:
            return key, _name(selector[key])
    return None


def _parse(selector: Row) -> _Selector:
    _validate_options(selector)
    return _Selector(
        path=_path(selector.get("path")),
        where=_conditions(selector["where"]) if "where" in selector else (),
        rank=_rank(selector),
        field=_name(selector["field"]) if "field" in selector else None,
        project=_projection(selector["project"]) if "project" in selector else (),
    )


def validate(selector: Row) -> None:
    """Reject arbitrary expressions, dynamic operands and unknown options."""
    _parse(selector)


def _operand(value: str | bool) -> str:
    if isinstance(value, str):
        return value
    return "`true`" if value else "`false`"


def expression(selector: Row) -> str:
    """Render only validated tokens; variable_id belongs to the caller's source scope."""
    plan = _parse(selector)
    path = "".join(f".{step}" if isinstance(step, str) else f"[{step}]" for step in plan.path)
    result = path.removeprefix(".") or "@"
    if plan.where:
        terms = (f"{c.field} {c.op} {_operand(c.value)}" for c in plan.where)
        result += "[?" + " && ".join(terms) + "]"
    if plan.rank:
        function, key = plan.rank
        result = f"{function}({result}, &{key})"
    if plan.field:
        result += "." + plan.field
    if plan.project:
        fields = (f"{key}: {_operand(source)}" for key, source in plan.project)
        result += ".{" + ", ".join(fields) + "}"
    return result


def _child(value: JSONValue, step: str | int) -> JSONValue:
    if isinstance(step, str) and isinstance(value, dict):
        if step in value:
            return value[step]
    elif isinstance(step, int) and isinstance(value, list):
        if step < len(value):
            return value[step]
    else:
        raise _invalid()
    raise Har2LoadError("EXTRACTION_MISSING", "Missing JMESPath field or index.", 3)


def _array(value: JSONValue) -> list[JSONValue]:
    if not isinstance(value, list):
        raise _invalid()
    if len(value) > MAX_MATCHES:
        raise Har2LoadError("JSON_LIMIT_EXCEEDED", "Too many JMESPath rows.", 3)
    return value


def _eligible(row: JSONValue, conditions: tuple[_Condition, ...]) -> bool:
    # Check every operand, including those hidden by short-circuit evaluation.
    accepted = True
    for condition in conditions:
        actual = _child(row, condition.field)
        if not isinstance(actual, bool):
            raise _invalid()
        if (actual == condition.value) != (condition.op == "=="):
            accepted = False
    return accepted


def _winner(rows: list[JSONValue], rank: tuple[str, str]) -> JSONValue:
    function, field = rank
    scores: list[Decimal] = []
    for row in rows:
        score = _child(row, field)
        if not isinstance(score, (int, float, Decimal)) or not matches_type(score, "number"):
            raise _invalid()
        scores.append(Decimal(score))
    best = max(scores) if function == "max_by" else min(scores)
    # Do not promise a unique winner if the recorded scores collapse to a tie
    # at binary64 precision, or overflow a native floating-point representation.
    native_scores = [float(score) for score in scores]
    if not all(map(math.isfinite, native_scores)) or native_scores.count(float(best)) != 1:
        raise _invalid()
    return rows[scores.index(best)]


def _non_null(value: JSONValue) -> JSONValue:
    # A null projection can disappear in JMESPath and change match cardinality.
    if value is None:
        raise _invalid()
    return value


def _output(value: JSONValue, plan: _Selector) -> JSONValue:
    if plan.field:
        return _child(value, plan.field)
    if not plan.project:
        return value
    if not isinstance(value, dict):
        raise _invalid()
    return {key: source if isinstance(source, bool) else _non_null(_child(value, source))
            for key, source in plan.project}


def matches(obj: JSONValue, selector: Row) -> list[JSONValue]:
    """Check all visited rows, preserving order and duplicates without drawing a sample."""
    plan = _parse(selector)
    for step in plan.path:
        obj = _child(obj, step)
    if plan.where or plan.rank:
        rows = [row for row in _array(obj) if _eligible(row, plan.where)]
        if not rows:
            return []
        if not plan.rank:
            return [_non_null(_output(row, plan)) for row in rows]
        obj = _winner(rows, plan.rank)
    result = _output(obj, plan)
    if isinstance(result, list):
        return [_non_null(item) for item in _array(result)]
    return [_non_null(result)]
