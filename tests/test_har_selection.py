"""Synthetic selection, publication and independently checked source-index evidence."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from har2load import har_selection as selection
from har2load.domain import Har2LoadError

_PREFIX = b'\xef\xbb\xbf \r\n{"before":{"entries":[]}, "lo\\u0067":{"entr\\u0069es":['
_SUFFIX = b'], "pages": [ ] }, "after": "private capture" }\r\n'
_ENTRIES = (
    b'{"a":0}',
    b'{ "n":-0.1234567890123456789E+012, "str":"\\u03a9 ] , }", "params":[] }',
    '{"literal": "Ω"}'.encode(),
    b'{"request":{"headers":[{"name":"X","value":"1"},{"name":"X","value":"2"}]}}',
)
_SEP = b" \t,\r\n"
_SOURCE = _PREFIX + _SEP.join(_ENTRIES) + _SUFFIX
_LABEL = "private_reason"
_PLAN = "private-plan.json"
_HAR = "selected.har"
_MAP = "selection-map.json"
type Paths = tuple[Path, Path, Path]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _row(start: int, end: int, action: str) -> dict[str, object]:
    return {"start": start, "end": end, "action": action, "reason": _LABEL}


def _plan(rows: object) -> dict[str, object]:
    return {"schema_version": "1.0", "index_base": 0, "source_sha256": _sha(_SOURCE),
            "decisions": rows}


def _write(path: Path, obj: object) -> None:
    path.write_text(" \n" + json.dumps(obj, indent=1) + "\r\n", encoding="utf-8")


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    source, plan, dest = (tmp_path / name for name in ("private-source.har", _PLAN, "private-dir"))
    source.write_bytes(_SOURCE)
    _write(plan, _plan([_row(0, 0, "exclude"), _row(1, 3, "keep")]))
    return source, plan, dest


def _generate(paths: Paths) -> tuple[bytes, Path]:
    source, plan, dest = paths
    selection.select_har(source, plan, dest)
    return (dest / _HAR).read_bytes(), dest / _MAP


def test_repeated_foreign_js_serving_html_is_not_an_exclusion_rule(paths: Paths) -> None:
    source, plan, _ = paths
    entry = {"request": {"method": "GET", "url": "https://secondary.invalid/a.js"},
             "response": {"status": 200, "content": {"mimeType": "text/html", "text": "<p/>"}}}
    original = [{"request": {"method": "GET", "url": "https://primary.invalid/"}}, entry, entry]
    source.write_bytes(json.dumps({"log": {"entries": original}}).encode())
    _write(plan, _plan([_row(0, 0, "exclude"), _row(1, 2, "keep")]) |
           {"source_sha256": _sha(source.read_bytes())})
    rendered, receipt = _generate(paths)
    assert json.loads(rendered)["log"]["entries"] == [entry, entry]
    assert json.loads(receipt.read_bytes())["source_indices"] == [1, 2]


@pytest.mark.parametrize("mask", range(1, 1 << len(_ENTRIES)))
def test_each_nonempty_subset_preserves_tokens(paths: Paths, mask: int) -> None:
    source, plan, dest = paths
    kept = [i for i in range(len(_ENTRIES)) if mask & (1 << i)]
    _write(plan, _plan([_row(i, i, "keep" if i in kept else "exclude") for i in range(4)]))
    data, receipt = _generate(paths)
    assert data.startswith(_PREFIX) and data.endswith(_SUFFIX)
    assert [json.loads(_ENTRIES[i]) for i in kept] == json.loads(data)["log"]["entries"]
    assert all((_ENTRIES[i] in data) == (i in kept) for i in range(4))
    assert source.read_bytes() == _SOURCE
    assert len(kept) != len(_ENTRIES) or data == _SOURCE
    assert selection.verified_indices(source, dest, data) == (kept, _sha(_SOURCE),
                                                              _sha(receipt.read_bytes()))


def test_check_writes_nothing_and_reports_same_hashes(paths: Paths) -> None:
    source, plan, dest = paths
    original_plan = plan.read_bytes()
    result = selection.select_har(source, plan, None)
    assert set(source.parent.iterdir()) == {source, plan}
    assert all(s not in json.dumps(result) for s in (_LABEL, str(source.parent), "private capture"))
    check = result["data"]
    write = selection.select_har(source, plan, dest)["data"]
    assert isinstance(check, dict) and isinstance(write, dict)
    assert check | {"write_performed": True} == write and check["write_performed"] is False
    assert (check["kept_count"], check["excluded_count"], check["entry_count"]) == (3, 1, 4)
    assert check["map_sha256"] == _sha((dest / _MAP).read_bytes())
    assert check["selected_sha256"] == _sha((dest / _HAR).read_bytes())
    assert check["plan_sha256"] == _sha(original_plan) and original_plan == plan.read_bytes()
    assert set(dest.iterdir()) == {dest / _HAR, dest / _MAP}
    if os.name == "posix":
        assert all(not path.stat().st_mode & 0o077 for path in (dest, dest / _MAP, dest / _HAR))


@pytest.mark.parametrize("rows", [
    [], {}, [None], [_row(0, 3, "skip")], [_row(0, 2, "keep")], [_row(1, 3, "keep")],
    [_row(0, 3, "exclude")], [_row(0, 4, "keep")], [_row(-1, 3, "keep")],
    [_row(0, 0, "keep"), _row(0, 3, "keep")], [_row(1, 3, "keep"), _row(0, 0, "keep")],
    [_row(0, 0, "keep"), _row(2, 3, "keep")], [_row(0, 1, "keep"), _row(2, 1, "exclude")],
])
def test_invalid_ranges_never_publish(paths: Paths, rows: object) -> None:
    _reject_plan(paths, _plan(rows))


def _reject_plan(paths: Paths, doc: object) -> None:
    source, plan, dest = paths
    _write(plan, doc)
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, dest)
    assert not dest.exists() and source.read_bytes() == _SOURCE


@pytest.mark.parametrize(("key", "value"), [
    ("reason", ""), ("reason", "a" * 65), ("reason", "../local"), ("reason", "a\n"),
    ("reason", "non-ascii-Ω"), ("reason", {}), ("start", False), ("start", 0.0), ("end", "3"),
    ("action", ["keep"]), ("unexpected", True),
])
def test_strict_decision_fields(paths: Paths, key: str, value: object) -> None:
    _reject_plan(paths, _plan([_row(0, 3, "keep") | {key: value}]))


@pytest.mark.parametrize(("key", "value"), [
    ("source_sha256", "0" * 64), ("schema_version", 1.0), ("index_base", False),
    ("index_base", 0.0), ("index_base", 1), ("path", "../private-file"),
])
def test_strict_plan_fields(paths: Paths, key: str, value: object) -> None:
    _reject_plan(paths, _plan([_row(0, 3, "keep")]) | {key: value})


def test_duplicate_decoded_keys_refused(paths: Paths) -> None:
    source, plan, dest = paths
    plan.write_bytes(plan.read_bytes().replace(b'"reason":', b'"re\\u0061son":"ok","reason":'))
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, dest)
    assert not dest.exists()


def test_empty_source_cannot_produce_a_selection(paths: Paths) -> None:
    source, plan, dest = paths
    data = b'{"log":{"entries":[]}}'
    source.write_bytes(data)
    _write(plan, _plan([]) | {"source_sha256": _sha(data)})
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, dest)
    assert not dest.exists()


@pytest.mark.parametrize(("key", "value"), [
    ("source_sha256", "f" * 64), ("selected_sha256", "f" * 64), ("plan_sha256", "f" * 64),
    ("plan_utf8", "\ud800"), ("plan_utf8", "[]"), ("source_indices", [True, 2, 3]),
    ("source_indices", [1.0, 2, 3]), ("source_indices", [0, 1, 2]), ("source_indices", []),
    ("index_base", False), ("index_base", 0.0), ("schema_version", "1.1"),
    ("decisions", [_row(0, 3, "keep")]), ("har_path", "../../outside"),
    ("decisions", [_row(0, 0, "exclude") | {"reason": "other"}, _row(1, 3, "keep")]),
])
def test_tampered_map_rejected(paths: Paths, key: str, value: object) -> None:
    source, _, dest = paths
    data, receipt = _generate(paths)
    _write(receipt, json.loads(receipt.read_bytes()) | {key: value})
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data)


def test_har_evidence_cannot_be_substituted(paths: Paths) -> None:
    source, _, dest = paths
    data, receipt = _generate(paths)
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data + b"\n")
    (dest / _HAR).write_bytes(data + b"\n")
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data)
    # Even matching the on-disk HAR and its forged digest must fail exact regeneration.
    _write(receipt, json.loads(receipt.read_bytes()) | {"selected_sha256": _sha(data + b"\n")})
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data + b"\n")


def test_different_source_even_with_same_entries_rejected(paths: Paths) -> None:
    source, _, dest = paths
    data, _ = _generate(paths)
    source.write_bytes(_SOURCE + b"\r\n")
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data)


def test_audit_pins_exact_map_bytes_without_opening_original_plan(paths: Paths) -> None:
    source, plan, dest = paths
    data, receipt = _generate(paths)
    original_digest = _sha(receipt.read_bytes())
    plan.unlink()
    _write(receipt, json.loads(receipt.read_bytes()))
    assert _sha(receipt.read_bytes()) != original_digest
    assert selection.verified_indices(source, dest, data) == (
        [1, 2, 3], _sha(_SOURCE), _sha(receipt.read_bytes()))


def test_real_session_review_receives_original_indices(paths: Paths) -> None:
    source, plan, _ = paths
    entries = [{"response": {"cookies": [{"name": "private_name", "value": "private_value"}]}},
               {"request": {"cookies": [{"name": "private_name", "value": "private_value"}]}}]
    _write(source, {"log": {"entries": entries}})
    rows = [_row(0, 0, "exclude"), _row(1, 1, "keep")]
    _write(plan, _plan(rows) | {"source_sha256": _sha(source.read_bytes())})
    result = selection.select_har(source, plan, None)
    public = json.dumps(result)
    assert all(v not in public for v in ("private_name", "private_value", _LABEL))
    data = result["data"]
    assert isinstance(data, dict) and isinstance(review := data["session_review"], dict)
    assert review["examples"] == [
        {"evidence": "cookie_name", "excluded_index": 0, "later_kept_index": 1}]


def test_publish_map_last_and_no_resume(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    source, plan, dest = paths
    publish = selection.publish_new

    def interrupt(path: Path, data: bytes, *, prefix: str) -> None:
        if path.name == _MAP:
            assert (dest / _HAR).exists()
            raise Har2LoadError("SIMULATED", "Interrupted write.")
        publish(path, data, prefix=prefix)

    with monkeypatch.context() as patch:
        patch.setattr(selection, "publish_new", interrupt)
        with pytest.raises(Har2LoadError, match="Interrupted"):
            selection.select_har(source, plan, dest)
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, dest)
    assert {p.name for p in dest.iterdir()} == {_HAR}
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, (dest / _HAR).read_bytes())


@pytest.mark.parametrize("target", [_MAP, _HAR, "source", "directory", "ancestor"])
def test_linked_inputs_rejected(paths: Paths, target: str) -> None:
    source, _, dest = paths
    data, _ = _generate(paths)
    alias = dest.parent / "alias"
    if target in {_MAP, _HAR, "source"}:
        linked = source if target == "source" else dest / target
        linked.rename(alias)
        linked.symlink_to(alias)
    else:
        alias.symlink_to(dest if target == "directory" else dest.parent, target_is_directory=True)
        dest = alias if target == "directory" else alias / dest.name
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data)


def test_linked_destination_parent_and_hard_linked_plan_rejected(paths: Paths) -> None:
    source, plan, dest = paths
    alias = dest.parent / "alias"
    alias.symlink_to(dest.parent, target_is_directory=True)
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, alias / dest.name)
    alias.unlink()
    alias.hardlink_to(plan)
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, dest)
    assert not dest.exists()


def test_input_limits_in_check_and_audit(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    source, plan, dest = paths
    data, _ = _generate(paths)
    monkeypatch.setattr(selection, "_PLAN_LIMIT", 4)
    with pytest.raises(Har2LoadError):
        selection.select_har(source, plan, None)
    with pytest.raises(Har2LoadError):
        selection.verified_indices(source, dest, data)
    monkeypatch.setattr(selection, "_MAP_LIMIT", 4)
    with pytest.raises(Har2LoadError) as map_error:
        selection.verified_indices(source, dest, data)
    assert map_error.value.code == "INPUT_TOO_LARGE"
    monkeypatch.setattr(selection, "MAX_CAPTURE_BYTES", 4)
    with pytest.raises(Har2LoadError, match="Derived HAR"):
        selection.verified_indices(source, dest, data)


def test_structural_limits_apply_before_publication(paths: Paths) -> None:
    source, plan, dest = paths
    source.write_bytes(b'{"log":{"entries":[' + b"[" * 128 + b"0" + b"]" * 128 + b"]}}")
    _write(plan, _plan([_row(0, 0, "keep")]) | {"source_sha256": _sha(source.read_bytes())})
    with pytest.raises(Har2LoadError) as error:
        selection.select_har(source, plan, dest)
    assert error.value.code == "SELECTION_LIMIT" and not dest.exists()
