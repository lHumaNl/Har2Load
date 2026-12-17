"""Proposals must be independently reviewable before any layout changes."""

import json

import pytest

from har2load.application import Application
from tests.test_full_exports import invoke
from tests.test_row_loop_delivery import _pairs, _plan


@pytest.mark.parametrize("kind", ["dense", "sparse", "two"])
def test_suggest_reusable_plan_and_verify_without_writes(tmp_path, capsys, kind):
    _, ws, path = (_pairs(tmp_path, capsys) if kind == "two"
                   else _plan(tmp_path, capsys, sparse=kind == "sparse"))
    args = ("suggest", "loops", "--workspace", ws, "--revision", 1)
    check = invoke(capsys, *args)["data"]
    assert check["candidate_count"] == 1 and not check["write_performed"]
    assert "roomAoid" not in json.dumps(check) and "photo" not in json.dumps(check)
    out = tmp_path / "candidates"
    invoke(capsys, *args, "--output", out)
    data = json.loads(out.read_bytes())
    candidate, = data["candidates"]
    assert candidate["row_count"] == 3
    assert candidate["requests_per_row"] == (2 if kind == "two" else 1)
    proposal = candidate["proposal"]
    assert proposal["producer"] == 0 and proposal["start"] == 1
    if kind == "sparse":
        assert [f["target"] for f in proposal["fields"] if f.get("optional")] == ["fileId"]
    plan = json.loads(path.read_bytes())
    plan["layout"]["row_loops"] = [proposal]
    path.write_text(json.dumps(plan))
    result = invoke(capsys, "author", "check", path, "--workspace", ws)["data"]
    assert result["jmeter_preview"] == "generated"
    assert Application().summary(ws)["scenario_revision"] == 1
    invoke(capsys, *args, "--output", out, code=4)
    invoke(capsys, *args, "--index", 0, "--pointer",
           "/items" if kind == "two" else "/content")
    invoke(capsys, *args, "--pointer", "/content", code=2)
    invoke(capsys, *args, "--index", -1, code=2)


@pytest.mark.parametrize("error", ["repeat", "ambiguous", "reordered", "headers", "url",
                                   "gap", "partial", "conflict", "flag", "nonobject"])
def test_suggest_does_not_invent_alignment(tmp_path, capsys, error):
    src, _, _ = _plan(tmp_path, capsys)
    raw = json.loads(src.read_bytes())
    entries = raw["log"]["entries"]
    resp = entries[0]["response"]["content"]
    rows = json.loads(resp["text"])["content"]
    last = entries[-1]["request"]
    if error == "ambiguous":
        for row in rows:
            row["alternate"] = row["roomAoid"]
    elif error == "repeat":
        for row, e in zip(rows, entries[1:], strict=True):
            row.update(rows[0])
            e["request"]["postData"].update(entries[1]["request"]["postData"])
    elif error == "reordered":
        rows.reverse()
    elif error == "headers":
        last["headers"][0]["value"] = "private-value"
    elif error == "url":
        last["url"] += "/other"
    elif error == "gap":
        entries.insert(2, entries[0])
    elif error == "partial":
        entries.pop()
    elif error == "conflict":
        last["postData"]["params"] = []
    elif error == "flag":
        last["postData"]["text"] = last["postData"]["text"].replace("true", "false")
    else:
        rows[1] = None
    resp["text"] = json.dumps({"content": rows})
    src.write_text(json.dumps(raw))
    ws = tmp_path / "new"
    Application().import_capture(src, ws)
    result = invoke(capsys, "suggest", "loops", "--workspace", ws, "--revision", 1,
                    "--index", 0)["data"]
    assert result["candidate_count"] == 0


def test_rejected_hypotheses_also_spend_evidence_budget(tmp_path, capsys, monkeypatch):
    from har2load import loop_suggestions

    src, _, _ = _plan(tmp_path, capsys)
    raw = json.loads(src.read_bytes())
    entries = raw["log"]["entries"]
    resp = entries[0]["response"]["content"]
    rows = json.loads(resp["text"])["content"]
    for row, e in zip(rows, entries[1:], strict=True):
        row["photo"] += " unsafe"
        body = e["request"]["postData"]
        body["text"] = json.dumps({**json.loads(body["text"]), "fileId": row["photo"]})
    resp["text"] = json.dumps({f"items{i}": rows for i in range(12)})
    src.write_text(json.dumps(raw))
    ws = tmp_path / "new"
    Application().import_capture(src, ws)
    monkeypatch.setattr(loop_suggestions, "_MAX_RECHECK_BYTES", 4000, raising=False)
    result = invoke(capsys, "suggest", "loops", "--workspace", ws, "--revision", 1)["data"]
    assert result["candidate_count"] == 0 and result["limit_reached"] and result["partial"]
    assert 0 < result["skipped"]["ROW_LOOP_EVIDENCE"] < 12
