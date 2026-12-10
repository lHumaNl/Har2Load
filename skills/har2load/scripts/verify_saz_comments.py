"""Verify exported row annotations, offline: python -I verify_saz_comments.py FINAL.har FINAL.saz

The caller must independently verify FINAL.har against the annotated source. This
check does not authenticate the archive or compare its HTTP payloads.
"""

import hashlib
import json
import re
import stat
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

MIB = 1024 * 1024
HAR_LIMIT, ZIP_LIMIT, EXPANDED_LIMIT = 64 * MIB, 144 * MIB, 128 * MIB
REPORT_LIMIT, XML_LIMIT = 4 * MIB, 64 * 1024
ENTRY_LIMIT, INDEX_LIMIT = 10_000, 8
JSON_STRUCTURE_LIMIT = 500_000
PALETTE = ("Red", "Blue", "Gold", "Green", "Orange", "Purple")
REPORT = "har2load-review.json"
ZIP_END = struct.Struct("<4s4H2LH")
ZIP_DIRECTORY_LIMIT = 4 * MIB


def _regular(path: Path, limit: int) -> None:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _json_budget(raw: bytes) -> None:
    if sum(raw.count(c) for c in (b",", b"[", b"{")) <= JSON_STRUCTURE_LIMIT:
        return
    # The fast upper bound may include punctuation in captured bodies.
    quoted = False
    count = 0
    for token in re.finditer(rb'\\.|"|[,\[{]', raw, re.DOTALL):
        if token[0] == b'"':
            quoted = not quoted
        elif not quoted:
            count += 1
            if count > JSON_STRUCTURE_LIMIT:
                raise ValueError


def _invalid_constant(_: str) -> object:
    raise ValueError


def _object(raw: bytes) -> dict[str, object]:
    _json_budget(raw)
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique,
                       parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _capture(path: Path) -> tuple[str, list[object]]:
    _regular(path, HAR_LIMIT)
    with path.open("rb") as stream:
        raw = stream.read(HAR_LIMIT + 1)
    if len(raw) > HAR_LIMIT:
        raise ValueError
    log = _object(raw).get("log")
    rows = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= ENTRY_LIMIT:
        raise ValueError
    return hashlib.sha256(raw).hexdigest(), [
        row.get("comment") if isinstance(row, dict) else None for row in rows
    ]


def _directory_budget(stream: BinaryIO) -> None:
    """Bound ZIP index allocation before ZipFile constructs its member list."""
    end = stream.seek(-ZIP_END.size, 2)
    sig, disk, start, here, total, size, offset, comment = ZIP_END.unpack(stream.read(ZIP_END.size))
    if (sig != b"PK\x05\x06" or disk or start or comment or here != total
            or total > 3 * ENTRY_LIMIT + 4 or size > ZIP_DIRECTORY_LIMIT or offset + size != end):
        raise ValueError
    # The exporter writes classic one-disk ZIP, never a ZIP64 size override.
    stream.seek(-ZIP_END.size - 20, 2)
    if stream.read(4) == b"PK\x06\x07":
        raise ValueError


def _inventory(archive: ZipFile) -> list[str]:
    infos = archive.infolist()
    names = archive.namelist()
    if (len(names) > 3 * ENTRY_LIMIT + 4 or len(names) != len(set(names))
            or sum(info.file_size for info in infos) > EXPANDED_LIMIT):
        raise ValueError
    metadata = []
    for info in infos:
        name = info.orig_filename
        if name != info.filename:
            raise ValueError
        if re.fullmatch(r"raw/[0-9]+_m\.xml", name):
            metadata.append(name)
        elif name not in {REPORT, "raw/", "[Content_Types].xml", "_index.htm"} and not (
            re.fullmatch(r"raw/[0-9]+_[cs]\.txt", name)
        ):
            raise ValueError
    return metadata


def _member(archive: ZipFile, name: str, limit: int) -> bytes:
    info = archive.getinfo(name)
    if info.file_size > limit or info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
        raise ValueError
    with archive.open(info) as member:
        raw = member.read(limit + 1)
    if len(raw) != info.file_size:
        raise ValueError
    return raw


def _matches(raw: bytes, sid: int, expected: dict[str, str]) -> bool:
    text = raw.decode("utf-8")
    if "<!DOCTYPE" in text or "\x00" in text:
        return False
    session = ET.fromstring(text)
    if session.tag != "Session" or session.get("SID") != str(sid):
        return False
    if len(session.findall("SessionFlags")) != 1 or session.find(".//Session") is not None:
        return False
    flags = session.findall("SessionFlags/SessionFlag")
    return all([f.get("V") for f in flags if f.get("N") == key] == [value]
               for key, value in expected.items())


def _mismatches(archive: ZipFile, names: list[str], members: set[str],
                labels: list[object]) -> list[int]:
    colours: dict[str, str] = {}
    bad = []
    for index, (name, label) in enumerate(zip(names, labels, strict=True)):
        if not isinstance(label, str) or not label.strip():
            bad.append(index)
            continue
        colour = colours.setdefault(label, PALETTE[len(colours) % len(PALETTE)])
        expected = {"ui-comments": label, "ui-color": colour, "ui-bold": "user-marked"}
        if name not in members or not _matches(_member(archive, name, XML_LIMIT), index + 1,
                                                expected):
            bad.append(index)
    return bad


def _compare(archive: ZipFile, digest: str, labels: list[object]) -> dict[str, object]:
    actual = _inventory(archive)
    count = len(labels)
    width = max(2, len(str(count)))
    names = [f"raw/{sid:0{width}d}_m.xml" for sid in range(1, count + 1)]
    review = _object(_member(archive, REPORT, REPORT_LIMIT))
    source_matches = (review.get("capture_sha256") == digest
                      and type(review.get("entry_count")) is int and review["entry_count"] == count)
    bad = _mismatches(archive, names, set(actual), labels)
    ok = source_matches and actual == names and not bad
    return {"status": "ok" if ok else "mismatch", "entry_count": count,
            "metadata_count": len(actual), "matched_count": count - len(bad),
            "source_matches": source_matches, "metadata_layout_matches": actual == names,
            "first_mismatch_indices": bad[:INDEX_LIMIT]}


def verify(har: Path, saz: Path) -> dict[str, object]:
    digest, labels = _capture(har)
    _regular(saz, ZIP_LIMIT)
    with saz.open("rb") as stream:
        _directory_budget(stream)
        with ZipFile(stream) as archive:
            return _compare(archive, digest, labels)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print('{"status":"error","code":"EXPECTED_FINAL_HAR_AND_SAZ"}')
        return 2
    try:
        result = verify(Path(argv[0]), Path(argv[1]))
    except Exception:
        # Parser and filesystem exceptions can contain private text and paths.
        print('{"status":"error","code":"UNREADABLE_OR_UNSUPPORTED"}')
        return 2
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
