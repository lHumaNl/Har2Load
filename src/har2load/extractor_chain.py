"""Restricted, typed dependencies between response extractors. Never draw a sample."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar, cast

from har2load import jmespath_selector, jsonpath_filter
from har2load.domain import Exchange, Har2LoadError, JSONValue
from har2load.extraction import (
    MAX_MATCHES,
    ExtractionResult,
    ExtractorChecker,
    _numeric_types,
    parse_json_path,
)
from har2load.runtime_types import MAX_RUNTIME_VALUE_BYTES
from har2load.serialization import canonical_bytes
from har2load.values import MAX_TEXT_BYTES, matches_type, parse_json_text

type Row = dict[str, JSONValue]
JSON = "json_chain_v1"
QUERY = "query_token_v1"
WORD = "first_word_v1"
JMES = jmespath_selector.DIALECT
DIALECTS = (JSON, QUERY, WORD, JMES)
_SCALARS = ("string", "boolean", "integer", "number")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_PATH = re.compile(r"\$(?:\.[A-Za-z_][A-Za-z0-9_]*|\[(?:0|[1-9][0-9]{0,8})\])*")
_TOKEN = re.compile(r"[a-zA-Z0-9._~-]+")
_ID = re.compile(r"[a-zA-Z0-9./_~-]{1,256}")
_LABEL = re.compile(r"[a-zA-Zа-яА-ЯёЁ0-9 ._~-]{1,128}")


def _require(ok: bool) -> None:
    if not ok:
        raise Har2LoadError("PARAMETER_INVALID", "Invalid native extractor chain.", 3)


def _name(value: JSONValue) -> str:
    _require(isinstance(value, str) and _NAME.fullmatch(value) is not None)
    return cast(str, value)


def _filters(selector: Row) -> list[Row]:
    return cast(list[Row], selector.get("where", []))


def validate(selector: Row) -> None:
    dialect = selector["dialect"]
    if dialect == JMES:
        jmespath_selector.validate(selector)
        return
    if dialect == QUERY:
        _require(set(selector) == {"dialect", "key", "variable_id"})
        _require(_name(selector["key"])[0].isalpha())
        _name(selector["variable_id"])
        return
    if dialect == WORD:
        _require(set(selector) == {"dialect", "min_length", "variable_id"})
        _name(selector["variable_id"])
        size = selector["min_length"]
        _require(type(size) is int and 1 <= size <= 64)
        return
    _require(dialect == JSON and set(selector) <= {
        "dialect", "path", "variable_id", "where", "take", "field", "document"})
    path = selector.get("path")
    _require(isinstance(path, str) and len(path) <= 256 and _PATH.fullmatch(path) is not None)
    parse_json_path(cast(str, path))
    if "variable_id" in selector:
        _name(selector["variable_id"])
    if "document" in selector:
        _require(selector["document"] is True)
    if "take" in selector:
        size = selector["take"]
        _require(type(size) is int and 1 <= size <= MAX_MATCHES and "where" in selector)
    if "field" in selector:
        _name(selector["field"])
        _require("where" in selector)
    if "where" in selector:
        conditions = selector["where"]
        _require(isinstance(conditions, list) and 1 <= len(conditions) <= 4)
        for item in _filters(selector):
            _require(isinstance(item, dict) and item.get("op") in ("==", "!="))
            _name(item.get("field"))
            if "variable_id" in item:
                keys = {"field", "op", "variable_id"}
                if item.get("operand") == "label_v1":
                    keys.add("operand")
                _require(set(item) == keys)
                _name(item["variable_id"])
            else:
                _require(set(item) == {"field", "op", "value"} and type(item["value"]) is bool)
    # A variable-scoped document and at most one comparison operand.
    _require(sum("variable_id" in item for item in _filters(selector)) <= 1)


def dependencies(selector: Row) -> list[str]:
    if selector["dialect"] not in DIALECTS:
        return []
    return [cast(str, item["variable_id"]) for item in [selector, *_filters(selector)]
            if "variable_id" in item]


def expression(selector: Row, names: dict[str, str]) -> str:
    if selector["dialect"] == JMES:
        return jmespath_selector.expression(selector)
    path = cast(str, selector["path"])
    if "take" in selector:
        path += f"[:{selector['take']}]"
    filters = []
    for item in _filters(selector):
        if "variable_id" in item:
            rhs = "'${" + names[cast(str, item["variable_id"])] + "}'"
        else:
            rhs = str(item["value"]).lower()
        filters.append(f"@.{item['field']} {item['op']} {rhs}")
    if filters:
        path += "[?(" + " && ".join(filters) + ")]"
    if "field" in selector:
        path += "." + cast(str, selector["field"])
    return path


def word_pattern(selector: Row) -> str:
    return "([A-Za-zА-Яа-яЁё]{" + str(selector["min_length"]) + ",})"


def ordered(extractors: dict[str, Row], variables: Iterable[Row],
            order: dict[str, int]) -> list[str]:
    """Topological order, independent of names, change operation order and HAR timestamps."""
    inputs: dict[str, str] = {}
    for var in variables:
        source = cast(Row, var["source"])
        if source["kind"] == "extracted":
            eid = cast(str, source["extractor_id"])
            if var["value_type"] == "string":
                inputs[cast(str, var["id"])] = eid
            spec = cast(Row, extractors[eid]["selector"])
            if spec["dialect"] in DIALECTS:
                scalar = spec["dialect"] in (JSON, JMES) and not spec.get("document")
                _require(var["value_type"] in (_SCALARS if scalar else ("string",)))
    pending: dict[str, set[str]] = {}
    for eid, ext in extractors.items():
        selector = cast(Row, ext["selector"])
        pending[eid] = set()
        for key in dependencies(selector):
            _require(key in inputs)
            parent = inputs[key]
            source_ext = extractors[parent]
            _require(order[cast(str, source_ext["exchange_id"])] <=
                     order[cast(str, ext["exchange_id"])])
            _require(source_ext["cardinality"] != "all_concat")
            pending[eid].add(parent)
    result: list[str] = []
    while pending:
        ready = [key for key, parents in pending.items() if not parents]
        _require(bool(ready))
        result.extend(ready)
        for key in ready:
            del pending[key]
        for parents in pending.values():
            parents.difference_update(ready)
    return result


@dataclass(frozen=True)
class _Pool(ExtractionResult):
    compatible: frozenset[str] = frozenset({"string"})
    selection_policy: ClassVar[str] = "random_one"
    value_selected: ClassVar[bool] = False

    def status_for_type(self, value_type: str) -> str:
        return self.status if value_type in self.compatible else "type_mismatch"


class _Dependent(_Pool):
    selection_policy = "pool_dependent"


def _source(exchange: Exchange) -> str:
    body = exchange.response_body
    if body.view_status != "available" or body.text is None:
        raise Har2LoadError("SOURCE_UNAVAILABLE", "Missing response body.", 3)
    return body.text


def _path(text: str, selector: Row) -> JSONValue:
    _require("\x7f" not in text)
    obj = parse_json_text(text)
    for token in parse_json_path(cast(str, selector["path"])):
        if isinstance(token, str) and isinstance(obj, dict) and token in obj:
            obj = obj[token]
        elif isinstance(token, int) and isinstance(obj, list) and token < len(obj):
            obj = obj[token]
        else:
            raise Har2LoadError("EXTRACTION_MISSING", "Missing chain field.", 3)
    return obj


def _matches(obj: JSONValue, selector: Row, operand: str | None) -> list[JSONValue]:
    if not _filters(selector):
        return [obj]
    _require(isinstance(obj, list))
    rows = cast(list[JSONValue], obj)
    if "take" in selector:
        rows = rows[:cast(int, selector["take"])]
    if len(rows) > MAX_MATCHES:
        raise Har2LoadError("JSON_LIMIT_EXCEEDED", "Too many rows.", 3)
    result = []
    for row in rows:
        if not isinstance(row, dict):
            _require(False)
            continue
        for item in _filters(selector):
            actual = row.get(cast(str, item["field"]))
            expected = item.get("value", operand)
            _require(type(actual) is type(expected))
            if (actual == expected) != (item["op"] == "=="):
                break
        else:
            result.append(row.get(cast(str, selector["field"])) if "field" in selector else row)
    return result


def _export(value: JSONValue, document: bool) -> JSONValue:
    if document:
        _require(isinstance(value, (dict, list)))
        return canonical_bytes(value).decode("ascii")
    _require(value is not None and not isinstance(value, (dict, list)))
    return value


def _results(selector: Row, exchange: Exchange, sources: list[str],
             scope: str | None) -> Iterable[list[JSONValue]]:
    if selector["dialect"] == QUERY:
        for url in sources:
            head = url.split("#", 1)[0]
            _require(head.count("?") == 1 and "&" not in head.partition("?")[0])
            key = cast(str, selector["key"])
            fields = [s.partition("=")[2] for s in head.split("?")[1].split("&")
                      if s.partition("=")[0] == key]
            _require(all(_TOKEN.fullmatch(value) for value in fields))
            yield list(fields)
        return
    if selector["dialect"] == WORD:
        for text in sources:
            match = re.search(word_pattern(selector), text)
            yield [match[1]] if match else []
        return
    document = selector.get("document") is True
    if selector["dialect"] == JMES:
        for text in sources if "variable_id" in selector else [_source(exchange)]:
            matches = jmespath_selector.matches(parse_json_text(text), selector)
            yield [_export(v, document) for v in matches]
        return
    if "variable_id" in selector and scope is None:
        for text in sources:
            yield [_export(v, document) for v in _matches(_path(text, selector), selector, None)]
        return
    data = _path(scope if scope is not None else _source(exchange), selector)
    if sources:
        pattern = _LABEL if any(c.get("operand") == "label_v1" for c in _filters(selector)) else _ID
        _require(all(pattern.fullmatch(value) for value in sources))
        count = len(data) if isinstance(data, list) else 1
        if len(sources) * min(count, cast(int, selector.get("take", count))) > 10000:
            raise Har2LoadError("JSON_LIMIT_EXCEEDED", "Too many comparisons.", 3)
    operands: Iterable[str | None] = sources if sources else (None,)
    for operand in operands:
        yield [_export(v, document) for v in _matches(data, selector, operand)]


class Evidence:
    """Retain bounded alternatives privately, never as chosen values or public samples."""

    def __init__(self, parents: dict[str, str], extractors: dict[str, Row],
                 order: dict[str, int]) -> None:
        self.parents = parents
        self._events = {eid: order[cast(str, e["exchange_id"])] for eid, e in extractors.items()}
        self._origins = self._events.copy()
        self._needed = {parents[key] for e in extractors.values()
                        for key in dependencies(cast(Row, e["selector"]))}
        self._pools: dict[str, list[str]] = {}
        self._remaining = 4 * MAX_TEXT_BYTES

    def check(self, ext: Row, exchange: Exchange,
              previous: dict[str, ExtractionResult]) -> ExtractionResult:
        selector = cast(Row, ext["selector"])
        identifier = cast(str, ext["id"])
        # A scoped lookup still searches the original document, even if a chain
        # reads it through several variables attached to later samplers.
        if "variable_id" in selector:
            scope_parent = self.parents[cast(str, selector["variable_id"])]
            self._origins[identifier] = self._origins[scope_parent]
        if selector["dialect"] not in DIALECTS:
            result = ExtractorChecker.check(ext, exchange)
            if (ext["id"] in self._needed and result.selection_policy == "random_one"
                    and result.status_for_type("string") == "matched"):
                # Only a validated random string source used by a chain needs the pool.
                values = list(jsonpath_filter.iter_candidate_matches(
                    parse_json_text(_source(exchange)), cast(str, selector["expression"])))
                pool = cast(list[str], values)
                self._remaining -= sum(max(1, len(v.encode("utf-8"))) for v in pool)
                if self._remaining < 0:
                    return ExtractionResult("limit_exceeded")
                self._pools[cast(str, ext["id"])] = pool
            return result
        sources: list[str] = []
        dependent = partial = later = False
        scope = None
        keys = dependencies(selector)
        for index, key in enumerate(keys):
            eid = self.parents[key]
            parent = previous[eid]
            if parent.status not in ("matched", "partial"):
                return ExtractionResult("unavailable")
            if len(keys) == 2 and index == 0:
                # Never zip or cross independent random pools. Scope must be definite.
                if not isinstance(parent.value, str) or parent.selection_policy:
                    return ExtractionResult("invalid")
                scope = parent.value
                continue
            if parent.selection_policy:
                if eid not in self._pools:
                    return ExtractionResult("unavailable")
                dependent, sources = True, self._pools[eid]
                later = self._origins[identifier] > self._events[eid]
                partial = parent.status == "partial"
            elif isinstance(parent.value, str):
                sources = [parent.value]
            else:
                return ExtractionResult("type_mismatch")
        try:
            return self._collect(ext, selector, exchange, sources, dependent, later, partial, scope)
        except Har2LoadError as exc:
            return ExtractionResult({"JSON_LIMIT_EXCEEDED": "limit_exceeded",
                                     "SOURCE_UNAVAILABLE": "unavailable",
                                     "EXTRACTION_MISSING": "missing"}.get(exc.code, "invalid"))

    def _collect(self, ext: Row, selector: Row, exchange: Exchange,
                 sources: list[str], dependent: bool, later: bool,
                 partial: bool, scope: str | None) -> ExtractionResult:
        random = ext["cardinality"] == "random_one"
        values: dict[str, JSONValue] = {}
        population = 0
        compatible = set(_SCALARS)
        for group in _results(selector, exchange, sources, scope):
            if not group:
                # A later recorded response may confirm just one of several live choices.
                if later and not random and ("variable_id" not in selector or scope is not None):
                    partial = True
                    continue
                return ExtractionResult("missing")
            if not random and len(group) != 1:
                return ExtractionResult("multiple", match_count=len(group))
            population += len(group)
            for value in group:
                if value == "" and not ext["allow_empty"]:
                    return ExtractionResult("empty")
                if isinstance(value, Decimal):
                    status, _ = _numeric_types(value)
                    if status != "matched":
                        return ExtractionResult(status)
                compatible &= {kind for kind in _SCALARS if matches_type(value, kind)}
                if not compatible:
                    return ExtractionResult("type_mismatch")
                text = value if isinstance(value, str) else canonical_bytes(value).decode("ascii")
                size = len(text.encode("utf-8"))
                self._remaining -= max(1, size)
                if self._remaining < 0 or size > MAX_RUNTIME_VALUE_BYTES:
                    return ExtractionResult("limit_exceeded")
                if (dependent or random) and not selector.get("document") and any(
                        ch in '"\\' or ord(ch) < 32 for ch in text):
                    return ExtractionResult("invalid")
                values[text] = value
                if len(values) > MAX_MATCHES:
                    return ExtractionResult("limit_exceeded")
        if not values:
            return ExtractionResult("missing")
        if not random and not dependent:
            return ExtractionResult("matched", next(iter(values.values())), 1)
        # Distinct candidate values bound the next step, not an arbitrary first example.
        if "string" in compatible:
            self._pools[cast(str, ext["id"])] = list(values)
        count = population if random else len(values)
        return (_Pool if random else _Dependent)("partial" if partial else "matched", None,
                                                 count, frozenset(compatible))
