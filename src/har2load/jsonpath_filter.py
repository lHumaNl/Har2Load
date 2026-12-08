"""Restricted human-authored selection paths; never interpret scripts or interpolate text.

After ``$``, accept dot fields, canonical 1–9 digit unsigned indices, and at
least one ``[?(@.field == 'literal')]``. Fields are ASCII identifiers; only
ASCII spaces around ``==`` are optional. Literals use 0–64 Unicode alphanumeric
characters, underscores, ASCII spaces, commas, periods or hyphens, with no escaping.
The separate candidates dialect also permits array ``[*]`` in place of or in
addition to equality. Limit each expression to 256 characters and 64 steps.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum, auto

from har2load.domain import Har2LoadError, JSONValue

FILTER_DIALECT = "json_path_filter_v1"
CANDIDATES_DIALECT = "json_path_candidates_v1"
MAX_SELECTOR_LENGTH = 256
MAX_PATH_TOKENS = 64
MAX_FILTER_VISITS = 10_000
_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_STEP = re.compile(
    rf"\.(?P<field>{_NAME})|\[(?P<index>0|[1-9][0-9]{{0,8}})\]|"
    rf"\[\?\(@\.(?P<key>{_NAME}) *== *'(?P<literal>[\w ,.-]{{0,64}})'\)\]"
)
_CANDIDATE_STEP = re.compile(_STEP.pattern + r"|(?P<wildcard>\[\*\])")


@dataclass(frozen=True)
class _Equality:
    key: str
    literal: str


class _Selection(Enum):
    WILDCARD = auto()


type _Step = str | int | _Equality | _Selection


def _invalid() -> Har2LoadError:
    return Har2LoadError("PARAMETER_INVALID", "Invalid parameter declaration.", 3)


def _step(match: re.Match[str]) -> _Step:
    if match["field"] is not None:
        return match["field"]
    if match["index"] is not None:
        return int(match["index"])
    if match["key"] is not None:
        return _Equality(match["key"], match["literal"])
    return _Selection.WILDCARD


def _parse(expression: str, *, candidates: bool = False) -> tuple[_Step, ...]:
    if not isinstance(expression, str) or len(expression) > MAX_SELECTOR_LENGTH:
        raise _invalid()
    if not expression.startswith("$"):
        raise _invalid()
    steps: list[_Step] = []
    pattern = _CANDIDATE_STEP if candidates else _STEP
    position = 1
    while position < len(expression):
        match = pattern.match(expression, position)
        if match is None or len(steps) == MAX_PATH_TOKENS:
            raise _invalid()
        steps.append(_step(match))
        position = match.end()
    if not any(isinstance(step, (_Equality, _Selection)) for step in steps):
        raise _invalid()
    return tuple(steps)


def is_native_filter(expression: str) -> bool:
    """Return syntactic eligibility only; this does not assert native parity."""
    try:
        _parse(expression)
    except Har2LoadError:
        return False
    return True


def is_candidate_path(text: str) -> bool:
    """Return syntactic eligibility; data shape and scalar safety are separate checks."""
    try:
        _parse(text, candidates=True)
    except Har2LoadError:
        return False
    return True


@dataclass
class _Budget:
    strict_shapes: bool = False
    remaining: int = MAX_FILTER_VISITS

    def visit(self) -> None:
        if not self.remaining:
            raise Har2LoadError("JSON_LIMIT_EXCEEDED", "JSON resource limit exceeded.")
        self.remaining -= 1


def _matches(item: JSONValue, step: _Equality | _Selection, strict: bool) -> bool:
    if step is _Selection.WILDCARD:
        return True
    assert isinstance(step, _Equality)
    field = item.get(step.key) if isinstance(item, dict) else None
    if strict and not isinstance(field, str):
        raise _invalid()  # No evidence for predicate coercion or absent fields.
    return field == step.literal


def _children(value: JSONValue, step: _Step, budget: _Budget) -> Iterator[JSONValue]:
    if isinstance(step, str) and isinstance(value, dict):
        if step in value:
            yield value[step]
        elif budget.strict_shapes:
            raise Har2LoadError("EXTRACTION_MISSING", "Recorded path is missing.")
    elif isinstance(step, int) and isinstance(value, list):
        if step < len(value):
            yield value[step]
        elif budget.strict_shapes:
            raise Har2LoadError("EXTRACTION_MISSING", "Recorded path is missing.")
    elif isinstance(step, (_Equality, _Selection)) and isinstance(value, list):
        for item in value:
            budget.visit()  # Nonmatches, even in separate nested arrays, consume budget.
            if _matches(item, step, budget.strict_shapes):
                yield item
    elif budget.strict_shapes:
        raise _invalid()  # Do not silently drop malformed branches or expand object wildcards.


def _walk(value: JSONValue, steps: tuple[_Step, ...], index: int,
          budget: _Budget) -> Iterator[JSONValue]:
    if index == len(steps):
        yield value
        return
    budget.visit()
    for child in _children(value, steps[index], budget):
        yield from _walk(child, steps, index + 1, budget)


def iter_filter_matches(value: JSONValue, expression: str) -> Iterator[JSONValue]:
    """Walk in array order with O(path depth) auxiliary space and one shared visit budget."""
    return _walk(value, _parse(expression), 0, _Budget())


def iter_candidate_matches(value: JSONValue, expression: str) -> Iterator[JSONValue]:
    """Visit array selections with no coercions or skipped malformed branches."""
    return _walk(value, _parse(expression, candidates=True), 0, _Budget(strict_shapes=True))
