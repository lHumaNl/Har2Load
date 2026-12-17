"""Synthetic in-memory captures only; private views use pytest's temporary directory."""

import json
from pathlib import Path
from typing import Any

import pytest

from har2load import poll_suggestions as polls
from har2load.application import Application
from har2load.domain import Capture, Grouping, GroupingPolicy, Har2LoadError, JSONValue
from har2load.values import parse_json_text
from har2load.workspace import WorkspaceSnapshot

type Entry = dict[str, Any]
_REVISION = 7
_WORKSPACE = Path("unused-synthetic-workspace")


def _entry(name: str, second: int, state: JSONValue = None, code: int = 200) -> Entry:
    return {
        "startedDateTime": f"2026-01-01T00:00:{second:02d}Z", "time": 125,
        "request": {"method": "GET", "url": f"https://private.invalid/{name}?key=secret",
                    "headers": [{"name": "Cookie", "value": f"cookie{second}"},
                                {"name": "X-Mode", "value": "private-header"},
                                {"name": "Accept", "value": "application/json"}]},
        "response": {"status": code, "content": {"mimeType": "application/json",
                                                "text": json.dumps({"status": state})}},
    }


def _cycle(width: int = 1) -> list[Entry]:
    calls = [_entry("anchor", 0)]
    for state in (None, None, "success"):
        for i in range(width):
            calls.append(_entry(str(i), len(calls), state if i == width - 1 else "initial"))
    return calls


def _app(monkeypatch: pytest.MonkeyPatch, entries: list[Entry], *, selected: bool = False,
         legacy: bool = False) -> Application:
    app = Application()
    capture = app.importer.parse(json.dumps({"log": {"entries": entries}}).encode())
    policy = GroupingPolicy.LEGACY_TIMESTAMP if legacy else GroupingPolicy.HAR_INDEX
    grouping = app.grouper.group(capture, policy=policy)
    selections: list[JSONValue] = []
    if selected:
        selections.append({"exchange_id": capture.exchanges[1].id,
                           "location": "/request/postData/params", "representation": "text"})
    snapshot = WorkspaceSnapshot("synthetic", _REVISION, capture.sha256, capture.raw_bytes,
                                 {"representation_selections": selections})

    def load(path: Path, revision: int) -> tuple[WorkspaceSnapshot, Capture, Grouping]:
        assert path == _WORKSPACE and revision == _REVISION
        return snapshot, capture, grouping

    monkeypatch.setattr(app, "_load", load)
    return app


def _data(app: Application, index: int | None = None, output: Path | None = None) -> Entry:
    result = polls.suggest_polling(app, _WORKSPACE, _REVISION, index=index, output=output)
    assert result["operation"] == "suggest.polling" and result["scenario_revision"] == _REVISION
    data = result["data"]
    assert isinstance(data, dict) and data["write_performed"] is (output is not None)
    assert not data["workspace_changed"] and data["execution"] == "not_run"
    return data


@pytest.mark.parametrize("width", range(1, 9))
def test_private_hypothesis_and_compact_preview(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, width: int,
) -> None:
    app = _app(monkeypatch, _cycle(width))
    summary = _data(app)
    out = tmp_path / "report"
    saved = _data(app, 1, out)
    assert saved["preview"] == summary["preview"] and not saved["partial"]
    assert "success" not in json.dumps(saved) and "hypothesis" not in json.dumps(summary)
    doc = json.loads(out.read_bytes())
    assert doc["contains_sensitive_data"] and doc["candidate_count"] == 1
    assert not any(token in out.read_text() for token in ("secret", "private", "cookie", '"ex_'))
    row, = doc["candidates"]
    assert row["attempts"] == 3 and "possible_periodic_background" in row["uncertainty"]
    assert row["hypothesis"] == {
        "name": "poll1", "start": 1, "end": 3 * width,
        "requests_per_attempt": width, "max_attempts": 30, "delay_ms": 875,
        "until": {"source": "response_json", "path": "$.status",
                  "operator": "equals", "value": "success"}}


def test_no_overwrite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, _cycle())
    out = tmp_path / "report"
    _data(app, 1, out)
    with pytest.raises(Har2LoadError, match="new file"):
        _data(app, 1, out)


def test_root_json_null_to_terminal_scalar(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    entries = _cycle()
    for entry, state in zip(entries[1:], [None, None, "done"], strict=True):
        entry["response"]["content"]["text"] = json.dumps(state)
    out = tmp_path / "report"
    _data(_app(monkeypatch, entries), output=out)
    until = json.loads(out.read_bytes())["candidates"][0]["hypothesis"]["until"]
    assert until == {"source": "response_json", "operator": "equals", "path": "$", "value": "done"}


@pytest.mark.parametrize("key, value, safe", [
    ("state", "DONE", True), ("ready", True, True), ("isFinished", False, True),
    ("status", "Secret", False), ("status", "b984a1", False), ("status", 987654, False),
    ("token", "success", False), ("privateKey", True, False), ("status", None, False),
])
def test_only_safe_paths_and_states(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                    key: str, value: JSONValue, safe: bool) -> None:
    entries = _cycle()
    for entry, state in zip(entries[1:], [None, None, value], strict=True):
        body = {"data": {key: state}, "session": "never-export", "id": "secret-id"}
        entry["response"]["content"]["text"] = json.dumps(body)
    out = tmp_path / "report"
    _data(_app(monkeypatch, entries), output=out)
    row, = json.loads(out.read_bytes())["candidates"]
    assert not any(text in json.dumps(row) for text in
                   ("never-export", "secret-id", "Secret", "b984a1", "987654", "privateKey"))
    if safe:
        assert row["hypothesis"]["until"]["path"] == f"$.data.{key}"
        assert row["hypothesis"]["until"]["value"] == value
    else:
        assert row["hypothesis"]["until"] is None
        assert "choose_terminal_condition" in row["uncertainty"]


@pytest.mark.parametrize("earlier", [{"status": "success"}, {}, {"status": ["pending"]}])
def test_missing_or_previously_terminal_is_not_a_condition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: Entry,
) -> None:
    entries = _cycle()
    entries[1]["response"]["content"]["text"] = json.dumps(earlier)
    out = tmp_path / "report"
    _data(_app(monkeypatch, entries), output=out)
    assert json.loads(out.read_bytes())["candidates"][0]["hypothesis"]["until"] is None


def test_ambiguous_and_invalid_fields_require_review(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _cycle()
    for entry in entries[1:-1]:
        entry["response"]["content"]["text"] = '{"status":null,"done":false}'
    entries[-1]["response"]["content"]["text"] = '{"status":"DONE","done":true}'
    row, = _data(_app(monkeypatch, entries))["preview"]
    assert row["evidence"]["safe_state_count"] == 2
    assert "choose_terminal_condition" in row["uncertainty"]
    entries[-1]["response"]["content"]["text"] = '{"status":"DONE","status":"failed"}'
    summary = _data(_app(monkeypatch, entries))
    assert summary["skipped"] == {"JSON_INVALID": 1} and summary["partial"]
    assert "choose_terminal_condition" in summary["preview"][0]["uncertainty"]


def test_http_error_is_not_a_success_condition(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _cycle()
    entries[-1]["response"]["status"] = 500
    row, = _data(_app(monkeypatch, entries))["preview"]
    assert row["evidence"]["response_code_changed"]
    assert "choose_terminal_condition" in row["uncertainty"]


def test_code_without_json_and_missing_timing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    entries = _cycle()
    for entry in entries:
        del entry["time"], entry["response"]["content"]
    entries[-1]["response"]["status"] = 204
    out = tmp_path / "report"
    summary = _data(_app(monkeypatch, entries), output=out)
    assert "204" not in json.dumps(summary["preview"])
    row, = json.loads(out.read_bytes())["candidates"]
    assert row["hypothesis"]["until"] == {
        "source": "response_code", "operator": "equals", "value": 204}
    assert row["delay_ms"] is None and "missing_timing" in row["uncertainty"]
    assert row["evidence"]["missing_gaps"] == 3 and not row["evidence"]["json_available"]


def test_delay_includes_anchor_and_excludes_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _cycle()
    entries[1]["time"] = 2000
    entries[2]["time"] = 375
    row, = _data(_app(monkeypatch, entries))["preview"]
    assert row["delay_ms"] == 750
    assert row["evidence"]["unusable_gaps"] == 1
    assert row["evidence"]["positive_gaps"] == 2


@pytest.mark.parametrize("change", [
    {"url": "https://private.invalid/0?key=other"}, {"method": "POST", "bodySize": 0},
    {"headers": [{"name": "X-Mode", "value": "different"}]}, {"bodySize": 1},
    {"postData": {"text": "row-a"}}, {"postData": {"text": "opaque", "encoding": "unknown"}},
    {"queryString": [{"name": "key", "value": "different"}]},
])
def test_request_must_match(monkeypatch: pytest.MonkeyPatch, change: Entry) -> None:
    entries = _cycle()[:3]
    entries[-1]["request"].update(change)
    assert _data(_app(monkeypatch, entries))["candidate_count"] == 0


def test_header_normalization_keeps_duplicate_order(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _cycle()[:3]
    headers = entries[-1]["request"]["headers"]
    headers.reverse()
    headers[0]["name"] = "ACCEPT"
    assert _data(_app(monkeypatch, entries))["candidate_count"] == 1
    duplicate = {"name": "accept", "value": "other"}
    headers.insert(0, duplicate)
    entries[1]["request"]["headers"].append(duplicate)
    assert _data(_app(monkeypatch, entries))["candidate_count"] == 0


def test_selected_pairs_replace_discarded_query(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = _cycle()[:3]
    for i, entry in enumerate(entries[1:]):
        entry["request"].update(url=f"https://private.invalid/job?discard={i}",
                                queryString=[{"name": "id", "value": "task"}])
    app = _app(monkeypatch, entries)
    snap, capture, _ = app._load(_WORKSPACE, _REVISION)
    snap.scenario["representation_selections"] = [
        {"exchange_id": e.id, "location": "/request/queryString", "representation": "queryString"}
        for e in capture.exchanges[1:]]
    assert _data(app)["candidate_count"] == 1


def test_selected_post_text_not_raw_params_or_varying_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entries = _cycle()[:3]
    for entry in entries[1:]:
        entry["request"].update(method="POST", postData={"mimeType": "application/json",
                                                        "text": '{"row":"first"}'})
    entries[1]["request"]["postData"]["params"] = []
    unresolved = _data(_app(monkeypatch, entries))
    assert unresolved["partial"] and not unresolved["candidate_count"]
    assert _data(_app(monkeypatch, entries, selected=True))["candidate_count"] == 1
    entries[-1]["request"]["postData"]["text"] = '{"row":"second"}'
    assert not _data(_app(monkeypatch, entries, selected=True))["candidate_count"]


def test_longest_cycle_and_no_sliding_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [_entry(name, i) for i, name in enumerate("ZAABAABAABCDDDDD")]
    app = _app(monkeypatch, entries)
    rows = _data(app)["preview"]
    assert [(r["start"], r["end"], r["requests_per_attempt"]) for r in rows] == [
        (1, 9, 3), (11, 15, 1)]
    assert not _data(app, 10)["candidate_count"]
    assert _data(app, 12)["preview"][0]["attempts"] == 4
    assert not _data(_app(monkeypatch, _cycle(9)))["candidate_count"]


@pytest.mark.parametrize("index", [0, -1, 4, True])
def test_reject_invalid_start(monkeypatch: pytest.MonkeyPatch, index: int) -> None:
    with pytest.raises(Har2LoadError, match="anchor"):
        _data(_app(monkeypatch, _cycle()), index)


def test_legacy_reordered_capture_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(Har2LoadError, match="HAR order"):
        _data(_app(monkeypatch, _cycle()[::-1], legacy=True))


@pytest.mark.parametrize("limit", ["_MAX_COMPARISONS", "_MAX_EXCHANGES", "_MAX_BYTES"])
def test_no_terminal_at_budget_cutoff(monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    monkeypatch.setattr(polls, limit, 2)
    summary = _data(_app(monkeypatch, _cycle()))
    assert summary["partial"] and summary["limit_reached"] and not summary["candidate_count"]


def test_no_repeated_json_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [_entry("same", i) for i in range(50)]
    calls = 0

    def count(text: str) -> JSONValue:
        nonlocal calls
        calls += 1
        return parse_json_text(text)

    monkeypatch.setattr(polls, "parse_json_text", count)
    summary = _data(_app(monkeypatch, entries))
    assert summary["candidate_count"] == 1 and calls == len(entries) - 1
    assert "check_max_attempts" in summary["preview"][0]["uncertainty"]


def test_preview_is_not_a_coverage_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [_entry("anchor", 0)] + [_entry(str(i // 2), i) for i in range(46)]
    app = _app(monkeypatch, entries)
    summary = _data(app)
    assert summary["preview_truncated"] and not summary["partial"]
    assert summary["candidate_count"] == 23 and len(summary["preview"]) == 20
    monkeypatch.setattr(polls, "_MAX_CANDIDATES", 4)
    limited = _data(app)
    assert limited["candidate_count"] == 4 and limited["partial"] and limited["limit_reached"]
