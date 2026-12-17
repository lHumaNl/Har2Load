"""Synthetic in-memory captures only; no on-disk workspace or native runner."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from har2load import array_profile
from har2load.application import Application, initial_scenario
from har2load.array_profile import profile_array
from har2load.domain import Har2LoadError, JSONValue
from har2load.parameters import MAX_LOCATION_LENGTH
from har2load.scenario import ChangeSet
from har2load.workspace import WorkspaceSnapshot, WorkspaceStore

type _Row = dict[str, Any]
_URL = "https://example.invalid/"
_JSON = "application/json"
_FORM = "application/x-www-form-urlencoded"
_WORKSPACE = Path("unused-synthetic-workspace")


class _MemoryStore(WorkspaceStore):
    def __init__(self, initial: WorkspaceSnapshot) -> None:
        self.snapshots = {1: initial}

    def load(self, workspace: Path, revision: int | None = None) -> WorkspaceSnapshot:
        assert workspace == _WORKSPACE and revision is not None
        return self.snapshots[revision]


def _entry(response: str = "[]", **request: Any) -> _Row:
    return {"request": {"method": "GET", "url": _URL, **request},
            "response": {"status": 200, "content": {"mimeType": _JSON, "text": response}}}


def _post(text: str, media: str = _JSON, **request: Any) -> _Row:
    return _entry(method="POST", postData={"mimeType": media, "text": text}, **request)


def _app(*entries: _Row) -> Application:
    app = Application()
    raw = json.dumps({"log": {"entries": entries}}).encode()
    capture = app.importer.parse(raw)
    scenario = initial_scenario(capture, app.grouper.group(capture, 5.0))
    app.store = _MemoryStore(WorkspaceSnapshot("ws", 1, capture.sha256, raw, scenario,
                                               initial_scenario=scenario))
    return app


def _select(app: Application, *selections: tuple[int, str, str]) -> None:
    initial, capture, grouping = app._load(_WORKSPACE, 1)
    operations: list[JSONValue] = [
        {"op": "resolve_representation", "exchange_id": capture.exchanges[i].id,
         "location": path, "representation": choice} for i, path, choice in selections]
    change: dict[str, JSONValue] = {
        "schema_version": "1.0", "change_id": "test", "base_revision": 1,
        "author": "fixture", "rationale": "Explicit synthetic decision", "operations": operations,
        "evidence": [{"exchange_id": capture.exchanges[0].id, "location": "/response"}]}
    model = app.editor.apply(initial.scenario, capture, grouping, ChangeSet.parse(change))
    assert isinstance(app.store, _MemoryStore)
    app.store.snapshots[2] = WorkspaceSnapshot(
        "ws", 2, capture.sha256, capture.raw_bytes, model, history=({"change": change},),
        initial_scenario=initial.scenario, latest_revision=2)


def _view(app: Application, index: int = 0, pointer: str = "", revision: int = 1,
          output: Path | None = None) -> _Row:
    return profile_array(app, _WORKSPACE, revision, index, pointer, output=output)


def _file(app: Application, directory: Path, **options: Any) -> _Row:
    output = directory / "private.json"
    result = _view(app, output=output, **options)
    receipt = result["data"]
    assert receipt["write_performed"] and "fields" not in receipt and "matches" not in receipt
    assert receipt["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    document: _Row = json.loads(output.read_text())
    assert document["coverage"] == receipt["coverage"]
    assert document["operation"] == result["operation"] == "inspect-array"
    assert document["model_sha256"] == receipt["model_sha256"]
    assert document["capture_sha256"] == receipt["capture_sha256"]
    assert document["scenario_revision"] == result["scenario_revision"]
    return document


def test_recorded_presence_types_and_distinct_counts_do_not_leak_values() -> None:
    app = _app(_entry('{"a/~":[{"id":true,"x":null},{"id":1,"x":"private-text"},'
                      '{"id":1.00},{"id":"1","x":{}},{"id":null,"x":[]},{"id":null}]}'))
    result = _view(app, pointer="/a~1~0")
    assert "private-text" not in json.dumps(result)
    data = result["data"]
    assert data["contains_sensitive_data"] and data["redaction"] == "off"
    assert data["row_count"] == 6 and data["fields_omitted"] == 0
    required, optional = data["fields"]
    assert required["recorded_presence"] == "required" and required["missing_count"] == 0
    assert required["types"] == {"boolean": 1, "number": 2, "string": 1, "null": 2}
    assert required["distinct_scalar_count"] == 4 and required["duplicate_scalar_count"] == 2
    assert required["null_indices"] == [4, 5] and "scalar_groups" not in required
    assert optional["recorded_presence"] == "optional" and optional["present_count"] == 4
    assert optional["missing_indices"] == [2, 5] and optional["null_indices"] == [0]
    assert optional["scalar_count"] == 2 and optional["distinct_scalar_count"] == 2
    assert optional["types"] == {"null": 1, "string": 1, "array": 1, "object": 1}


def test_ordered_positions_keep_alternatives_without_cross_product(tmp_path: Path) -> None:
    source = _entry('[{"id":1,"tag":1},{"id":2},{"id":1},{"id":true}]', url=_URL + "?x=1")
    app = _app(_post("2"), source, _post('{"a/~":[2,1.00,true,1,"1"]}'), _post("2"))
    doc = _file(app, tmp_path, index=1)
    field, tag = doc["fields"]
    assert field["matched_row_indices"] == [0, 1, 2, 3] and field["match_count"] == 5
    assert field["ambiguous_matched_row_count"] == 2 and tag["ambiguous_matched_row_count"] == 1
    group = field["scalar_groups"][0]
    assert group == {"group_id": 0, "row_indices": [0, 2], "match_count": 2,
                     "type": "number", "source_count": 3}
    assert tag["scalar_groups"][0]["group_id"] == group["group_id"]
    matches = doc["matches"]
    assert [m["index"] for m in matches] == [2, 2, 2, 2, 3]
    assert [m["group_id"] for m in matches] == [1, 0, 2, 0, 1]
    assert [m["location"]["pointer"] for m in matches] == [
        "/a~1~0/0", "/a~1~0/1", "/a~1~0/2", "/a~1~0/3", ""]
    assert [m["ambiguous"] for m in matches] == [False, True, False, True, False]
    assert doc["coverage"]["ambiguous_match_count"] == 2


def test_exact_decimal_and_temporal_evidence_are_independent(tmp_path: Path) -> None:
    source = _entry('[{"id":9007199254740993},{"id":9007199254740992}]')
    source.update(startedDateTime="2026-01-01T00:00:02Z", time=20)
    later = _post('[9007199254740993.0,9007199254740993.1]', "application/vnd.test+json")
    later.update(startedDateTime="2026-01-01T00:00:01Z", time=1)
    doc = _file(_app(source, later), tmp_path)
    assert doc["fields"][0]["matched_row_indices"] == [0]
    assert len(doc["matches"]) == 1 and doc["matches"][0]["temporal_status"] == "overlap"
    assert "9007199254740993" not in json.dumps(doc)


def test_parameters_are_ordered_strings_decoded_once_and_not_names(tmp_path: Path) -> None:
    app = _app(_entry('["private token","%20",1]'),
               _post("q=private+token&q=%2520", _FORM, url=_URL + "?a=1&b=private%20token"),
               _entry(url=_URL + "?private+token=other"))
    doc = _file(app, tmp_path)
    assert "private token" not in json.dumps(doc)
    assert doc["coverage"]["status"] == "complete"
    assert doc["coverage"]["compared"] == {"request_query": 3, "request_form": 2}
    assert doc["fields"][0]["key"] is None
    assert doc["fields"][0]["matched_row_indices"] == [0, 1]
    assert [m["location"] for m in doc["matches"]] == [
        {"area": "request_query", "index": 1}, {"area": "request_form", "index": 0},
        {"area": "request_form", "index": 1}]


def test_conflicting_inputs_are_independent_and_only_selected_at_pinned_revision() -> None:
    params = [{"name": "q", "value": "selected"}]
    app = _app(_entry('[{"key":"selected"}]'),
               _entry(method="POST", url=_URL + "?q=other", queryString=params,
                      postData={"mimeType": _FORM, "text": "q=other", "params": params}),
               _post('{"key":"selected"}', queryString=params))
    _select(app, (1, "/request/queryString", "queryString"),
            (1, "/request/postData/params", "params"), (2, "/request/queryString", "url"))
    selected = _view(app, revision=2)
    assert selected["scenario_revision"] == 2
    coverage = selected["data"]["coverage"]
    assert coverage["status"] == "complete" and coverage["match_count"] == 3
    original = _view(app, revision=1)["data"]["coverage"]
    assert original["status"] == "partial" and original["match_count"] == 1
    assert original["skip_reasons"] == {"BINDING_REPRESENTATION_CONFLICT": 3}


def test_response_conflict_never_falls_back_to_raw_capture() -> None:
    source = _entry('[{"a":1}]')
    source["response"]["headers"] = [{"name": "Content-Type", "value": "application/octet-stream"}]
    app = _app(source)
    _select(app, (0, "/response/content/mimeType", "mimeType"))
    with pytest.raises(Har2LoadError) as caught:
        _view(app, revision=1)
    assert caught.value.code == "BINDING_REPRESENTATION_CONFLICT"
    assert _view(app, revision=2)["data"]["row_count"] == 1


def test_skips_do_not_suppress_other_inputs_or_disclose_values(tmp_path: Path) -> None:
    app = _app(_entry('[{"id":"private"}]'), _post('{"private":', url=_URL + "?x=private"),
               _post("private", "text/plain"), _entry(method="POST", bodySize=5),
               _post(json.dumps({"x" * MAX_LOCATION_LENGTH: "private", "a": "private"})),
               _post('"private"', url=_URL + "?q=%ZZ"))
    doc = _file(app, tmp_path)
    assert "private" not in json.dumps([doc["matches"], doc["skipped"]])
    assert [m["index"] for m in doc["matches"]] == [1, 4, 5]
    assert doc["coverage"]["status"] == "partial"
    assert doc["coverage"]["stop_reason"] is None
    assert [s["reason"] for s in doc["skipped"]] == [
        "JSON_INVALID", "UNSUPPORTED_MEDIA", "unscanned_unavailable", "LOCATION_TOO_LONG",
        "BINDING_TARGET_INVALID"]


def test_compact_preview_bounds_indices_and_fields_but_file_is_exact(tmp_path: Path) -> None:
    keys = {"key" + str(i): None for i in range(160)}
    app = _app(_entry(json.dumps([keys] + [{}] * 40)))
    result = _view(app)
    assert len(json.dumps(result, separators=(",", ":"))) < 65536
    assert result["truncated"] and result["continuation"] is None
    assert result["data"]["fields_omitted"] > 0
    field = result["data"]["fields"][0]
    assert field["indices_truncated"] and field["missing_count"] == 40
    assert field["missing_indices"] == list(range(1, 21))
    doc = _file(app, tmp_path)
    assert doc["fields_omitted"] == 0 and len(doc["fields"]) == len(keys)
    assert doc["fields"][-1]["missing_indices"] == list(range(1, 41))
    assert not doc["fields"][-1]["indices_truncated"]


def test_index_only_truncation_is_visible_even_with_complete_scan():
    result = _view(_app(_entry(json.dumps([{"key": None}] * 30))))
    assert not result["data"]["fields_omitted"] and result["truncated"]
    assert result["data"]["coverage"]["status"] == "complete"


@pytest.mark.parametrize(("budget", "reason"), [
    ("_MAX_MATCHES", "match_limit"), ("_MAX_REQUESTS", "request_limit"),
    ("_MAX_NODES", "node_limit"), ("_MAX_SCAN_BYTES", "text_limit"),
])
def test_partial_results_never_overstate_coverage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, budget: str, reason: str,
) -> None:
    monkeypatch.setattr(array_profile, budget, 1)
    app = _app(_entry("[1,1,2]"), _post("1"), _post("2"))
    doc = _file(app, tmp_path)
    coverage = doc["coverage"]
    assert coverage["status"] == "partial" and coverage["unknown_remainder"]
    assert coverage["stop_reason"] == reason and coverage["match_count"] == 1
    assert doc["fields"][0]["matched_row_indices"] == [0, 1]
    assert len(doc["matches"]) == 1 and doc["matches"][0]["source_count"] == 2


def test_many_equal_cells_and_consumers_remain_linear(tmp_path: Path) -> None:
    count = 500
    values = json.dumps([None] * count)
    doc = _file(_app(_entry(values), _post(values)), tmp_path)
    field = doc["fields"][0]
    assert field["matched_row_count"] == field["ambiguous_matched_row_count"] == count
    assert len(field["scalar_groups"]) == 1 and len(doc["matches"]) == count
    assert all(m["group_id"] == 0 and m["source_count"] == count for m in doc["matches"])


def test_empty_and_mixed_rows_are_not_silently_removed() -> None:
    empty = _view(_app(_entry()))["data"]
    assert empty["row_count"] == 0 and empty["fields"] == []
    mixed = _view(_app(_entry('[{"":1},null,[],{}]')))["data"]
    assert mixed["row_count"] == 4
    obj, other = mixed["fields"]
    assert obj["key"] == "" and obj["missing_indices"] == [1, 2, 3]
    assert other["key"] is None and other["missing_indices"] == [0, 3]
    assert other["null_indices"] == [1] and other["types"] == {"null": 1, "array": 1}


@pytest.mark.parametrize(("options", "code"), [
    ({"revision": True}, "REVISION_NOT_FOUND"), ({"revision": 0}, "REVISION_NOT_FOUND"),
    ({"index": False}, "EXCHANGE_NOT_FOUND"), ({"index": 1}, "EXCHANGE_NOT_FOUND"),
    ({"index": -1}, "EXCHANGE_NOT_FOUND"), ({"pointer": "/0"}, "JSON_ARRAY_REQUIRED"),
    ({"pointer": "/1"}, "LOCATION_NOT_FOUND"), ({"pointer": "x"}, "LOCATION_INVALID"),
])
def test_explicit_selection_validation(options: _Row, code: str) -> None:
    with pytest.raises(Har2LoadError) as caught:
        _view(_app(_entry('["private"]')), **options)
    assert caught.value.code == code and "private" not in str(caught.value)


def test_sparse_response_grid_is_rejected_before_publication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setattr(array_profile, "_MAX_CELLS", 3)
    output = tmp_path / "view.json"
    with pytest.raises(Har2LoadError) as caught:
        _view(_app(_entry('[{"a":1},{"b":1}]')), output=output)
    assert caught.value.code == "ARRAY_PROFILE_LIMIT" and not output.exists()


def test_private_export_never_overwrites(tmp_path: Path) -> None:
    app = _app(_entry("[1]"))
    output = tmp_path / "view.json"
    _view(app, output=output)
    prior = output.read_bytes()
    with pytest.raises(Har2LoadError) as caught:
        _view(app, output=output)
    assert caught.value.code == "VIEW_DESTINATION_EXISTS" and output.read_bytes() == prior
