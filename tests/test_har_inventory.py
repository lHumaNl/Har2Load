"""Synthetic, offline evidence for private inventory and explicit compact decisions."""

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from har2load import har_inventory, har_selection
from har2load.domain import Har2LoadError
from har2load.har_inventory import inventory, prepare_selection

type Doc = dict[str, Any]
type Paths = tuple[Path, Path, Path]
_KEEP = {"action": "keep", "reason": "Private_business"}
_EXCLUDE = {"action": "exclude", "reason": "Private_assets"}
_HOST = "https://example.invalid:8443"
_URL = "https://hidden-user:hidden-pass@example.invalid:8443/route?key=hidden-query#hidden-frag"
_STEP = "Private step Ω"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, doc: object) -> None:
    path.write_bytes(json.dumps(doc).encode() + b"\n")


def _capture(path: Path, entries: list[object]) -> None:
    _write(path, {"log": {"entries": entries}})


def _business() -> Doc:
    pair = {"name": "key", "value": "hidden-param"}
    return {
        "comment": _STEP, "_resourceType": "XHR",
        "request": {"method": "POST", "url": _URL, "queryString": [pair, pair],
                    "headers": [{"name": "cOokIe", "value": "hidden-cookie"}],
                    "postData": {"params": [pair], "text": "hidden-request"}},
        "response": {"status": 302, "redirectURL": "/next?secret=hidden-redirect",
                     "cookies": [{"name": "hidden-name", "value": "hidden-cookie"}],
                     "headers": [{"name": "hidden-header", "value": "hidden-value"}],
                     "content": {"mimeType": "application/json; param=hidden-parameter",
                                 "text": "hidden-response"}},
    }


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    source, plan, target = (tmp_path / name for name in ("in.har", "plan.json", "new.json"))
    asset = {"request": {"method": "GET", "url": _HOST + "/asset.js"},
             "response": {"status": 200, "content": {"mimeType": "text/html", "text": ""}}}
    another = _business()
    another["request"]["url"] = _HOST + "/route?key=hidden-other"
    _capture(source, [_business(), another, asset, _business(), asset])
    _write(plan, _plan(source))
    return source, plan, target


def _plan(source: Path) -> Doc:
    return {"schema_version": "1.0", "index_base": 0, "source_sha256": _sha(source),
            "default": _EXCLUDE, "rules": [_KEEP | {"indices": [3, [0, 1]]}]}


def test_private_inventory_and_reviewable_ranges(paths: Paths) -> None:
    source, _, output = paths
    result = inventory(source, output)
    doc = json.loads(output.read_bytes())
    assert result["operation"] == "inventory"
    assert "hidden-" not in output.read_text()
    assert doc["source_sha256"] == _sha(source) and doc["entry_count"] == 5
    assert [(r["index"], r["route_count"]) for r in doc["entries"]] == [
        (0, 3), (1, 3), (2, 2), (3, 3), (4, 2)]
    assert doc["categories"] == [
        {"category": "xhr", "count": 3, "indices": [[0, 1], 3]},
        {"category": "document", "count": 2, "indices": [2, 4]}]
    assert doc["routes"][0] == {"method": "POST", "origin": _HOST, "route": "/route",
                                "indices": [[0, 1], 3], "count": 3}
    assert doc["entries"][2]["response_body"] == "empty"
    _check_business(doc["entries"][0])


def _check_business(row: Doc) -> None:
    assert row["method"] == "POST" and row["comment"] == _STEP
    assert row["origin"] == _HOST and row["route"] == "/route"
    assert row["mime"] == "application/json" and row["status"] == 302
    assert row["redirect"] and row["request_cookie"] and row["response_cookie"]
    assert row["query_keys"] == ["key", "key"] and row["form_keys"] == ["key"]
    assert row["request_body"] == row["response_body"] == "present"
    assert "SIZE_UNKNOWN" in row["body_issues"]


def test_draft_is_pinned_neutral_and_not_an_executable_plan(paths: Paths) -> None:
    source, _, output = paths
    draft = output.with_name("draft.json")
    result = inventory(source, output, draft=draft)
    public = json.dumps(result)
    assert all(v not in public for v in ("Private", "hidden-", "example.invalid", str(source)))
    data = result["data"]
    assert isinstance(data, dict) and data["output_sha256"] == _sha(output)
    assert data["draft_sha256"] == _sha(draft) and data["source_sha256"] == _sha(source)
    assert json.loads(draft.read_bytes()) == {
        "schema_version": "1.0", "index_base": 0, "entry_count": 5, "source_sha256": _sha(source),
        "rules": [{"action": None, "reason": "", "indices": []}]}
    for action in (prepare_selection, har_selection.select_har):
        with pytest.raises(Har2LoadError):
            action(source, draft, None)
    if os.name == "posix":
        assert all(not path.stat().st_mode & 0o077 for path in (draft, output))


def test_invalid_urls_external_content_and_non_objects_preserve_indices(paths: Paths) -> None:
    source, _, output = paths
    response = {"headers": [{"name": "SET-cookie", "value": "hidden-cookie"}],
                "content": {"_file": "hidden-ref", "mimeType": "image/png"}}
    urls = ["https://[hidden-invalid", "data:text/plain,hidden-data", "https://x:bad/hidden-path"]
    _capture(source, [None, *[{"request": {"url": url}, "response": response} for url in urls]])
    inventory(source, output)
    data = json.loads(output.read_bytes())
    assert "hidden-" not in output.read_text() and not data["routes"]
    assert [r["index"] for r in data["entries"]] == [0, 1, 2, 3]
    assert data["entries"][0]["response_body"] == "unavailable"
    for row in data["entries"][1:]:
        assert row["route"] is row["origin"] is row["route_count"] is None
        assert row["response_cookie"] and row["category"] == "image"
        assert row["response_body"] == "external" and "EXTERNAL_CONTENT" in row["body_issues"]


def test_check_matches_published_plan_accepted_by_existing_selector(paths: Paths) -> None:
    source, plan, target = paths
    result = prepare_selection(source, plan, None)
    assert result["operation"] == "select.plan" and not target.exists()
    assert set(target.parent.iterdir()) == {source, plan}
    assert all(s not in json.dumps(result) for s in ("Private", "hidden-", str(plan)))
    check = result["data"]
    write = prepare_selection(source, plan, target)["data"]
    assert isinstance(check, dict) and isinstance(write, dict) and check["write_performed"] is False
    assert check | {"write_performed": True} == write
    assert write["plan_sha256"] == _sha(target) and write["compact_sha256"] == _sha(plan)
    assert (write["entry_count"], write["kept_count"], write["excluded_count"]) == (5, 3, 2)
    assert set(target.parent.iterdir()) == {source, plan, target}
    selected = har_selection.select_har(source, target, None)["data"]
    assert isinstance(selected, dict) and selected["plan_sha256"] == write["plan_sha256"]
    assert selected["kept_count"] == write["kept_count"]
    if os.name == "posix":
        assert not target.stat().st_mode & 0o077


def test_complete_rules_without_default_preserve_adjacent_distinct_reasons(paths: Paths) -> None:
    source, plan, target = paths
    doc = _plan(source)
    del doc["default"]
    other = {"action": "keep", "reason": "Separate"}
    doc.update(entry_count=5, rules=[_KEEP | {"indices": [1, 0]}, other | {"indices": [[2, 2]]},
                                     _EXCLUDE | {"indices": [[3, 4]]}])
    _write(plan, doc)
    prepare_selection(source, plan, target)
    assert json.loads(target.read_bytes()) == {
        "schema_version": "1.0", "source_sha256": _sha(source), "index_base": 0,
        "decisions": [_KEEP | {"start": 0, "end": 1}, other | {"start": 2, "end": 2},
                      _EXCLUDE | {"start": 3, "end": 4}]}


def test_explicit_keep_default_keeps_everything(paths: Paths) -> None:
    source, plan, target = paths
    _write(plan, _plan(source) | {"default": _KEEP, "rules": []})
    prepare_selection(source, plan, target)
    assert json.loads(target.read_bytes())["decisions"] == [_KEEP | {"start": 0, "end": 4}]


@pytest.mark.parametrize("override", [
    {"schema_version": 1}, {"entry_count": False}, {"entry_count": 5.0}, {"entry_count": 4},
    {"source_sha256": "0" * 64}, {"index_base": False}, {"index_base": 0.0}, {"index_base": 1},
    {"url": "hidden-filter"}, {"default": None}, {"default": _EXCLUDE | {"indices": []}},
    {"default": {"reason": "only"}}, {"default": _EXCLUDE | {"reason": "a" * 65}},
    {"rules": []}, {"rules": True}, {"rules": [None]}, {"rules": [_KEEP]},
    {"rules": [_KEEP | {"indices": [1], "action": "drop"}]},
    {"rules": [_KEEP | {"indices": [1], "reason": "../example"}]},
    {"rules": [_KEEP | {"indices": [1], "reason": ["invalid"]}]},
    {"rules": [_KEEP | {"indices": [1], "where": "hidden-predicate"}]},
    {"rules": [_KEEP | {"indices": [1]}, _EXCLUDE | {"indices": [[0, 1]]}]},
])
def test_invalid_documents_never_publish(paths: Paths, override: Doc) -> None:
    _reject(paths, _plan(paths[0]) | override)


def _reject(paths: Paths, doc: Doc) -> None:
    source, plan, target = paths
    _write(plan, doc)
    before = _sha(source), _sha(plan)
    with pytest.raises(Har2LoadError) as error:
        prepare_selection(source, plan, target)
    assert "hidden-" not in str(error.value) and not target.exists()
    assert (_sha(source), _sha(plan)) == before


@pytest.mark.parametrize("indices", [
    None, 1, [], [True], [False], [0.0], ["1"], [-1], [5], [1, 1], [[0, 2], 2], [[2, 1]],
    [[0]], [[0, 1, 2]], [[False, 1]], [[0, True]], [[0, 1.0]], [[0, 10**30]], [{"start": 1}],
])
def test_strict_indices_and_inclusive_overlap(paths: Paths, indices: object) -> None:
    _reject(paths, _plan(paths[0]) | {"rules": [_KEEP | {"indices": indices}]})


def test_no_implicit_default_or_stale_source(paths: Paths) -> None:
    source, plan, target = paths
    doc = _plan(source)
    del doc["default"]
    _reject(paths, doc)
    _write(plan, _plan(source))
    source.write_bytes(source.read_bytes() + b"\r\n")
    with pytest.raises(Har2LoadError) as error:
        prepare_selection(source, plan, target)
    assert error.value.code == "SELECTION_MISMATCH" and not target.exists()


def test_duplicate_decoded_rule_keys(paths: Paths) -> None:
    source, plan, target = paths
    plan.write_bytes(plan.read_bytes().replace(b'"rules":', b'"rul\\u0065s":[],"rules":'))
    with pytest.raises(Har2LoadError):
        prepare_selection(source, plan, target)
    assert not target.exists()


def test_empty_har_inventory_but_no_possible_selection(paths: Paths) -> None:
    source, plan, target = paths
    _capture(source, [])
    output = target.with_name("empty.json")
    inventory(source, output)
    assert json.loads(output.read_bytes())["entries"] == []
    _reject(paths, _plan(source) | {"default": _KEEP, "rules": []})


def test_no_input_aliases_overwrites_or_clashing_destinations(paths: Paths) -> None:
    source, plan, target = paths
    before = _sha(source), _sha(plan)
    for existing in (source, plan):
        with pytest.raises(Har2LoadError):
            prepare_selection(source, plan, existing)
        with pytest.raises(Har2LoadError):
            inventory(source, existing, draft=target)
    for collision in (source, plan, target, target.with_name(target.name.upper())):
        with pytest.raises(Har2LoadError):
            inventory(source, target, draft=collision)
    assert not target.exists() and before == (_sha(source), _sha(plan))


def test_linked_inputs_and_destination_parent(paths: Paths) -> None:
    source, plan, target = paths
    alias = target.with_name("alias")
    alias.symlink_to(target.parent, target_is_directory=True)
    with pytest.raises(Har2LoadError):
        inventory(source, target, draft=alias / "draft")
    with pytest.raises(Har2LoadError):
        prepare_selection(source, plan, alias / target.name)
    with pytest.raises(Har2LoadError):
        inventory(alias / source.name, target)
    target.with_name("hard").hardlink_to(plan)
    with pytest.raises(Har2LoadError):
        prepare_selection(source, plan, target)
    assert not target.exists()


def test_budgets_include_expanded_plan_before_publication(
    paths: Paths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, plan, target = paths
    monkeypatch.setattr(har_inventory, "_INVENTORY_LIMIT", 4)
    draft = target.with_name("draft")
    with pytest.raises(Har2LoadError, match="metadata size"):
        inventory(source, target, draft=draft)
    _write(plan, _plan(source) | {"rules": [_KEEP | {"indices": [0, 2, 4]}]})
    monkeypatch.setattr(har_selection, "_PLAN_LIMIT", plan.stat().st_size)
    with pytest.raises(Har2LoadError, match="Compiled plan"):
        prepare_selection(source, plan, target)
    assert not target.exists() and not draft.exists()
