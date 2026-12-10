"""Synthetic private plans: strict shape, bounded input and no workspace probes."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from har2load.bulk_plan import Exclusion, PlanRule, load_plan
from har2load.domain import Har2LoadError

_SITE = "site_" + "a" * 48
_PRIVATE = "PRIVATE_canary"


def _doc() -> dict[str, Any]:
    return {"schema_version": "1.0", "workspace": "./missing workspace", "base_revision": 1,
            "rules": [{"variable_id": "_Token1", "purpose": "  Reviewed. ", "exclude": [
                {"site_id": _SITE, "reason": "  Unrelated. "}]}]}


def _write(tmp_path: Path, value: object) -> Path:
    path = tmp_path / _PRIVATE
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")
    return path


def _reject(path: Path) -> None:
    with pytest.raises(Har2LoadError) as error:
        load_plan(path)
    assert _PRIVATE not in str(error.value)


def test_loads_ordered_immutable_records_and_byte_pin(tmp_path: Path) -> None:
    doc = _doc()
    doc["rules"].append({"variable_id": "Other", "purpose": "Use.", "exclude": []})
    path = _write(tmp_path, doc)
    plan = load_plan(path)
    assert plan.workspace == tmp_path / "missing workspace"
    assert plan.workspace_ref == "./missing workspace"
    assert plan.rules == (PlanRule("_Token1", "  Reviewed. ", (Exclusion(_SITE, "  Unrelated. "),)),
                          PlanRule("Other", "Use.", ()))
    assert plan.base_revision == 1 and plan.allow_partial is False
    assert plan.sha256 == sha256(path.read_bytes()).hexdigest()


def test_relative_plan_and_absolute_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                              ) -> None:
    monkeypatch.chdir(tmp_path)
    directory = Path("plans")
    directory.mkdir()
    path = _write(directory, _doc())
    assert load_plan(path).workspace == tmp_path / directory / "missing workspace"
    workspace = str(tmp_path / "not-present")
    _write(directory, {**_doc(), "workspace": workspace, "allow_partial": True})
    plan = load_plan(path)
    assert plan.workspace_ref == workspace and plan.workspace == Path(workspace)
    assert plan.allow_partial is True


def test_workspace_is_not_resolved_or_opened(tmp_path: Path) -> None:
    workspace = tmp_path / "loop"
    workspace.symlink_to(workspace)
    path = _write(tmp_path, {**_doc(), "workspace": "loop"})
    assert load_plan(path).workspace == workspace


@pytest.mark.parametrize(("key", "value"), [
    (_PRIVATE, []), ("schema_version", 1.0), ("workspace", None), ("workspace", "   "),
    ("workspace", _PRIVATE + "\0"), ("workspace", "\ud800"), ("workspace", "//server/share"),
    ("workspace", r"\\server\share"), ("workspace", "https://example.invalid/path"),
    ("base_revision", False), ("base_revision", 1.0), ("base_revision", 0),
    ("base_revision", 1001), ("allow_partial", 1), ("allow_partial", None),
    ("rules", None), ("rules", []), ("rules", [None]),
])
def test_rejects_invalid_top_fields(tmp_path: Path, key: str, value: object) -> None:
    _reject(_write(tmp_path, {**_doc(), key: value}))


@pytest.mark.parametrize(("level", "key", "value"), [
    ("rule", "variable_id", "has-dash"), ("rule", "variable_id", 1),
    ("rule", "variable_id", "a" * 65), ("rule", "variable_id", "1first"),
    ("rule", "purpose", "\t"), ("rule", "purpose", "a" * 1025), ("rule", "purpose", []),
    ("rule", "exclude", {}), ("rule", "exclude", [None]), ("rule", _PRIVATE, None),
    ("exclusion", "site_id", "site_" + "A" * 48), ("exclusion", "site_id", _SITE + "0"),
    ("exclusion", "site_id", _SITE[:-1]), ("exclusion", "site_id", []),
    ("exclusion", "reason", None), ("exclusion", "reason", " \n"),
    ("exclusion", "reason", "\udfff"), ("exclusion", "reason", "a" * 1025),
    ("exclusion", _PRIVATE, True),
])
def test_rejects_invalid_nested_fields(tmp_path: Path, level: str, key: str, value: object) -> None:
    doc = _doc()
    rule = doc["rules"][0]
    target = rule if level == "rule" else rule["exclude"][0]
    target[key] = value
    _reject(_write(tmp_path, doc))


@pytest.mark.parametrize(("level", "key"), [
    ("plan", key) for key in ("workspace", "rules", "schema_version", "base_revision")
] + [("rule", key) for key in ("variable_id", "purpose", "exclude")]
    + [("exclusion", key) for key in ("site_id", "reason")])
def test_requires_every_nonoptional_key(tmp_path: Path, level: str, key: str) -> None:
    doc = _doc()
    rule = doc["rules"][0]
    del {"plan": doc, "rule": rule, "exclusion": rule["exclude"][0]}[level][key]
    _reject(_write(tmp_path, doc))


@pytest.mark.parametrize("duplicate", ["variable", "site_in_rule", "site_across_rules"])
def test_unique_ids(tmp_path: Path, duplicate: str) -> None:
    doc = _doc()
    rule = doc["rules"][0]
    if duplicate == "variable":
        doc["rules"].append({**rule, "exclude": []})
    elif duplicate == "site_in_rule":
        rule["exclude"] *= 2
    else:
        doc["rules"].append({**rule, "variable_id": "Other"})
    _reject(_write(tmp_path, doc))


@pytest.mark.parametrize("key", ["workspace", "purpose", "reason"])
def test_rejects_duplicate_keys_at_each_level(tmp_path: Path, key: str) -> None:
    path = _write(tmp_path, _doc())
    token = f'"{key}":'
    path.write_text(path.read_text().replace(token, token + f'"{_PRIVATE}",' + token, 1))
    _reject(path)


@pytest.mark.parametrize("raw", [b"", b"\xff", b"[]", b"{", b'{"value":NaN}', b"[" * 1500])
def test_rejects_malformed_documents(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / _PRIVATE
    path.write_bytes(raw)
    _reject(path)


def test_rule_and_text_limits_are_inclusive(tmp_path: Path) -> None:
    rules = [{"variable_id": "_" * 62 + f"{i:02}", "purpose": "é" * 1024, "exclude": []}
             for i in range(17)]
    doc = {**_doc(), "rules": rules[:16]}
    doc["rules"][0]["exclude"] = [{"site_id": _SITE, "reason": "é" * 1024}]
    assert len(load_plan(_write(tmp_path, doc)).rules) == 16
    _reject(_write(tmp_path, {**doc, "rules": rules}))


def test_exclusion_limit_is_global_and_inclusive(tmp_path: Path) -> None:
    exclusions = [{"site_id": f"site_{i:048x}", "reason": "Unrelated."} for i in range(4097)]
    doc = _doc()
    rule = doc["rules"][0]
    rule["exclude"] = exclusions[:2048]
    doc["rules"].append({**rule, "variable_id": "Other", "exclude": exclusions[2048:-1]})
    assert sum(len(rule.exclude) for rule in load_plan(_write(tmp_path, doc)).rules) == 4096
    doc["rules"][1]["exclude"].append(exclusions[-1])
    _reject(_write(tmp_path, doc))


def test_file_byte_limit_is_inclusive(tmp_path: Path) -> None:
    path = _write(tmp_path, _doc())
    data = path.read_bytes().ljust(1024 * 1024, b" ")
    path.write_bytes(data)
    assert load_plan(path).sha256 == sha256(data).hexdigest()
    path.write_bytes(data + b"\n")
    _reject(path)


def test_invalid_plan_paths_have_value_free_errors(tmp_path: Path) -> None:
    path = tmp_path / _PRIVATE
    _reject(path)
    _reject(tmp_path / (_PRIVATE + "\0"))
    target = tmp_path / "regular"
    target.write_text(json.dumps(_doc()), encoding="utf-8")
    path.symlink_to(target)
    _reject(path)
