"""Synthetic, offline CLI contracts for reviewing and preparing bulk binding changes."""

import json
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from har2load import bulk_files
from har2load.cli import main
from tests.test_bulk_proposal import _TOKEN, _VAR, _body, _entry, _fixture

type Row = dict[str, Any]


def _rule(variable: str) -> Row:
    return {"variable_id": variable, "purpose": "Bind the reviewed identifier", "exclude": []}


def _case(tmp: Path, consumers: list[Row], *, second: str | None = None
          ) -> tuple[Path, Path, list[str]]:
    _, ws, exchanges = _fixture(tmp, consumers, second=second)
    review_dir = tmp / "review artifacts"
    review_dir.mkdir()
    plan = review_dir / "plan.json"
    rules = [_rule(_VAR)] if second is None else [_rule(_VAR), _rule("other")]
    _write(plan, {"schema_version": "1.0", "workspace": "../workspace", "base_revision": 2,
                  "rules": rules})
    return plan, ws, exchanges


def _write(path: Path, data: Row) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _run(capsys, *args: str | Path) -> tuple[int, Row]:
    code = main(list(map(str, args)))
    return code, json.loads(capsys.readouterr().out)


def _ok(capsys, *args: str | Path) -> Row:
    code, envelope = _run(capsys, *args)
    assert code == 0, envelope
    return envelope["data"]


def _snapshot(root: Path) -> dict[Path, bytes | None]:
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None
            for p in root.rglob("*")}


def _prepare_args(plan: Path, output: str = "change.json") -> tuple[str | Path, ...]:
    return ("bulk", "prepare", plan, "--review", "review.json", "--output", output)


def _untouched_failure(capsys, root: Path, *args: str | Path) -> None:
    before = _snapshot(root)
    code, envelope = _run(capsys, *args)
    assert code != 0, envelope
    assert _snapshot(root) == before


def test_complete_report_relative_paths_and_idempotent_apply(tmp_path, monkeypatch, capsys):
    consumers = [_entry(suffix=f"/?id={_TOKEN}&keep=no&id={_TOKEN}") for _ in range(52)]
    plan, ws, exchanges = _case(tmp_path, consumers)
    monkeypatch.chdir(tmp_path)
    relative_plan = plan.relative_to(tmp_path)
    before = _snapshot(tmp_path)
    check = ("bulk", "check", relative_plan)
    compact = _ok(capsys, *check)
    assert compact["summary"]["can_prepare"] is True
    assert _snapshot(tmp_path) == before

    saved = _ok(capsys, *check, "--report", "review.json")
    assert saved["report_path"]
    path = plan.with_name("review.json")
    text = path.read_text(encoding="utf-8")
    assert len(text.splitlines()) > 1
    assert _snapshot(tmp_path) == {**before, path.relative_to(tmp_path): path.read_bytes()}
    report = json.loads(text)
    assert report["summary"]["can_prepare"] is True
    assert report["inputs"]
    assert _TOKEN not in text
    rule, = report["rules"]
    assert (rule["variable_id"], rule["producer_exchange_id"]) == (_VAR, exchanges[1])
    sites = rule["sites"]
    assert len(sites) == len({row["site_id"] for row in sites}) == 104
    assert {row["status"] for row in sites} == {"selected"}
    assert rule["counts"]["selected"] == 104
    for data in (compact, saved):
        printed = json.dumps(data)
        assert not any(row["site_id"] in printed for row in sites)

    caller = tmp_path / "new session"
    caller.mkdir()
    monkeypatch.chdir(caller)
    before_prepare = _snapshot(tmp_path)
    _ok(capsys, *_prepare_args(plan))
    change = plan.with_name("change.json")
    assert _snapshot(tmp_path) == {**before_prepare,
                                   change.relative_to(tmp_path): change.read_bytes()}
    ops = json.loads(change.read_bytes())["operations"]
    assert len(ops) == 104 and {op["op"] for op in ops} == {"upsert_binding"}
    bindings = [op["binding"] for op in ops]
    assert {(b["variable_id"], b["exchange_id"], b["location"]["index"]) for b in bindings} == {
        (_VAR, exchange, index) for exchange in exchanges[2:] for index in (0, 2)}

    args = (change, "--workspace", ws)
    _ok(capsys, "changes", "validate", *args)
    assert _ok(capsys, "changes", "apply", *args)["replayed"] is False
    applied = _snapshot(ws)
    assert _ok(capsys, "changes", "apply", *args)["replayed"] is True
    assert _snapshot(ws) == applied
    _untouched_failure(capsys, tmp_path, *_prepare_args(plan, "stale.json"))


@pytest.mark.parametrize("edit", ["report_row", "report_whitespace", "plan_purpose",
                                  "plan_whitespace"])
def test_prepare_requires_exact_review_and_plan_bytes(tmp_path, monkeypatch, capsys, edit):
    plan, _, _ = _case(tmp_path, [_entry(suffix=f"/?id={_TOKEN}")])
    monkeypatch.chdir(tmp_path)
    _ok(capsys, "bulk", "check", plan, "--report", "review.json")
    path = plan if edit.startswith("plan") else plan.with_name("review.json")
    if edit.endswith("whitespace"):
        path.write_bytes(path.read_bytes() + b"\n")
    elif edit == "report_row":
        content = path.read_bytes()
        identifier = json.loads(content)["rules"][0]["sites"][0]["site_id"].encode("ascii")
        altered = identifier[:-1] + (b"0" if identifier[-1:] != b"0" else b"1")
        path.write_bytes(content.replace(identifier, altered))
    else:
        doc = json.loads(path.read_bytes())
        doc["rules"][0]["purpose"] += " with a revised rationale"
        _write(path, doc)
    _untouched_failure(capsys, tmp_path, *_prepare_args(plan))


@pytest.mark.parametrize("command", ["check", "prepare"])
@pytest.mark.parametrize("destination", ["existing.json", "no-parent/new.json",
                                         "../workspace/forbidden.json"])
def test_artifact_destination_guards(tmp_path, monkeypatch, capsys, command, destination):
    plan, _, _ = _case(tmp_path, [_entry(suffix=f"/?id={_TOKEN}")])
    monkeypatch.chdir(plan.parent)
    plan.with_name("existing.json").write_bytes(b"keep this manual artifact")
    _ok(capsys, "bulk", "check", plan, "--report", "review.json")
    if command == "prepare":
        args = _prepare_args(plan, destination)
    else:
        args = ("bulk", "check", plan, "--report", destination)
    _untouched_failure(capsys, tmp_path, *args)


def test_exclusion_belongs_to_the_rule_not_just_to_the_plan(tmp_path, monkeypatch, capsys):
    second = "SYNTHETIC_7256"
    plan, _, _ = _case(tmp_path, [_entry(suffix=f"/?id={_TOKEN}&other={second}")], second=second)
    monkeypatch.chdir(tmp_path)
    _ok(capsys, "bulk", "check", plan, "--report", "both.json")
    report = json.loads(plan.with_name("both.json").read_bytes())
    rules = {rule["variable_id"]: rule for rule in report["rules"]}
    site, = rules[_VAR]["sites"]
    doc = json.loads(plan.read_bytes())
    doc["rules"][0]["exclude"] = [{"site_id": site["site_id"], "reason": "Keep query literal"}]
    _write(plan, doc)
    _ok(capsys, "bulk", "check", plan, "--report", "review.json")
    _ok(capsys, *_prepare_args(plan))
    op, = json.loads(plan.with_name("change.json").read_bytes())["operations"]
    assert op["binding"]["variable_id"] == "other"

    doc["rules"][1]["exclude"], doc["rules"][0]["exclude"] = doc["rules"][0]["exclude"], []
    _write(plan, doc)
    before = _snapshot(tmp_path)
    code, envelope = _run(capsys, "bulk", "check", plan)
    assert code != 0 or envelope["data"]["summary"]["can_prepare"] is False
    assert _snapshot(tmp_path) == before
    _untouched_failure(capsys, tmp_path, *_prepare_args(plan, "wrong-owner.json"))


def test_partial_evidence_requires_new_review_and_explicit_consent(tmp_path, monkeypatch, capsys):
    plan, _, _ = _case(tmp_path, [_entry(suffix=f"/?id={_TOKEN}"),
                                  _body("application/octet-stream", "opaque")])
    monkeypatch.chdir(tmp_path)
    _, checked = _run(capsys, "bulk", "check", plan, "--report", "review.json")
    assert checked["data"]["summary"]["can_prepare"] is False
    _untouched_failure(capsys, tmp_path, *_prepare_args(plan))
    doc = json.loads(plan.read_bytes())
    doc["allow_partial"] = True
    _write(plan, doc)
    _untouched_failure(capsys, tmp_path, *_prepare_args(plan))
    result = _ok(capsys, "bulk", "check", plan, "--report", "accepted.json")
    assert result["summary"]["can_prepare"] is True
    _ok(capsys, "bulk", "prepare", plan, "--review", "accepted.json", "--output", "ops.json")


@pytest.mark.parametrize("invalid", ["string_partial", "boolean_revision", "duplicate_rule"])
def test_invalid_plan_is_an_error_not_an_empty_review(tmp_path, monkeypatch, capsys, invalid):
    plan, _, _ = _case(tmp_path, [_entry(suffix=f"/?id={_TOKEN}")])
    monkeypatch.chdir(plan.parent)
    _ok(capsys, "bulk", "check", plan)
    doc = json.loads(plan.read_bytes())
    if invalid == "string_partial":
        doc["allow_partial"] = "false"
    elif invalid == "boolean_revision":
        doc["base_revision"] = True
    else:
        doc["rules"].append(_rule(_VAR))
    _write(plan, doc)
    _untouched_failure(capsys, tmp_path, "bulk", "check", plan, "--report", "invalid.json")


def test_legacy_bulk_bindings_cli_still_returns_a_pinned_page(tmp_path, capsys):
    _, ws, _ = _fixture(tmp_path, [_entry(suffix=f"/?id={_TOKEN}&again={_TOKEN}")])
    args = ("bulk", "bindings", "--workspace", ws, "--revision", "2", "--variable", _VAR)
    first = _ok(capsys, *args, "--check", "--limit", "1")
    second = _ok(capsys, *args, "--check", "--limit", "1", "--offset", "1",
                 "--preview-pin", first["preview_pin"])
    assert first["total"] == second["total"] == 2
    assert first["rows"][0]["site_id"] != second["rows"][0]["site_id"]


def test_plan_edit_during_scan_prevents_publication(tmp_path, capsys, monkeypatch):
    plan, _, _ = _case(tmp_path, [_entry(suffix=f"/?id={_TOKEN}")])
    original = bulk_files._report

    def edited(*args):
        report = original(*args)
        plan.write_bytes(plan.read_bytes() + b"\n")
        return report

    monkeypatch.setattr(bulk_files, "_report", edited)
    code, envelope = _run(capsys, "bulk", "check", plan, "--report", "review.json")
    assert code == 4 and envelope["diagnostics"][0]["code"] == "BULK_PLAN_STALE"
    assert not plan.with_name("review.json").exists()


@pytest.mark.parametrize("remote", [r"\\example.invalid\share\review.json", "smb://host/share",
                                   str(PureWindowsPath("smb://host/share"))])
@pytest.mark.parametrize("flag", ["--report", "--review", "--output"])
def test_nonlocal_artifact_arguments_refused_before_io(capsys, monkeypatch, remote, flag):
    def forbidden(*args):
        pytest.fail("plan or artifact I/O before local path validation")

    monkeypatch.setattr(bulk_files, "load_plan", forbidden)
    args = (["check", "plan.json", flag, remote] if flag == "--report" else
            ["prepare", "plan.json", "--review", remote if flag == "--review" else "review.json",
             "--output", remote if flag == "--output" else "new.json"])
    code, envelope = _run(capsys, "bulk", *args)
    assert code != 0 and envelope["diagnostics"][0]["code"] == "BULK_PLAN_INVALID"


def test_oversize_change_still_has_complete_review(tmp_path, capsys):
    body = {"键" * 200 + str(i): _TOKEN for i in range(900)}
    plan, _, _ = _case(tmp_path, [_body("application/json", json.dumps(body, ensure_ascii=False))])
    data = _ok(capsys, "bulk", "check", plan, "--report", "review.json")
    assert data["summary"]["blocker"] == "BULK_CHANGE_SIZE_LIMIT"
    assert not data["summary"]["can_prepare"]
    report = json.loads(plan.with_name("review.json").read_bytes())
    assert len(report["rules"][0]["sites"]) == 900
    _untouched_failure(capsys, tmp_path, *_prepare_args(plan))
