"""Editable plans compile deterministically; publication never changes HEAD."""

import hashlib
import json

import pytest

from tests.test_author_variables import _views
from tests.test_full_exports import invoke
from tests.test_parameter_application import setup
from tests.test_source_order_policy import legacy_workspace, source


@pytest.mark.parametrize("version", ["1.0", "2.0"])
def test_init_requires_supported_schema_and_capture_order(tmp_path, capsys, version):
    ws, out = tmp_path / "old", tmp_path / "draft"
    legacy_workspace(ws, source(), version)
    result = invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1,
                    "--output", out, code=3)
    assert result["diagnostics"][0]["code"] == "AUTHOR_PLAN_INVALID"
    assert not out.exists()


def draft(tmp_path, capsys, *, count=1):
    app, ws, first, last = setup(tmp_path)
    path = tmp_path / "draft.json"
    invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1, "--output", path)
    plan = json.loads(path.read_bytes())
    plan.update(author="engineer", rationale="Confirmed order ID", evidence=[
        {"exchange": 0, "location": "/response/content"}],
        layout={"uc_id": "UC1.1", "name": "Orders",
                "auth": [{"name": "Login", "end": 0}],
                "steps": [{"name": "Order", "end": 1}]},
        group_names=["Login", "Order"],
        variables=[{"name": f"order{i}", "type": "integer",
                    "from": {"exchange": 0, "json_path": "$.id"},
                    "to": [{"exchange": 1, "pointer": "/orderId"}] if i == 0 else []}
                   for i in range(count)])
    path.write_text(json.dumps(plan))
    return app, ws, path


def test_full_author_workflow_with_automatic_split(tmp_path, capsys):
    app, ws, plan = draft(tmp_path, capsys, count=54)
    report, out = tmp_path / "review.json", tmp_path / "changes"
    args = (plan, "--workspace", ws)
    check = invoke(capsys, "author", "check", *args, "--report", report)["data"]
    assert check["jmeter_preview"] == "generated"
    assert check["plan_sha256"] == hashlib.sha256(plan.read_bytes()).hexdigest()
    assert check["change_count"] > 1 and not check["workspace_changed"]
    assert len(json.loads(report.read_bytes())["checks"]) == 54
    prep = ("author", "prepare", *args, "--plan-sha256", check["plan_sha256"], "--output", out)
    saved = plan.read_bytes()
    plan.write_bytes(saved + b"\n")
    invoke(capsys, *prep, code=4)
    assert not out.exists()
    plan.write_bytes(saved)
    result = invoke(capsys, *prep)["data"]
    assert result["changes"] == check["changes"]
    invoke(capsys, *prep, code=4)
    assert app.summary(ws)["scenario_revision"] == 1
    for row in result["changes"]:
        file = out / row["file"]
        assert row["sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
        assert app.changes_validate(ws, file)["status"] == "ok"
        app.changes_apply(ws, file)
        assert app.changes_apply(ws, file)["data"]["replayed"] is True
    assert app.validate(ws)["data"]["captured_failures"] == 0
    assert app.generate(ws, targets=("jmeter",))["data"]["generation_status"] == "generated"
    invoke(capsys, "author", "check", *args, code=4)


@pytest.mark.parametrize("extra", [
    {"unknown": True}, {"index_base": True}, {"base_revision": True},
    {"resolve_json_text": [1]}, {"resolve_json_text": [[0, 3]]},
    {"layout": {"uc_id": "UC1", "name": "Test", "auth": [], "steps": []}},
    {"group_names": ["OnlyOne"]}, {"evidence": [{"exchange": -1, "location": "/request"}]},
    {"variables": [{"name": "test", "from": {"exchange": True, "json_path": "$.x"}}]},
])
def test_invalid_drafts_are_never_applied(tmp_path, capsys, extra):
    app, ws, path = draft(tmp_path, capsys)
    path.write_text(json.dumps({**json.loads(path.read_bytes()), **extra}))
    invoke(capsys, "author", "check", path, "--workspace", ws, code=3)
    assert app.summary(ws)["scenario_revision"] == 1


def test_json_text_resolution_is_explicit_and_scoped(tmp_path, capsys):
    app, _, *_ = setup(tmp_path)
    raw = json.loads((tmp_path / "source.har").read_bytes())
    for e in raw["log"]["entries"]:
        e["request"]["postData"]["params"] = []
    ws, src, path = tmp_path / "views", tmp_path / "views.har", tmp_path / "plan"
    src.write_text(json.dumps(raw))
    app.import_capture(src, ws)
    init = invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1, "--output", path)
    assert init["data"]["json_text_candidates"] == [0, 1]
    doc = json.loads(path.read_bytes())
    assert doc["resolve_json_text"] == []
    doc.update(author="engineer", rationale="Reviewed both JSON strings",
               evidence=[{"exchange": 0, "location": "/request/postData"}],
               resolve_json_text=[[0, 1]])
    path.write_text(json.dumps(doc))
    args = ("author", "check", path, "--workspace", ws)
    check = invoke(capsys, *args)["data"]
    assert check["unresolved_conflict_count"] == 0 and check["operation_count"] == 2
    assert app.summary(ws)["data"]["unresolved_conflict_count"] == 2
    doc["resolve_json_text"].append(1)
    path.write_text(json.dumps(doc))
    invoke(capsys, *args, code=3)


@pytest.mark.parametrize("encoding", ["base64", "gzip"])
def test_grouped_text_rejects_encoded_representation(tmp_path, capsys, encoding):
    app, _, *_ = setup(tmp_path)
    raw = json.loads((tmp_path / "source.har").read_bytes())
    raw["log"]["entries"][1]["request"]["postData"].update(
        params=[], text="true", encoding=encoding)
    ws, src = tmp_path / "encoded", tmp_path / "encoded.har"
    src.write_text(json.dumps(raw))
    app.import_capture(src, ws)
    init = invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1,
                  "--output", tmp_path / "draft")
    assert init["data"]["json_text_candidates"] == []


@pytest.mark.parametrize("alias", [False, True])
def test_copy_form_rechecks_retained_form_consumer(tmp_path, capsys, alias):
    app, _, *_ = setup(tmp_path)
    ws, src = tmp_path / "form", tmp_path / "form.har"
    src.write_bytes(_views().capture.raw_bytes)
    app.import_capture(src, ws)
    for rev in (1, 2):
        file = tmp_path / f"p{rev}"
        invoke(capsys, "author", "init", "--workspace", ws, "--revision", rev, "--output", file)
        variable = {"name": "other" if rev == 2 and alias else "account",
                    "from": {"input": "ACCOUNT", "copy_form": {
                        "exchange": rev + 1, "index": 2 - rev}}}
        if rev == 1:
            variable["to"] = [{"exchange": 2, "area": "request_form", "index": 1}]
            if alias:
                variable["from"] = {"input": "ACCOUNT", "initial_value": "different"}
        doc = json.loads(file.read_bytes())
        doc.update(author="engineer", rationale="explicit fields", variables=[variable],
                   evidence=[{"exchange": 2, "location": "/request"}])
        file.write_text(json.dumps(doc))
        if rev == 2:
            invoke(capsys, "author", "check", file, "--workspace", ws, code=3)
            break
        out = tmp_path / "proposal"
        invoke(capsys, "author", "prepare", file, "--workspace", ws, "--output", out,
               "--plan-sha256", hashlib.sha256(file.read_bytes()).hexdigest())
        app.changes_apply(ws, out / "change-001.json")
    assert app.summary(ws)["scenario_revision"] == 2


def test_check_refuses_batch_exceeding_remaining_history(tmp_path, capsys, monkeypatch):
    app, ws, path = draft(tmp_path, capsys, count=54)
    monkeypatch.setattr("har2load.workspace.MAX_HISTORY_BYTES", 30_000)
    out = tmp_path / "proposal"
    result = invoke(capsys, "author", "prepare", path, "--workspace", ws, "--output", out,
                    "--plan-sha256", hashlib.sha256(path.read_bytes()).hexdigest(), code=3)
    assert result["diagnostics"][0]["code"] == "HISTORY_LIMIT"
    assert not out.exists() and app.summary(ws)["scenario_revision"] == 1


def test_encoding_failure_explains_private_slot(tmp_path, capsys):
    app, *_ = setup(tmp_path, target="private-value")
    ws, path, report = tmp_path / "w", tmp_path / "author", tmp_path / "report"
    invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1, "--output", path)
    doc = json.loads(path.read_bytes())
    doc.update(author="user", rationale="test external string",
               evidence=[{"exchange": 1, "location": "/request"}],
               variables=[{"name": "search", "from": {"input": "SEARCH",
                                                       "initial_value": "private-value"},
                           "to": [{"exchange": 1, "pointer": "/orderId"}]}])
    path.write_text(json.dumps(doc))
    result = invoke(capsys, "author", "check", path, "--workspace", ws, "--report", report)
    assert result["data"]["jmeter_preview"] == "blocked"
    assert "/orderId" not in json.dumps(result)
    err = next(d for d in json.loads(report.read_bytes())["diagnostics"]
               if d["code"] == "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED")
    assert err["exchange"] == 1 and err["destination"]["pointer"] == "/orderId"
    assert "escaping" in err["hint"] and app.summary(ws)["scenario_revision"] == 1


def test_large_expansion_splits_at_producer_boundaries(tmp_path, capsys, monkeypatch):
    app, ws, path = draft(tmp_path, capsys, count=20)
    monkeypatch.setattr("har2load.author_plan._LIMIT", 6000)
    out = tmp_path / "proposal"
    result = invoke(capsys, "author", "prepare", path, "--workspace", ws, "--output", out,
                    "--plan-sha256", hashlib.sha256(path.read_bytes()).hexdigest())
    assert result["data"]["change_count"] > 2
    assert result["data"]["extractor_count"] == 20 and result["data"]["binding_count"] == 1
    for row in result["data"]["changes"]:
        file = out / row["file"]
        assert file.stat().st_size <= 6000
        app.changes_apply(ws, file)
    assert app.validate(ws)["data"]["captured_failures"] == 0
    summary = app.summary(ws)["data"]
    assert summary["extractor_count"] == 20 and summary["binding_count"] == 1
