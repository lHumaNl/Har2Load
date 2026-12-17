"""Locate selected scalar tokens in strict JSON without normalizing source text."""

import json
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import cast

from har2load.domain import Har2LoadError, JSONValue
from har2load.presentation import resolve_pointer
from har2load.values import parse_json_text

# Offset-only decoding of already validated source. Keep numbers lexical, even
# when skipping a subtree with integers too long for Python int conversion.
_OFFSETS = json.JSONDecoder(parse_int=str, parse_float=str)
_WHITESPACE = " \t\r\n"


@dataclass(frozen=True)
class TokenSpan:
    pointer: str
    start: int
    end: int


@dataclass
class _Targets:
    children: dict[str, "_Targets"] = field(default_factory=dict)
    pointer: str | None = None

    def insert(self, pointer: str) -> None:
        node = self
        for token in pointer.split("/")[1:]:
            key = token.replace("~1", "/").replace("~0", "~")
            node = node.children.setdefault(key, _Targets())
        if node.pointer is not None:
            raise Har2LoadError("BINDING_OVERLAP", "Duplicate JSON destination.", 3)
        node.pointer = pointer


def _skip(text: str, position: int) -> int:
    while position < len(text) and text[position] in _WHITESPACE:
        position += 1
    return position


def _scan(text: str, start: int, targets: _Targets | None, spans: list[TokenSpan]) -> int:
    if targets is None or not targets.children:
        _, end = _OFFSETS.raw_decode(text, start)
        if targets is not None and targets.pointer is not None:
            spans.append(TokenSpan(targets.pointer, start, end))
        return end
    position = _skip(text, start + 1)
    index = 0
    while True:
        if text[start] == "{":
            key, end = _OFFSETS.raw_decode(text, position)
            position = _skip(text, _skip(text, end) + 1)
        else:
            key = str(index)
        end = _scan(text, position, targets.children.get(key), spans)
        separator = _skip(text, end)
        if text[separator] != ",":
            return separator + 1
        position = _skip(text, separator + 1)
        index += 1


def json_token_spans(text: str, pointers: Collection[str]) -> list[TokenSpan]:
    """Return disjoint whole-token character offsets in source order, or fail closed."""
    document = parse_json_text(text)
    targets = _Targets()
    for pointer in pointers:
        # Scalar-only resolution also rules out overlapping ancestor targets.
        if isinstance(resolve_pointer(document, pointer), (dict, list)):
            raise Har2LoadError("BINDING_TARGET_INVALID", "Expected a scalar JSON target.", 3)
        targets.insert(pointer)
    spans: list[TokenSpan] = []
    if pointers:
        _scan(text, _skip(text, 0), targets, spans)
    return spans


type _Row = dict[str, JSONValue]


def _encoded_offsets(text: str, start: int, decoded: str, spans: list[TokenSpan]) -> dict[int, int]:
    """Map only requested boundaries back to the original validated JSON string."""
    offsets = {p: 0 for s in spans for p in (s.start, s.end)}
    pos = start + 1
    for i, char in enumerate(decoded):
        if i in offsets:
            offsets[i] = pos
        if text[pos] != "\\":
            pos += 1
        elif text[pos + 1] != "u":
            pos += 2
        else:
            pos += 12 if ord(char) > 0xffff else 6  # escaped surrogate pair
    offsets[len(decoded)] = pos
    return offsets


def binding_spans(text: str, bindings: Iterable[_Row]) -> list[tuple[TokenSpan, _Row]]:
    """Locate validated scalar destinations, including siblings in one encoded document."""
    groups: dict[str, dict[str | None, _Row]] = {}
    for binding in bindings:
        loc = cast(_Row, binding["location"])
        targets = groups.setdefault(cast(str, loc["pointer"]), {})
        inner = cast(str | None, loc.get("inner_pointer"))
        if inner in targets or targets and (inner is None or None in targets):
            raise Har2LoadError("BINDING_OVERLAP", "Conflicting JSON destinations.", 3)
        targets[inner] = binding
    result: list[tuple[TokenSpan, _Row]] = []
    for outer in json_token_spans(text, groups):
        targets = groups[outer.pointer]
        if None in targets:
            result.append((outer, targets[None]))
            continue
        decoded = parse_json_text(text[outer.start:outer.end])
        if not isinstance(decoded, str):
            raise Har2LoadError("BINDING_TARGET_INVALID", "Expected a JSON string.", 3)
        spans = json_token_spans(decoded, cast(Collection[str], targets.keys()))
        offsets = _encoded_offsets(text, outer.start, decoded, spans)
        for s in spans:
            result.append((TokenSpan(s.pointer, offsets[s.start], offsets[s.end]),
                           targets[s.pointer]))
    return result
