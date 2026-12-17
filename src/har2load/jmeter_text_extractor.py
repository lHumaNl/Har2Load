"""Strictly bounded selector lowering to JMeter native text post-processors.

BoundaryExtractor.extractAll scans from each left boundary (including nested
ones), not from the end of each pair. Only the first occurrence is equivalent.
Query-token uniqueness is checked on recorded evidence, not by the live regex.
"""

import re
from dataclasses import dataclass

from har2load.domain import JSONValue
from har2load.extraction import MAX_MATCHES, MAX_SELECTOR_LENGTH

BOUNDARY = "BoundaryExtractor"
REGEX = "RegexExtractor"
HEADER = REGEX
POLICIES = {BOUNDARY: "native_boundary_first_v1", HEADER: "native_header_occurrence_v1"}
LABELS = {BOUNDARY: "Boundary Extractor", HEADER: "Regular Expression Extractor"}
LIMITATION = ("Native text extractors use the decoded main sample even on HTTP failure. "
              "They do not validate live response size, encoding, header-block structure or "
              "JSON safety, and a skipped producer does not write its default.")
_HEADER_NAME = re.compile(r"[A-Za-z0-9_-]{1,256}")
_QUERY_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
# Greedy leading OWS, then scan back to the last non-OWS character once.
# No trailing whitespace search; the optional content still captures "".
_VALUE = r":[ \t]*([^\r\n]*[^ \t\r\n]|)"


@dataclass(frozen=True)
class Selector:
    component: str
    settings: tuple[tuple[str, str], ...]
    match_number: int

    def properties(self, name: str) -> tuple[tuple[str, str | bool], ...]:
        fields = (*self.settings, ("refname", name), ("match_number", str(self.match_number)),
                  ("default", "ERROR_" + name))
        return tuple((self.component + "." + key, value) for key, value in fields)


def _literal(value: JSONValue) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= MAX_SELECTOR_LENGTH
            and value.isprintable() and bool(value.strip())
            and "${" not in value and "\\" not in value)


def _regex(pattern: str, number: int, *, headers: bool) -> Selector:
    settings = (("useHeaders", "true" if headers else "false"),
                ("regex", pattern), ("template", "$1$"))
    return Selector(REGEX, settings, number)


def _header(name: JSONValue, number: int) -> Selector | None:
    if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
        return None
    return _regex("(?im)^" + name + _VALUE, number, headers=True)


def _query_token(row: dict[str, JSONValue], selector: dict[str, JSONValue]) -> Selector | None:
    key, source = selector.get("key"), selector.get("variable_id")
    if (row.get("area") != "response_body" or row.get("cardinality") != "exactly_one"
            or row.get("allow_empty") is not False or row.get("occurrence") is not None
            or not isinstance(source, str) or not source
            or not isinstance(key, str) or not _QUERY_KEY.fullmatch(key)):
        return None
    return _regex(r"[?&]" + key + r"=([A-Za-z0-9._~-]+)(?=[&#]|$)", 1, headers=False)


def _boundary(selector: dict[str, JSONValue]) -> Selector | None:
    left, right = selector.get("left"), selector.get("right")
    if not _literal(left) or not _literal(right):
        return None
    assert isinstance(left, str) and isinstance(right, str)
    return Selector(BOUNDARY, (("useHeaders", "false"), ("lboundary", left),
                               ("rboundary", right)), 1)


def _occurrence(row: dict[str, JSONValue], selector: dict[str, JSONValue]) -> Selector | None:
    number = row.get("occurrence")
    if (row.get("cardinality") != "occurrence" or row.get("allow_empty") is not True
            or type(number) is not int or not 1 <= number <= MAX_MATCHES):
        return None
    target = row.get("area"), selector.get("dialect")
    if target == ("response_headers", "name_v1"):
        return _header(selector.get("name"), number)
    if target == ("response_body", "boundary_v1") and number == 1:
        return _boundary(selector)
    return None


def lower(row: dict[str, JSONValue], value_type: str) -> Selector | None:
    selector = row.get("selector")
    if (value_type != "string" or not isinstance(selector, dict)
            or row.get("on_failure") != "mark_error_and_continue"):
        return None
    if selector.get("dialect") == "query_token_v1":
        return _query_token(row, selector)
    return _occurrence(row, selector)
