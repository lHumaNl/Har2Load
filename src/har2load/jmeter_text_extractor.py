"""Strictly bounded selector lowering to JMeter 5.5 native text post-processors.

BoundaryExtractor.extractAll scans from each left boundary (including nested
ones), not from the end of each pair. Only the first occurrence is equivalent.
Neither processor asserts uniqueness or rejects a selected empty match.
"""

import re
from dataclasses import dataclass

from har2load.domain import JSONValue
from har2load.extraction import MAX_MATCHES, MAX_SELECTOR_LENGTH

BOUNDARY = "BoundaryExtractor"
HEADER = "RegexExtractor"
POLICIES = {BOUNDARY: "native_boundary_first_v1", HEADER: "native_header_occurrence_v1"}
LABELS = {BOUNDARY: "Boundary Extractor", HEADER: "Regular Expression Extractor"}
LIMITATION = ("Native text extractors use the decoded main sample even on HTTP failure. "
              "They do not validate live response size, encoding, header-block structure or "
              "JSON safety, and a skipped producer does not write its default.")
_HEADER_NAME = re.compile(r"[A-Za-z0-9_-]{1,256}")
# One capture group strips only outer SP/HTAB. Match even an empty value so
# preceding empty duplicates still count toward the requested occurrence.
_VALUE = r":[ \t]*((?:[^ \t\r\n](?:[^\r\n]*[^ \t\r\n])?)?)"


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
            and value.isascii() and value.isprintable() and bool(value.strip())
            and "${" not in value and "\\" not in value)


def _header(name: JSONValue, number: int) -> Selector | None:
    if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
        return None
    # Explicit ASCII case pairs; no user-controlled regex syntax or Unicode case folding.
    field = "".join(f"[{ch.upper()}{ch.lower()}]" if ch.isalpha() else ch for ch in name)
    pattern = r"(?:\A|\n)" + field + _VALUE
    return Selector(HEADER, (("useHeaders", "true"), ("regex", pattern), ("template", "$1$")),
                    number)


def lower(row: dict[str, JSONValue], value_type: str) -> Selector | None:
    number, selector = row.get("occurrence"), row.get("selector")
    if (value_type != "string" or row.get("cardinality") != "occurrence"
            or type(number) is not int or not 1 <= number <= MAX_MATCHES
            or row.get("allow_empty") is not True or not isinstance(selector, dict)
            or row.get("on_failure") != "mark_error_and_continue"):
        return None
    if row.get("area") == "response_headers" and selector.get("dialect") == "name_v1":
        return _header(selector.get("name"), number)
    if (row.get("area") != "response_body" or selector.get("dialect") != "boundary_v1"
            or number != 1):
        return None
    left, right = selector.get("left"), selector.get("right")
    if not _literal(left) or not _literal(right):
        return None
    assert isinstance(left, str) and isinstance(right, str)
    return Selector(BOUNDARY, (("useHeaders", "false"), ("lboundary", left),
                               ("rboundary", right)), number)
