"""Annotate explicitly addressed entries in a derived HAR, without interpreting traffic."""

import hashlib
import json
import re
import unicodedata
from pathlib import Path

from har2load.domain import Har2LoadError, JSONValue
from har2load.importer import load_entries
from har2load.presentation import envelope
from har2load.private_output import publish_new
from har2load.serialization import metadata_object
from har2load.workspace import MAX_CAPTURE_BYTES, read_limited

MAX_MAP_BYTES = 1024 * 1024
_WS = re.compile(r"[ \r\n\t]*")
# Used only for offsets in an already validated document; do not convert numeric tokens.
_OFFSETS = json.JSONDecoder(parse_float=str, parse_int=str)


def _bad() -> Har2LoadError:
    return Har2LoadError("ANNOTATION_MAP_INVALID", "Invalid step map; check its schema and limits.")


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _map(raw: bytes, digest: str) -> tuple[dict[int, str], int]:
    try:
        doc = metadata_object(raw)
    except Har2LoadError:
        raise _bad() from None
    if set(doc) != {"schema_version", "capture_sha256", "steps"} or doc["schema_version"] != "1.0":
        raise _bad()
    if doc["capture_sha256"] != digest:
        raise Har2LoadError("ANNOTATION_STALE", "Map does not match the source HAR bytes.", 3)
    steps = doc["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 4096:
        raise _bad()
    assignments: dict[int, str] = {}
    labels: set[str] = set()
    for step in steps:
        if not isinstance(step, dict) or set(step) != {"label", "entries"}:
            raise _bad()
        label, indices = step["label"], step["entries"]
        if (not isinstance(label, str) or not label.strip() or len(label) > 256
                or label in labels or any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp")
                                          for c in label)
                or not isinstance(indices, list) or not indices):
            raise _bad()
        labels.add(label)
        for index in indices:
            if type(index) is not int or index < 0 or index in assignments:
                raise _bad()
            assignments[index] = label
    return assignments, len(labels)


def _skip(text: str, pos: int) -> int:
    match = _WS.match(text, pos)
    assert match is not None
    return match.end()


def _member(text: str, start: int, wanted: str) -> int:
    """Locate a known member by decoded key, not a regex over captured content."""
    pos = _skip(text, start + 1)
    while True:
        key, end = _OFFSETS.raw_decode(text, pos)
        value = _skip(text, _skip(text, end) + 1)
        if key == wanted:
            return value
        _, end = _OFFSETS.raw_decode(text, value)
        pos = _skip(text, _skip(text, end) + 1)


def _render(raw: bytes, assignments: dict[int, str]) -> tuple[bytes, int, int]:
    entries = load_entries(raw)
    if max(assignments) >= len(entries):
        raise Har2LoadError("ANNOTATION_INDEX_INVALID", "Entry index outside source HAR.", 3)
    edits: dict[int, tuple[str, bool]] = {}
    for i, label in assignments.items():
        entry = entries[i]
        if not isinstance(entry, dict):
            raise Har2LoadError("ANNOTATION_ENTRY_INVALID", "Assigned entry is not an object.", 3)
        if "comment" in entry and entry["comment"] == label:
            continue
        if "comment" in entry and entry["comment"] != "":
            raise Har2LoadError("ANNOTATION_COMMENT_CONFLICT",
                                f"Entry #{i} has a different comment; original preserved.", 3)
        edits[i] = label, "comment" in entry
    count = len(entries)
    del entries
    if not edits:
        return raw, count, 0
    # Decode once for character offsets. Keep any BOM and all original lexical forms,
    # including duplicate header values, numeric precision, escapes and formatting.
    text = raw.decode("utf-8")
    log = _member(text, _skip(text, int(text.startswith("\ufeff"))), "log")
    array = _member(text, log, "entries")
    pos = _skip(text, array + 1)
    parts: list[str] = []
    last = 0
    size = len(raw)
    for i in range(max(edits) + 1):
        if i in edits:
            label, replace = edits[i]
            addition = json.dumps(label, ensure_ascii=False)
            if replace:
                left = _member(text, pos, "comment")
                right = left + 2  # The validated empty JSON string.
            else:
                left = right = pos + 1
                comma = "" if text[_skip(text, left)] == "}" else ","
                addition = '"comment":' + addition + comma
            size += len(addition.encode()) - (right - left)
            if size > MAX_CAPTURE_BYTES:
                raise Har2LoadError("ANNOTATION_LIMIT", "Annotated HAR exceeds the import limit.")
            parts.extend((text[last:left], addition))
            last = right
        _, end = _OFFSETS.raw_decode(text, pos)
        pos = _skip(text, _skip(text, end) + 1)
    parts.append(text[last:])
    return "".join(parts).encode(), count, len(edits)


def annotate(source: Path, steps: Path, output: Path | None) -> dict[str, JSONValue]:
    raw = read_limited(source, MAX_CAPTURE_BYTES, private=True)
    sidecar = read_limited(steps, MAX_MAP_BYTES, private=True)
    digest = _hash(raw)
    assignments, nsteps = _map(sidecar, digest)
    rendered, total, changed = _render(raw, assignments)
    if output is not None:
        publish_new(output, rendered, prefix="ANNOTATION")
    return envelope("annotate", {
        "capture_sha256": digest, "steps_sha256": _hash(sidecar), "output_sha256": _hash(rendered),
        "entry_count": total, "step_count": nsteps, "assigned_count": len(assignments),
        "changed_count": changed, "write_performed": output is not None,
        "redaction": "off", "contains_sensitive_data": True,
    })
