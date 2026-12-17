"""Bounded captured-response checks, not native target or runtime execution."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import islice
from typing import ClassVar, cast

from har2load import jsonpath_filter
from har2load.domain import Exchange, Har2LoadError, JSONValue
from har2load.runtime_types import MAX_RUNTIME_VALUE_BYTES
from har2load.values import (
    MAX_TEXT_BYTES,
    JsonIntegerToken,
    check_text,
    matches_type,
    parse_json_text,
)

MAX_PATH_TOKENS = jsonpath_filter.MAX_PATH_TOKENS
MAX_SELECTOR_LENGTH = jsonpath_filter.MAX_SELECTOR_LENGTH
MAX_MATCHES = 1000
RANDOM_ONE = "random_one"
ALL_CONCAT = "all_concat"
# Consecutive integer range shared with binary64 numeric consumers.
_MAX_SAFE_INTEGER = (1 << 53) - 1
_CANDIDATE_TYPES = frozenset({"integer", "number", "string"})
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_INDEX = re.compile(r"(?:0|[1-9][0-9]*)\]")


@dataclass(frozen=True)
class ExtractionResult:
    status: str
    value: JSONValue = None
    match_count: int = 0
    selection_policy: ClassVar[str | None] = None
    value_selected: ClassVar[bool | None] = None

    def status_for_type(self, value_type: str) -> str:
        if self.status == "matched" and not matches_type(self.value, value_type):
            return "type_mismatch"
        return self.status


@dataclass(frozen=True)
class _CandidateResult(ExtractionResult):
    # Intersect type eligibility while walking, never retain a representative value.
    compatible_types: frozenset[str] = frozenset()
    selection_policy: ClassVar[str] = RANDOM_ONE
    value_selected: ClassVar[bool] = False

    def status_for_type(self, value_type: str) -> str:
        if self.status == "matched" and value_type not in self.compatible_types:
            return "type_mismatch"
        return self.status


@dataclass(frozen=True)
class _ConcatResult(_CandidateResult):
    compatible_types: frozenset[str] = frozenset({"string"})
    selection_policy: ClassVar[str] = ALL_CONCAT


def _require(condition: bool) -> None:
    if not condition:
        raise Har2LoadError("PARAMETER_INVALID", "Invalid parameter declaration.", 3)


def _text(value: JSONValue) -> str:
    _require(isinstance(value, str) and 0 < len(value) <= MAX_SELECTOR_LENGTH)
    result = cast(str, value)
    try:
        result.encode("utf-8")
    except UnicodeError:
        raise Har2LoadError("PARAMETER_INVALID", "Invalid parameter declaration.", 3) from None
    return result


def _bracket(expression: str, position: int) -> tuple[str | int, int]:
    position += 1
    if expression[position:position + 1] == '"':
        try:
            value, consumed = json.JSONDecoder().raw_decode(expression[position:])
            value.encode("utf-8")
        except (ValueError, UnicodeError):
            raise Har2LoadError("PARAMETER_INVALID", "Invalid parameter declaration.", 3) from None
        end = position + consumed
        _require(expression[end:end + 1] == "]")
        return cast(str, value), end + 1
    match = _INDEX.match(expression, position)
    _require(match is not None)
    assert match is not None
    return int(match.group()[:-1]), match.end()


def _path_token(expression: str, position: int) -> tuple[str | int, int]:
    if expression[position] == "[":
        return _bracket(expression, position)
    _require(expression[position] == ".")
    match = _FIELD.match(expression, position + 1)
    _require(match is not None)
    assert match is not None
    return match.group(), match.end()


def parse_json_path(expression: str) -> tuple[str | int, ...]:
    """Parse only root, ASCII dot names, canonical indices and JSON-quoted keys."""
    _text(expression)
    _require(expression.startswith("$"))
    tokens: list[str | int] = []
    position = 1
    while position < len(expression):
        token, position = _path_token(expression, position)
        tokens.append(token)
        _require(len(tokens) <= MAX_PATH_TOKENS)
    return tuple(tokens)


def _validate_selection_path(definition: dict[str, JSONValue]) -> None:
    _require(set(definition) == {"dialect", "expression"})
    eligible = (jsonpath_filter.is_native_filter
                if definition["dialect"] == jsonpath_filter.FILTER_DIALECT
                else jsonpath_filter.is_candidate_path)
    _require(eligible(_text(definition["expression"])))


def validate_selector(area: JSONValue, selector: JSONValue) -> None:
    from har2load import extractor_chain

    _require(isinstance(selector, dict))
    definition = cast(dict[str, JSONValue], selector)
    dialect = definition.get("dialect")
    if area in ("response_headers", "response_cookies"):
        _require(set(definition) == {"dialect", "name"} and dialect == "name_v1")
        _text(definition["name"])
    elif area == "response_body" and dialect in extractor_chain.DIALECTS:
        extractor_chain.validate(definition)
    elif area == "response_body" and dialect == "json_path_subset_v1":
        _require(set(definition) == {"dialect", "expression"})
        parse_json_path(_text(definition["expression"]))
    elif area == "response_body" and dialect in (
            jsonpath_filter.FILTER_DIALECT, jsonpath_filter.CANDIDATES_DIALECT):
        _validate_selection_path(definition)
    elif area == "response_body" and dialect == "boundary_v1":
        _require(set(definition) == {"dialect", "left", "right"})
        _text(definition["left"])
        _text(definition["right"])
    else:
        _require(False)


def validate_cardinality(extractor: dict[str, JSONValue]) -> None:
    from har2load import extractor_chain

    cardinality = extractor.get("cardinality")
    _require(cardinality in ("exactly_one", "occurrence", RANDOM_ONE, ALL_CONCAT))
    selector = extractor.get("selector")
    if isinstance(selector, dict) and selector.get("dialect") in extractor_chain.DIALECTS:
        _require(cardinality == "exactly_one" or (
            cardinality == RANDOM_ONE and selector.get("dialect") in (
                extractor_chain.JSON, extractor_chain.JMES)
            and "where" in selector and "max_by" not in selector and "min_by" not in selector))
        _require(extractor.get("allow_empty") is False and "occurrence" not in extractor
                 and extractor.get("on_failure") == "mark_error_and_continue")
        return
    candidate_path = isinstance(selector, dict) and (
        selector.get("dialect") == jsonpath_filter.CANDIDATES_DIALECT
    )
    _require(candidate_path == (cardinality in (RANDOM_ONE, ALL_CONCAT)))
    _require(type(extractor.get("allow_empty")) is bool)
    if cardinality == ALL_CONCAT:
        _require(extractor["allow_empty"] is False)
        _require(extractor.get("on_failure") == "native_concat")
    else:
        _require(extractor.get("on_failure") == "mark_error_and_continue")
    if cardinality == "occurrence":
        occurrence = extractor.get("occurrence")
        _require(type(occurrence) is int and occurrence > 0)
    else:
        _require("occurrence" not in extractor)


def _json_matches(text: str, selector: dict[str, JSONValue]) -> list[JSONValue]:
    value = parse_json_text(text)
    for token in parse_json_path(cast(str, selector["expression"])):
        if isinstance(token, str) and isinstance(value, dict) and token in value:
            value = value[token]
        elif isinstance(token, int) and isinstance(value, list) and token < len(value):
            value = value[token]
        else:
            return []
    return [value]


def _boundary_matches(text: str, selector: dict[str, JSONValue]) -> list[JSONValue]:
    left, right = cast(str, selector["left"]), cast(str, selector["right"])
    results: list[JSONValue] = []
    position = 0
    while len(results) <= MAX_MATCHES:
        start = text.find(left, position)
        if start < 0:
            break
        start += len(left)
        end = text.find(right, start)
        if end < 0:
            break
        results.append(text[start:end])
        position = end + len(right)
    return results


def _body_matches(exchange: Exchange, selector: dict[str, JSONValue]) -> list[JSONValue]:
    text = exchange.response_body.text
    assert text is not None
    check_text(text)
    if selector["dialect"] == "json_path_subset_v1":
        return _json_matches(text, selector)
    if selector["dialect"] == jsonpath_filter.FILTER_DIALECT:
        expression = cast(str, selector["expression"])
        matches = jsonpath_filter.iter_filter_matches(parse_json_text(text), expression)
        return list(islice(matches, MAX_MATCHES + 1))
    return _boundary_matches(text, selector)


def _response_items(exchange: Exchange, area: str) -> JSONValue:
    if not isinstance(exchange.raw, dict):
        raise Har2LoadError("EXTRACTION_INVALID", "Invalid recorded response.")
    if "response" not in exchange.raw:
        raise Har2LoadError("EXTRACTION_UNAVAILABLE", "Recorded response unavailable.")
    response = exchange.raw["response"]
    if not isinstance(response, dict):
        raise Har2LoadError("EXTRACTION_INVALID", "Invalid recorded response.")
    key = area.removeprefix("response_")
    if key not in response:
        raise Har2LoadError("EXTRACTION_UNAVAILABLE", "Recorded response unavailable.")
    return response[key]


def _item(item: JSONValue) -> tuple[str, str]:
    if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
            or not isinstance(item.get("value"), str)):
        raise Har2LoadError("EXTRACTION_INVALID", "Invalid recorded response.")
    return cast(str, item["name"]), cast(str, item["value"])


def _named_matches(exchange: Exchange, area: str, name: str) -> list[JSONValue]:
    items = _response_items(exchange, area)
    if not isinstance(items, list):
        raise Har2LoadError("EXTRACTION_INVALID", "Invalid recorded response.")
    results: list[JSONValue] = []
    size = 0
    for item in items:
        key, value = _item(item)
        # Empty records must consume budget too, bounding scans of malformed HAR arrays.
        size += max(1, check_text(key) + check_text(value))
        if size > MAX_TEXT_BYTES:
            raise Har2LoadError("JSON_LIMIT_EXCEEDED", "JSON resource limit exceeded.")
        equal = key.lower() == name.lower() if area == "response_headers" else key == name
        if equal:
            results.append(value)
            if len(results) > MAX_MATCHES:
                break
    return results


def _choose(extractor: dict[str, JSONValue], matches: list[JSONValue]) -> ExtractionResult:
    count = len(matches)
    if count > MAX_MATCHES:
        return ExtractionResult("limit_exceeded", match_count=count)
    occurrence = cast(int, extractor.get("occurrence", 1))
    if count < occurrence:
        return ExtractionResult("missing", match_count=count)
    if extractor["cardinality"] == "exactly_one" and count != 1:
        return ExtractionResult("multiple", match_count=count)
    value = matches[occurrence - 1]
    if value == "" and not extractor["allow_empty"]:
        return ExtractionResult("empty", match_count=count)
    return ExtractionResult("matched", value, count)


type _CandidateSafety = tuple[str, frozenset[str]]


def _numeric_types(value: Decimal) -> _CandidateSafety:
    # Do not expand an untrusted exponent to fixed-point text or an integer.
    if (len(str(value)) > MAX_RUNTIME_VALUE_BYTES
            or abs(int(value.as_tuple().exponent)) > MAX_RUNTIME_VALUE_BYTES):
        return "limit_exceeded", frozenset()
    if value == value.to_integral_value():
        if value.copy_abs() > _MAX_SAFE_INTEGER:
            return "invalid", frozenset()
        return "matched", frozenset({"integer", "number"})
    # Do not infer Java Double.toString from Python's shortest decimal. Accept a
    # small exact fixed-point subset: n/8, magnitude <= 999, at most six digits
    # in decimal. No rounding and no alternate shorter decimal at this magnitude.
    if value.copy_abs() <= 999:
        candidate = float(value)
        if (candidate * 8).is_integer() and Decimal.from_float(candidate) == value:
            return "matched", frozenset({"number"})
    return "invalid", frozenset()


def _string_status(value: str, size: int) -> str:
    if size > MAX_RUNTIME_VALUE_BYTES:
        return "limit_exceeded"
    if any(ch in '"\\' or ord(ch) < 32 for ch in value):
        return "invalid"
    return "matched"


def _candidate_types(value: JSONValue) -> _CandidateSafety:
    if isinstance(value, Decimal):
        return _numeric_types(value)
    if isinstance(value, str):
        status = _string_status(value, len(value.encode("utf-8")))
        return status, frozenset({"string"}) if status == "matched" else frozenset()
    return "type_mismatch", frozenset()


def _pool_status(statuses: set[str]) -> str:
    return next(s for s in ("limit_exceeded", "invalid", "missing", "type_mismatch",
                            "empty", "matched") if s in statuses)


def _candidate_check(matches: Iterator[JSONValue], allow_empty: bool) -> _CandidateResult:
    compatible = _CANDIDATE_TYPES
    statuses: set[str] = set()
    count = 0
    for count, value in enumerate(matches, start=1):
        if count > MAX_MATCHES:
            return _CandidateResult("limit_exceeded", match_count=count)
        status, types = _candidate_types(value)
        compatible &= types
        statuses.add("empty" if value == "" and not allow_empty else status)
    if not count:
        statuses.add("missing")
    elif not compatible:
        statuses.add("type_mismatch")
    return _CandidateResult(_pool_status(statuses), match_count=count, compatible_types=compatible)


def _concat_item(value: JSONValue) -> tuple[str, int]:
    if isinstance(value, str):
        size = len(value.encode("utf-8"))
        if not value:
            return "empty", 0
        if "," in value:
            return "invalid", size
        return _string_status(value, size), size
    if isinstance(value, JsonIntegerToken):
        if value.copy_abs() <= _MAX_SAFE_INTEGER:
            return "matched", len(str(value))
        return "invalid", 0
    return "type_mismatch", 0


def _concat_check(matches: Iterator[JSONValue]) -> _ConcatResult:
    # Measure each item and separator without assembling or retaining a list of IDs.
    statuses: set[str] = set()
    kind: type | None = None
    count = size = 0
    for count, value in enumerate(matches, start=1):
        if count > MAX_MATCHES:
            return _ConcatResult("limit_exceeded", match_count=count)
        if kind is not None and type(value) is not kind:
            statuses.add("type_mismatch")
        kind = type(value)
        status, item_size = _concat_item(value)
        size += item_size + (count > 1)
        statuses.add(status)
    if size > MAX_RUNTIME_VALUE_BYTES:
        statuses.add("limit_exceeded")
    return _ConcatResult(_pool_status(statuses or {"missing"}), match_count=count)


def _pool_check(text: str, extractor: dict[str, JSONValue], expression: str) -> ExtractionResult:
    # A literal DEL may be lost by the native parser, even in a predicate or key.
    if "\x7f" in text:
        return ExtractionResult("invalid")
    concat = extractor["cardinality"] == ALL_CONCAT
    value = parse_json_text(text, mark_integer_tokens=concat)
    matches = jsonpath_filter.iter_candidate_matches(value, expression)
    if concat:
        return _concat_check(matches)
    return _candidate_check(matches, cast(bool, extractor["allow_empty"]))


def _check(extractor: dict[str, JSONValue], exchange: Exchange) -> ExtractionResult:
    from har2load import extractor_chain

    validate_selector(extractor.get("area"), extractor.get("selector"))
    validate_cardinality(extractor)
    selector = cast(dict[str, JSONValue], extractor["selector"])
    if selector["dialect"] in extractor_chain.DIALECTS:
        return ExtractionResult("unavailable")  # Requires the complete parameter graph.
    area = cast(str, extractor["area"])
    if area != "response_body":
        return _choose(extractor, _named_matches(exchange, area, cast(str, selector["name"])))
    if exchange.response_body.view_status == "limit_exceeded":
        return ExtractionResult("limit_exceeded")
    if exchange.response_body.view_status == "invalid":
        return ExtractionResult("invalid")
    if exchange.response_body.view_status != "available" or exchange.response_body.text is None:
        return ExtractionResult("unavailable")
    if extractor["cardinality"] in (RANDOM_ONE, ALL_CONCAT):
        expression = cast(str, selector["expression"])
        return _pool_check(exchange.response_body.text, extractor, expression)
    return _choose(extractor, _body_matches(exchange, selector))


class ExtractorChecker:
    """Stateless checks of recorded evidence, without stale-value fallback."""

    @staticmethod
    def check(extractor: dict[str, JSONValue], exchange: Exchange) -> ExtractionResult:
        try:
            result = _check(extractor, exchange)
        except Har2LoadError as error:
            status = {"JSON_LIMIT_EXCEEDED": "limit_exceeded",
                      "EXTRACTION_MISSING": "missing",
                      "EXTRACTION_UNAVAILABLE": "unavailable"}.get(error.code, "invalid")
            result = ExtractionResult(status)
        if extractor.get("cardinality") == RANDOM_ONE and not isinstance(result, _CandidateResult):
            return _CandidateResult(result.status)
        if extractor.get("cardinality") == ALL_CONCAT and not isinstance(result, _ConcatResult):
            return _ConcatResult(result.status)
        return result
