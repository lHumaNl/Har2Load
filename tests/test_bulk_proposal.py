"""Synthetic, offline proposal/ordinary changeset contract checks."""

import json
import os
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from har2load import bulk_proposal as planner
from har2load.application import Application
from har2load.domain import Har2LoadError
from har2load.serialization import canonical_bytes
from tests.test_all_concat_workflow import _fixture as pool_fixture
from tests.test_parameter_application import changes, declarations, files

_TOKEN = "SYNTHETIC_4917"
_VAR = "var_id"
type _Row = dict[str, Any]


def _entry(method: str = "GET", suffix: str = "/", **request: Any) -> _Row:
    return {"request": {"method": method, "url": "https://example.invalid" + suffix,
                        "headers": [], **request},
            "response": {"status": 200, "content": {"mimeType": "text/plain", "text": "ok"}}}


def _body(media: str, text: str, suffix: str = "/") -> _Row:
    return _entry("POST", suffix, postData={"mimeType": media, "text": text})


def _fixture(tmp: Path, consumers: list[_Row], *, second: str | None = None,
             value: Any = _TOKEN, kind: str = "string"
             ) -> tuple[Application, Path, list[str]]:
    early = _entry(suffix=f"/?early={_TOKEN}")
    producer = deepcopy(early)
    producer.update(startedDateTime="2026-01-15T00:00:00Z", time=2000)
    producer["response"]["content"] = {"mimeType": "application/json",
                                       "text": json.dumps({"id": value, "other": second})}
    path, ws = tmp / "capture.har", tmp / "workspace"
    path.write_text(json.dumps({"log": {"entries": [early, producer, *consumers]}}))
    app = Application()
    app.import_capture(path, ws)
    ids = [e.id for e in app._load(ws, 1)[1].exchanges]
    app.changes_apply(ws, changes(tmp, ids[1], _operations(ids, kind, second)))
    return app, ws, ids


def _operations(ids: list[str], kind: str, second: str | None) -> list[_Row]:
    operations: list[_Row] = declarations(ids[1], ids[-1])[1:]
    operations[0]["variable"]["value_type"] = kind
    if second is not None:
        var, ext = deepcopy(operations)
        var["variable"].update(id="other", name="other", source={"kind": "extracted",
                                                               "extractor_id": "ext_other"})
        ext["extractor"].update(id="ext_other", selector={"dialect": "json_path_subset_v1",
                                                         "expression": "$.other"})
        operations.extend([var, ext])
    return operations


def _check(app: Application, ws: Path, **options: Any) -> _Row:
    args = {"revision": 2, "variables": [_VAR], "exclude": [], "offset": 0, "limit": 10,
            "preview_pin": None, "allow_partial": False, "output": None, **options}
    return planner.propose(app, ws, **args)


def _fails(code: str, app: Application, ws: Path, **options: Any) -> None:
    with pytest.raises(Har2LoadError) as error:
        _check(app, ws, **options)
    assert error.value.code == code
    assert _TOKEN not in str(error.value)


def test_large_pinned_change_is_private_deterministic_and_separate_from_apply(tmp_path: Path
                                                                            ) -> None:
    value = 7915328
    consumers = [_entry(suffix=f"/?order={value}&keep=x&order={value}") for _ in range(52)]
    app, ws, ids = _fixture(tmp_path, consumers, value=value, kind="integer")
    before = files(ws)
    result = _check(app, ws)
    data, page = result["data"], result["continuation"]
    assert data["counts"]["selected"] == 104 and data["total"] == 104
    assert data["selected_request_count"] == 52
    assert data["area_counts"] == {"request_query": {"selected": 104}}
    assert not data["write_performed"] and data["target_readiness"] == "not_evaluated"
    assert str(value) not in json.dumps(result)
    second = _check(app, ws, **page)
    assert second["data"]["rows"][0]["exchange_id"] == ids[7]
    output = tmp_path / "change.json"
    _check(app, ws, preview_pin=data["preview_pin"], output=output)
    assert data["change_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert files(ws) == before
    if os.name == "posix":
        assert not output.stat().st_mode & 0o077
    _verify_document(app, ws, output, ids)


def _verify_document(app: Application, ws: Path, output: Path, ids: list[str]) -> None:
    doc = json.loads(output.read_bytes())
    model = app.store.load(ws)
    assert doc["base_capture_sha256"] == model.capture_sha256
    assert doc["base_model_sha256"] == sha256(canonical_bytes(model.scenario)).hexdigest()
    ops = doc["operations"]
    assert {op["op"] for op in ops} == {"upsert_binding"}
    assert [(op["binding"]["exchange_id"], op["binding"]["location"]["index"]) for op in ops] == [
        (entity, index) for entity in ids[2:] for index in (0, 2)]
    app.changes_validate(ws, output)
    app.changes_apply(ws, output)
    data = _check(app, ws, revision=3)["data"]
    assert data["counts"]["satisfied"] == 104 and data["blocker"] == "BULK_NO_SELECTION"


def test_same_value_rules_can_only_be_resolved_by_explicit_site(tmp_path: Path) -> None:
    app, ws, _ = _fixture(tmp_path, [_entry(suffix=f"/?id={_TOKEN}")], second=_TOKEN)
    args = {"variables": [_VAR, "other"]}
    data = _check(app, ws, **args)["data"]
    assert data["counts"]["conflict"] == 2 and data["change_sha256"] is None
    left, right = data["rows"]
    assert left["site_id"] != right["site_id"] and data["blocker"] == "BULK_CONFLICT"
    out = tmp_path / "never-overwrite.json"
    _fails("BULK_CONFLICT", app, ws, preview_pin=data["preview_pin"], output=out, **args)
    args["exclude"] = [left["site_id"]]
    changed = _check(app, ws, **args)["data"]
    assert changed["rows"][1]["site_id"] == right["site_id"]
    assert changed["rows"][1]["status"] == "selected"
    _fails("BULK_PIN_MISMATCH", app, ws, preview_pin=data["preview_pin"], output=out, **args)
    _check(app, ws, preview_pin=changed["preview_pin"], output=out, **args)
    assert _TOKEN not in out.read_text() and _TOKEN not in json.dumps(changed)
    _fails("BULK_DESTINATION_EXISTS", app, ws, preview_pin=changed["preview_pin"], output=out,
           **args)


def test_overlapping_text_and_existing_binding_are_never_overwritten(tmp_path: Path) -> None:
    app, ws, ids = _fixture(tmp_path, [_body("text/plain", f"left {_TOKEN} right")], second="4917")
    rules = [_VAR, "other"]
    both = _check(app, ws, variables=rules)["data"]
    assert both["counts"]["conflict"] == 2
    row = next(r for r in both["rows"] if r["variable_id"] == _VAR)
    proposal = _check(app, ws, variables=rules, exclude=[row["site_id"]])["data"]
    assert proposal["counts"]["selected"] == proposal["counts"]["excluded"] == 1
    binding = {"id": "manual", "variable_id": _VAR, "exchange_id": ids[2],
               "location": row["location"]}
    app.changes_apply(ws, changes(tmp_path, ids[1], [{"op": "upsert_binding", "binding": binding}],
                                  "existing", base=2))
    checked = _check(app, ws, revision=3, variables=rules)["data"]
    assert checked["counts"]["satisfied"] == checked["counts"]["conflict"] == 1
    _fails("BULK_EXCLUSION_INVALID", app, ws, revision=3, variables=rules, exclude=[row["site_id"]])


def test_occupied_generated_id_at_different_destination(tmp_path: Path) -> None:
    app, ws, ids = _fixture(tmp_path, [_entry(suffix=f"/?id={_TOKEN}&other=x")])
    pin = _check(app, ws)["data"]["preview_pin"]
    out = tmp_path / "base.json"
    _check(app, ws, preview_pin=pin, output=out)
    stolen = json.loads(out.read_bytes())["operations"][0]
    stolen["binding"]["location"]["index"] = 1
    app.changes_apply(ws, changes(tmp_path, ids[1], [stolen], "manual", base=2))
    data = _check(app, ws, revision=3)["data"]
    assert data["blocker"] == "BULK_CONFLICT"
    assert data["rows"][0]["reason"] == "binding_id_collision"


def test_partial_acceptance_is_not_implied_by_exclusion_or_pin(tmp_path: Path) -> None:
    app, ws, _ = _fixture(tmp_path, [_entry(suffix=f"/prefix-{_TOKEN}?id={_TOKEN}"),
                                     _body("application/octet-stream", "opaque")])
    data = _check(app, ws)["data"]
    assert data["partial"] and data["counts"]["unsupported"] == data["counts"]["unscanned"] == 1
    assert not any(_TOKEN in json.dumps(row) for row in data["rows"])
    args = {"preview_pin": data["preview_pin"], "output": tmp_path / "partial.json"}
    _fails("BULK_PARTIAL_REQUIRED", app, ws, **args)
    assert not args["output"].exists()
    _check(app, ws, allow_partial=True, **args)
    gap = next(r for r in data["rows"] if r["status"] == "unscanned")
    _fails("BULK_EXCLUSION_INVALID", app, ws, exclude=[gap["site_id"]])


@pytest.mark.parametrize(("opts", "code"), [
    ({"variables": []}, "BULK_ARGUMENT_INVALID"), ({"variables": [_VAR] * 2},
                                                   "BULK_ARGUMENT_INVALID"),
    ({"variables": [f"v_{n}" for n in range(17)]}, "BULK_ARGUMENT_INVALID"),
    ({"variables": ["unknown"]}, "BULK_SOURCE_INVALID"), ({"revision": 1}, "BULK_SOURCE_INVALID"),
    ({"offset": 1}, "BULK_PIN_REQUIRED"), ({"limit": 21}, "VIEW_RANGE_INVALID"),
    ({"preview_pin": "stale"}, "BULK_PIN_MISMATCH"), ({"exclude": ["stale"]},
                                                      "BULK_EXCLUSION_INVALID"),
])
def test_argument_and_evidence_gates(tmp_path: Path, opts: _Row, code: str) -> None:
    app, ws, _ = _fixture(tmp_path, [])
    _fails(code, app, ws, **opts)


@pytest.mark.parametrize(("kind", "value"), [("boolean", True), ("number", 19),
                                             ("string", ""), ("integer", "19")])
def test_not_a_selected_nonempty_string_or_integer(tmp_path: Path, kind: str, value: Any) -> None:
    app, ws, _ = _fixture(tmp_path, [], value=value, kind=kind)
    _fails("BULK_SOURCE_INVALID", app, ws)


def test_no_workspace_or_symlink_destination(tmp_path: Path) -> None:
    app, ws, _ = _fixture(tmp_path, [_entry(suffix=f"/?a={_TOKEN}")])
    alias = tmp_path / "alias"
    before = files(ws)
    pin = _check(app, ws)["data"]["preview_pin"]
    _fails("BULK_DESTINATION_INVALID", app, ws, preview_pin=pin, output=ws / "change.json")
    _fails("BULK_PIN_REQUIRED", app, ws, output=tmp_path / "new.json")
    if os.name == "posix":
        alias.symlink_to(ws, target_is_directory=True)
        _fails("BULK_DESTINATION_INVALID", app, ws, preview_pin=pin, output=alias / "change.json")
    assert files(ws) == before


def test_limiting_stops_instead_of_truncating_the_rule_set(tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    app, ws, _ = _fixture(tmp_path, [_entry(suffix=f"/?a={_TOKEN}&b={_TOKEN}")])
    with monkeypatch.context() as patch:
        patch.setattr(planner, "_MAX_ROWS", 1)
        _fails("BULK_LIMIT", app, ws)
    monkeypatch.setattr(planner, "_MAX_SCAN_CALLS", 0)
    _fails("BULK_LIMIT", app, ws)


def test_historical_order_conflict_is_a_hard_gate(tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    app, ws, _ = _fixture(tmp_path, [_entry()])
    snap, capture, grouping = app._load(ws, 2)
    reverse = tuple(reversed(grouping.ordered_exchange_ids))
    monkeypatch.setattr(app, "_load", lambda *_: (
        snap, capture, replace(grouping, ordered_exchange_ids=reverse)))
    _fails("BULK_ORDER_CONFLICT", app, ws)


def test_timing_is_recorded_evidence_not_an_eligibility_filter(tmp_path: Path) -> None:
    rows = [_entry(suffix=f"/?id={_TOKEN}") for _ in range(3)]
    rows[0].update(startedDateTime="2026-01-15T00:00:01Z")
    rows[1].update(startedDateTime="2026-01-15T00:00:02Z")
    app, ws, _ = _fixture(tmp_path, rows)
    data = _check(app, ws)["data"]
    assert data["timing_counts"] == {"overlap": 1, "ordered": 1, "unknown": 1}
    assert [r["timing"] for r in data["rows"]] == ["overlap", "ordered", "unknown"]
    assert data["counts"]["selected"] == 3 and not data["partial"]
    _check(app, ws, preview_pin=data["preview_pin"], output=tmp_path / "accepted.json")


def test_repeated_literal_can_overlap_itself(tmp_path: Path) -> None:
    app, ws, _ = _fixture(tmp_path, [_body("text/plain", "ababa")], value="aba")
    data = _check(app, ws)["data"]
    assert data["counts"]["conflict"] == 2 and data["change_sha256"] is None
    _fails("BULK_CONFLICT", app, ws, preview_pin=data["preview_pin"], output=tmp_path / "bad.json")
    args = {"exclude": [data["rows"][0]["site_id"]]}
    selected = _check(app, ws, **args)["data"]
    assert selected["counts"]["selected"] == selected["counts"]["excluded"] == 1
    out = tmp_path / "second.json"
    _check(app, ws, **args, preview_pin=selected["preview_pin"], output=out)
    loc = json.loads(out.read_bytes())["operations"][0]["binding"]["location"]
    assert loc == {"area": "request_text", "start": 2, "end": 5}


def test_candidate_pool_never_substitutes_a_representative_or_concatenation(tmp_path: Path) -> None:
    app, ws = pool_fixture(tmp_path)
    for identifier in (_VAR, "var_all"):
        _fails("BULK_SOURCE_INVALID", app, ws, variables=[identifier])


def test_scan_cap_cannot_waive_an_unseen_overlapping_range(tmp_path: Path) -> None:
    app, ws, _ = _fixture(tmp_path, [_body("text/plain", "aa," * 1023 + "aaa")], value="aa")
    data = _check(app, ws)["data"]
    assert data["blocker"] == "BULK_SCAN_LIMIT" and data["change_sha256"] is None
    out = tmp_path / "unsafe.json"
    _fails("BULK_SCAN_LIMIT", app, ws, allow_partial=True, preview_pin=data["preview_pin"],
           output=out)
    assert not out.exists() and app.store.load(ws).scenario_revision == 2


@pytest.mark.parametrize("secret", [_TOKEN, "PRIVATE/KEY~42"])
def test_review_conceals_other_rules_literal_in_pointer(tmp_path: Path, secret: str) -> None:
    payload = {"root": {"prefix-" + secret + "-tail": ["use-here", "use-here"]}}
    app, ws, _ = _fixture(tmp_path, [_body("application/json", json.dumps(payload))],
                          value=secret, second="use-here")
    args = {"variables": [_VAR, "other"]}
    data = _check(app, ws, **args)["data"]
    first, other = data["rows"]
    assert first["location"] == other["location"] == {"area": "request_json", "pointer_redacted":
                                                     True}
    encoded = secret.replace("~", "~0").replace("/", "~1")
    assert secret not in json.dumps(data) and encoded not in json.dumps(data)
    assert first["site_id"] != other["site_id"]
    opts = {**args, "exclude": [first["site_id"]]}
    selected = _check(app, ws, **opts)["data"]
    out = tmp_path / "pinned.json"
    _check(app, ws, **opts, preview_pin=selected["preview_pin"], output=out)
    binding = json.loads(out.read_bytes())["operations"][0]["binding"]
    assert binding["location"]["pointer"] == f"/root/prefix-{encoded}-tail/1"
