"""Select explicit source indices without reserializing captured JSON."""

import hashlib
import re
from pathlib import Path

from har2load.annotation import MAX_MAP_BYTES, _member, _skip
from har2load.domain import Har2LoadError, JSONValue
from har2load.http1_render import _items, check_json_budget
from har2load.importer import load_entries
from har2load.presentation import envelope
from har2load.private_output import publish_new
from har2load.selection_signals import session_review
from har2load.serialization import canonical_bytes, metadata_object
from har2load.workspace import MAX_CAPTURE_BYTES, read_limited

type Obj = dict[str, JSONValue]
_HAR = "selected.har"
_MAP = "selection-map.json"
_PLAN_LIMIT = MAX_MAP_BYTES
_MAP_LIMIT = 4 * _PLAN_LIMIT
_ENTRY_LIMIT = 65_536
_PLAN_KEYS = {"schema_version", "source_sha256", "index_base", "decisions"}
_MAP_KEYS = _PLAN_KEYS | {"plan_sha256", "selected_sha256", "source_indices", "plan_utf8"}
_REASON = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def _invalid() -> Har2LoadError:
    return Har2LoadError("SELECTION_INVALID", "Invalid selection schema or index range.", 3)


def _mismatch() -> Har2LoadError:
    return Har2LoadError("SELECTION_MISMATCH", "Selection does not match the supplied bytes.", 3)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _unlinked(path: Path) -> None:
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.absolute().parents)):
        raise Har2LoadError("SELECTION_UNSAFE_PATH", "Linked paths are not supported.", 3)


def _read(path: Path, limit: int) -> bytes:
    try:
        _unlinked(path)
        if path.stat().st_nlink > 1 and path.is_file():
            raise Har2LoadError("SELECTION_UNSAFE_PATH", "Linked files are not supported.", 3)
        return read_limited(path, limit, private=True)
    except (ValueError, OSError):
        raise Har2LoadError("IO_READ_FAILED", "Unable to read selection input.", 5) from None


def _object(raw: bytes) -> Obj:
    try:
        check_json_budget(raw)
        return metadata_object(raw)
    except Har2LoadError:
        raise _invalid() from None


def _entries(raw: bytes) -> list[JSONValue]:
    try:
        check_json_budget(raw)
    except Har2LoadError as exc:
        if exc.code != "HTTP1_JSON_LIMIT":
            raise
        raise Har2LoadError("SELECTION_LIMIT", "HAR exceeds structural limits.", 3) from None
    entries = load_entries(raw)
    if len(entries) > _ENTRY_LIMIT:
        raise Har2LoadError("SELECTION_LIMIT", "Too many entries for selection.", 3)
    return entries


def _decision(row: JSONValue, cursor: int, count: int) -> tuple[int, bool]:
    if not isinstance(row, dict) or set(row) != {"start", "end", "action", "reason"}:
        raise _invalid()
    start, end, reason = row["start"], row["end"], row["reason"]
    if type(start) is not int or type(end) is not int or not cursor == start <= end < count:
        raise _invalid()
    if row["action"] not in ("keep", "exclude") or not isinstance(reason, str):
        raise _invalid()
    if not _REASON.fullmatch(reason):
        raise _invalid()
    return end + 1, row["action"] == "keep"


def _indices(doc: Obj, count: int, digest: str) -> list[int]:
    if set(doc) != _PLAN_KEYS or doc["schema_version"] != "1.0":
        raise _invalid()
    if doc["source_sha256"] != digest:
        raise _mismatch()
    rows = doc["decisions"]
    if type(doc["index_base"]) is not int or doc["index_base"] != 0 or not isinstance(rows, list):
        raise _invalid()
    cursor = 0
    indices: list[int] = []
    for row in rows:
        next_index, keep = _decision(row, cursor, count)
        if keep:
            indices.extend(range(cursor, next_index))
        cursor = next_index
    if cursor != count or not indices:
        raise _invalid()
    return indices


def _render(raw: bytes, count: int, kept: set[int]) -> bytes:
    if len(kept) == count:
        return raw
    text = raw.decode("utf-8")
    root = _skip(text, int(text.startswith("\ufeff")))
    array = _member(text, _member(text, root, "log"), "entries")
    parts: list[str] = []
    cursor, last_kept = 0, max(kept)
    # Delete excluded tokens and only surplus commas, preserving even separator whitespace.
    for idx, (start, end, sep) in enumerate(_items(text, array)):
        if idx not in kept:
            parts.append(text[cursor:start])
            cursor = end
        if (idx not in kept or idx == last_kept) and text[sep] == ",":
            parts.append(text[cursor:sep])
            cursor = sep + 1
    parts.append(text[cursor:])
    return "".join(parts).encode("utf-8")


def _publish(output: Path, rendered: bytes, receipt: bytes) -> None:
    try:
        _unlinked(output)
        output.mkdir(mode=0o700)
    except FileExistsError:
        raise Har2LoadError("SELECTION_DESTINATION_EXISTS", "Use a new output directory.", 4
                            ) from None
    except (ValueError, OSError):
        raise Har2LoadError("SELECTION_WRITE_FAILED", "Could not create output directory.", 5
                            ) from None
    publish_new(output / _HAR, rendered, prefix="SELECTION")
    publish_new(output / _MAP, receipt, prefix="SELECTION")


def _receipt(plan: Obj, plan_raw: bytes, selected_hash: str, indices: list[int]) -> bytes:
    # Preserve the exact submitted plan (including its whitespace) so audit can verify
    # its byte digest without opening another file or trusting a path in the map.
    metadata: Obj = {**plan, "plan_utf8": plan_raw.decode(), "plan_sha256": _digest(plan_raw),
                     "selected_sha256": selected_hash, "source_indices": [*indices]}
    receipt = canonical_bytes(metadata)
    if len(receipt) > _MAP_LIMIT:
        raise Har2LoadError("SELECTION_LIMIT", "Selection map exceeds its size limit.", 3)
    return receipt


def select_har(source: Path, plan: Path, output: Path | None) -> Obj:
    raw, plan_raw = _read(source, MAX_CAPTURE_BYTES), _read(plan, _PLAN_LIMIT)
    entries, doc = _entries(raw), _object(plan_raw)
    digest = _digest(raw)
    indices = _indices(doc, len(entries), digest)
    kept = set(indices)
    rendered = _render(raw, len(entries), kept)
    selected_hash = _digest(rendered)
    receipt = _receipt(doc, plan_raw, selected_hash, indices)
    review = session_review(entries, kept)
    if output is not None:
        _publish(output, rendered, receipt)
    return envelope("select.har", {
        "source_sha256": digest, "selected_sha256": selected_hash, "plan_sha256": _digest(plan_raw),
        "map_sha256": _digest(receipt), "entry_count": len(entries), "kept_count": len(indices),
        "excluded_count": len(entries) - len(indices), "write_performed": output is not None,
        "session_review": review, "redaction": "off", "contains_sensitive_data": True,
    })


def _verified_plan(receipt: Obj, count: int, digest: str) -> list[int]:
    if set(receipt) != _MAP_KEYS or not isinstance(text := receipt["plan_utf8"], str):
        raise _invalid()
    # Valid plans contain only ASCII: keys, digests, identifiers, numeric bounds and JSON syntax.
    if len(text) > _PLAN_LIMIT or not text.isascii():
        raise _invalid()
    raw = text.encode("ascii")
    if _digest(raw) != receipt["plan_sha256"]:
        raise _mismatch()
    plan = _object(raw)
    indices = _indices(plan, count, digest)
    copied = {k: receipt[k] for k in _PLAN_KEYS}
    if _indices(copied, count, digest) != indices or copied != plan:
        raise _mismatch()
    stored = receipt["source_indices"]
    if not isinstance(stored, list) or any(type(i) is not int for i in stored) or stored != indices:
        raise _invalid()
    return indices


def verified_indices(
    source: Path, selection_dir: Path, derived: bytes, *, source_count: int | None = None,
) -> tuple[list[int], str, str]:
    """Return original indices only for a byte-exact, reproducible private selection."""
    if len(derived) > MAX_CAPTURE_BYTES:
        raise Har2LoadError("INPUT_TOO_LARGE", "Derived HAR exceeds the configured size limit.")
    map_raw = _read(selection_dir / _MAP, _MAP_LIMIT)
    receipt = _object(map_raw)
    raw = _read(source, MAX_CAPTURE_BYTES)
    if receipt.get("selected_sha256") != _digest(derived):
        raise _mismatch()
    count = len(_entries(raw))
    if source_count is not None and count != source_count:
        raise _mismatch()
    digest = _digest(raw)
    indices = _verified_plan(receipt, count, digest)
    if _render(raw, count, set(indices)) != derived:
        raise _mismatch()
    if _read(selection_dir / _HAR, MAX_CAPTURE_BYTES) != derived:
        raise _mismatch()
    return indices, digest, _digest(map_raw)
