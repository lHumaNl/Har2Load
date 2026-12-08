"""Value-free, bounded review signals for explicit selection, never an exclusion policy."""

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from har2load import redirects
from har2load.domain import Capture, Exchange, Har2LoadError, JSONValue

_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,256}")
_EXAMPLES = 20
_ROWS = 100_000


@dataclass
class _Review:
    examples: list[JSONValue] = field(default_factory=list)
    count: int = 0
    complete: bool = True
    remaining: int = _ROWS

    def add(self, kind: str, left: int, right: int) -> None:
        self.count += 1
        if len(self.examples) < _EXAMPLES:
            self.examples.append({"evidence": kind, "excluded_index": left,
                                  "later_kept_index": right})

    def names(self, message: JSONValue, *, response: bool) -> set[str]:
        if not isinstance(message, dict):
            self.complete = False
            return set()
        names: set[str] = set()
        for key in ("cookies", "headers"):
            items = message.get(key, [])
            if not isinstance(items, list):
                self.complete = False
                continue
            if len(items) > self.remaining:
                self.remaining = 0
                self.complete = False
                return names
            self.remaining -= len(items)
            for item in items:
                if not isinstance(item, dict) or not isinstance(name := item.get("name"), str):
                    self.complete = False
                elif key == "cookies":
                    if _NAME.fullmatch(name):
                        names.add(name)
                    else:
                        self.complete = False
                elif len(name) <= 10 and name.lower() == ("set-cookie" if response else "cookie"):
                    raw = item.get("value")
                    if not isinstance(raw, str) or len(raw) > 16384:
                        self.complete = False
                        continue
                    fields = [raw.partition(";")[0]] if response else raw.split(";")
                    if len(fields) > self.remaining:
                        self.remaining = 0
                        self.complete = False
                        return names
                    self.remaining -= len(fields)
                    for pair in fields:
                        token, equals, _ = pair.strip().partition("=")
                        if equals and _NAME.fullmatch(token):
                            names.add(token)
                        else:
                            self.complete = False
        return names


def _redirects(entries: list[JSONValue], kept: set[int], result: _Review) -> None:
    capture = Capture("", "", b"", tuple(Exchange("", i, entry) for i, entry in enumerate(entries)))
    try:
        requests, evidence = redirects._collect(capture)
    except Har2LoadError:
        result.complete = False
        return
    if requests.unknown:
        result.complete = False
    postings = {target: [i for i in indices if i in kept]
                for target, indices in requests.postings.items()}
    for row in evidence:
        if row.index in kept:
            continue
        if row.target is None:
            result.complete = False
            continue
        matches = postings.get(row.target, [])
        start = bisect_right(matches, row.index)
        if start < len(matches):
            result.add("redirect_target", row.index, matches[start])


def session_review(entries: list[JSONValue], kept: set[int]) -> dict[str, JSONValue]:
    result = _Review()
    if len(entries) <= 10_000:
        _redirects(entries, kept, result)
        later: dict[str, int] = {}
        for i in reversed(range(len(entries))):
            obj = entries[i]
            if not isinstance(obj, dict):
                result.complete = False
                continue
            if i in kept:
                for name in result.names(obj.get("request"), response=False):
                    later[name] = i
            else:
                names = result.names(obj.get("response"), response=True)
                first = min((later[n] for n in names if n in later), default=None)
                if first is not None:
                    result.add("cookie_name", i, first)
    else:
        result.complete = False
    return {"basis": "observed_later_request_not_session_dependency", "index_base": 0,
            "signal_count": result.count, "examples": result.examples,
            "examples_truncated": result.count > len(result.examples),
            "scan_complete": result.complete, "cookie_scope_checked": False}
