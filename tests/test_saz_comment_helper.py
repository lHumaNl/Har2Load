"""Offline synthetic contract for the standalone final HAR/SAZ annotation check."""

import hashlib
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from har2load.saz_export import export_saz
from tests.test_export_saz import entry, save

SCRIPT = Path(__file__).resolve().parents[1] / "skills/har2load/scripts/verify_saz_comments.py"
REPORT = "har2load-review.json"
FIRST, LAST = "  PRIVATE α & <é>  ", "PRIVATE e\u0301"
Members = list[tuple[str, bytes]]


def _run(*paths: Path, code: int) -> dict[str, object]:
    result = subprocess.run([sys.executable, "-I", SCRIPT, *paths], capture_output=True, timeout=10)
    assert result.stderr == b"" and result.returncode == code
    data = json.loads(result.stdout)
    assert "PRIVATE" not in json.dumps(data, ensure_ascii=False)
    assert all(str(path.parent) not in result.stdout.decode() for path in paths)
    return data


def _xml(sid: int, label: str, colour: str, *, extra_flag: bool = False) -> bytes:
    root = ET.Element("Session", SID=str(sid))
    flags = ET.SubElement(root, "SessionFlags")
    for key, value in (("ui-comments", label), ("ui-color", colour), ("ui-bold", "user-marked")):
        ET.SubElement(flags, "SessionFlag", N=key, V=value)
    if extra_flag:
        ET.SubElement(flags, "SessionFlag", N="ui-comments", V=label)
    return ET.tostring(root, encoding="utf-8")


def _fixture(tmp_path: Path, final: dict[str, object] | None = None) -> tuple[Path, Members]:
    har = tmp_path / "PRIVATE final.har"
    rows = [{"comment": FIRST}, {"comment": LAST} if final is None else final]
    har.write_bytes(json.dumps({"log": {"entries": rows}}, ensure_ascii=False).encode())
    report = {"capture_sha256": hashlib.sha256(har.read_bytes()).hexdigest(), "entry_count": 2}
    return har, [(REPORT, json.dumps(report).encode()), ("raw/01_m.xml", _xml(1, FIRST, "Red")),
                 ("raw/02_m.xml", _xml(2, LAST, "Blue"))]


def _archive(tmp_path: Path, members: Members) -> Path:
    saz = tmp_path / "PRIVATE review.saz"
    with ZipFile(saz, "w", compression=ZIP_DEFLATED) as archive:
        for name, raw in members:
            archive.writestr(name, raw)
    return saz


def test_real_export_unicode_repeat_palette_wrap_and_read_only(tmp_path: Path) -> None:
    labels = [FIRST, LAST, FIRST, "Private 3", "Private 4", "Private 5", "Private 6", "Private 7"]
    har = save(tmp_path, [entry(i) | {"comment": label} for i, label in enumerate(labels)])
    saz = tmp_path / "PRIVATE archive.saz"
    export_saz(har, saz)
    before = {path: path.read_bytes() for path in tmp_path.iterdir()}
    assert _run(har, saz, code=0) == {
        "status": "ok", "entry_count": 8, "metadata_count": 8, "matched_count": 8,
        "source_matches": True, "metadata_layout_matches": True, "first_mismatch_indices": [],
    }
    assert before == {path: path.read_bytes() for path in tmp_path.iterdir()}


@pytest.mark.parametrize("meta", [
    _xml(2, "PRIVATE é", "Blue"), _xml(1, LAST, "Blue"), _xml(2, LAST, "Gold"),
    _xml(2, LAST, "Blue", extra_flag=True), _xml(2, LAST, "Blue").replace(b"user-marked", b"no"),
    _xml(2, LAST, "Blue").replace(b"ui-comments", b"ui-customcolumn"),
    b"<!DOCTYPE Session>" + _xml(2, LAST, "Blue"),
])
def test_last_row_is_checked_exactly(tmp_path: Path, meta: bytes) -> None:
    har, members = _fixture(tmp_path)
    members[-1] = (members[-1][0], meta)
    result = _run(har, _archive(tmp_path, members), code=1)
    assert result["matched_count"] == 1 and result["first_mismatch_indices"] == [1]


@pytest.mark.parametrize(("final", "flag"), [
    ({"comment": ""}, ""), ({"comment": "\u2003 "}, "\u2003 "), ({"_comment_ru": LAST}, LAST),
    ({"comment": None}, "None"), ({"comment": 7}, "7"),
])
def test_only_nonblank_standard_comments_count(tmp_path: Path, final: dict[str, object],
                                               flag: str) -> None:
    har, members = _fixture(tmp_path, final)
    members[-1] = (members[-1][0], _xml(2, flag, "Blue"))
    assert _run(har, _archive(tmp_path, members), code=1)["first_mismatch_indices"] == [1]


def test_swapped_metadata_not_treated_as_a_set(tmp_path: Path) -> None:
    har, members = _fixture(tmp_path)
    report, (a, first), (b, last) = members
    swapped = [report, (a, last), (b, first)]
    assert _run(har, _archive(tmp_path, swapped), code=1)["first_mismatch_indices"] == [0, 1]


def test_metadata_layout_is_exact(tmp_path: Path) -> None:
    har, members = _fixture(tmp_path)
    report, a, b = members
    for wrong in ([report, a], [report, b, a], [*members, ("raw/002_m.xml", b[1])]):
        assert _run(har, _archive(tmp_path, wrong), code=1)["metadata_layout_matches"] is False


@pytest.mark.parametrize("which", [0, 2])
def test_duplicate_member_is_ambiguous(tmp_path: Path, which: int) -> None:
    har, members = _fixture(tmp_path)
    with pytest.warns(UserWarning, match="Duplicate name"):
        saz = _archive(tmp_path, [*members, members[which]])
    assert _run(har, saz, code=2)["status"] == "error"


@pytest.mark.parametrize("override", [
    {"capture_sha256": "PRIVATE"}, {"entry_count": 1}, {"entry_count": 2.0},
])
def test_report_must_pin_source(tmp_path: Path, override: dict[str, object]) -> None:
    har, members = _fixture(tmp_path)
    report = json.loads(members[0][1]) | override
    members[0] = (REPORT, json.dumps(report).encode())
    assert _run(har, _archive(tmp_path, members), code=1)["source_matches"] is False


def test_many_mismatches_have_bounded_indices(tmp_path: Path) -> None:
    har, members = _fixture(tmp_path)
    rows = [{"comment": FIRST}] * 20
    har.write_bytes(json.dumps({"log": {"entries": rows}}).encode())
    report = {"capture_sha256": hashlib.sha256(har.read_bytes()).hexdigest(), "entry_count": 20}
    result = _run(har, _archive(tmp_path, [(REPORT, json.dumps(report).encode()), members[1]]),
                  code=1)
    assert result["matched_count"] == 1 and result["first_mismatch_indices"] == list(range(1, 9))


@pytest.mark.parametrize("extra", [
    ("raw/02_m.xml", b" " * (64 * 1024 + 1)), ("../PRIVATE_m.xml", b"PRIVATE"),
    ("raw/02_m.xml", b"<PRIVATE"), (REPORT, b'{"PRIVATE":'),
])
def test_value_free_errors(tmp_path: Path, extra: tuple[str, bytes]) -> None:
    har, members = _fixture(tmp_path)
    members = [(name, raw) for name, raw in members if name != extra[0]]
    assert _run(har, _archive(tmp_path, [*members, extra]), code=2)["status"] == "error"


@pytest.mark.parametrize(("large_har", "limit_mib"), [(True, 64), (False, 144)])
def test_oversized_file_is_rejected(tmp_path: Path, large_har: bool, limit_mib: int) -> None:
    har, members = _fixture(tmp_path)
    saz = _archive(tmp_path, members)
    with (har if large_har else saz).open("ab") as stream:
        stream.truncate(limit_mib * 1024 * 1024 + 1)
    assert _run(har, saz, code=2)["status"] == "error"
