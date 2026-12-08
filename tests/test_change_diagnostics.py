"""Synthetic, value-free changeset failures at parse, edit, evidence and final-model gates."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application, error_response
from har2load.cli import main
from har2load.domain import Har2LoadError
from tests.test_extensions import helper
from tests.test_parameter_application import changes, declarations, setup
from tests.test_scenario import REQUEST_MIME, change_document, import_entries, raw_entry, resolve

PRIVATE = "ghp_" + "test" * 9  # Synthetic credential-shaped value for leak checks.
type Row = dict[str, Any]


def _snapshot(workspace: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in workspace.rglob("*") if path.is_file()}


def _reject(app: Application, workspace: Path, change: Path) -> Har2LoadError:
    before = _snapshot(workspace)
    failures = []
    for verb, action in (("validate", app.changes_validate), ("apply", app.changes_apply)):
        with pytest.raises(Har2LoadError) as caught:
            action(workspace, change)
        err = caught.value
        assert err.exit_code == 3
        assert PRIVATE not in json.dumps(error_response("changes." + verb, err))
        assert PRIVATE not in repr(vars(err))
        assert _snapshot(workspace) == before
        failures.append(err)
    assert vars(failures[0]) == vars(failures[1])
    return failures[0]


@pytest.mark.parametrize(("update", "code", "reason", "field"), [
    ({"location": {"area": "request_json", "pointer": "/" + PRIVATE}},
     "BINDING_TARGET_INVALID", "does not exist", "location/pointer"),
    ({"variable_id": PRIVATE}, "PARAMETER_INVALID", "Referenced variable", "variable_id"),
    ({"exchange_id": PRIVATE}, "PARAMETER_INVALID", "unknown exchange", "exchange_id"),
    ({}, "BINDING_TYPE_MISMATCH", "scalar type", "location/pointer"),
])
def test_final_binding_diagnostics(tmp_path: Path, update: Row, code: str,
                                   reason: str, field: str) -> None:
    app, ws, producer, consumer = setup(tmp_path, target=PRIVATE)
    ops = declarations(producer, consumer)
    ops[0]["binding"].update(update)
    # Record order and operation order differ; only the second upsert survives.
    ops = [deepcopy(ops[0]), ops[2], ops[0], ops[1]]
    error = _reject(app, ws, changes(tmp_path, producer, ops))
    assert error.code == code and reason in str(error)
    assert (error.operation_index, error.record_id) == (2, "bind_id")
    assert error.entity_id == (None if "exchange_id" in update else consumer)
    assert error.location == "/operations/2/binding/" + field


@pytest.mark.parametrize(("kind", "field", "reason"), [
    ("pointer", "/binding/location/pointer", "RFC 6901"),
    ("type", "/variable/value_type", "scalar type"),
    ("shape", "", "shape"),
    ("selector", "/extractor/selector", "selector"),
    ("unknown", "", "shape"),
])
def test_malformed_operation_has_local_schema_path_only(tmp_path: Path, kind: str,
                                                        field: str, reason: str) -> None:
    app, ws, producer, consumer = setup(tmp_path)
    binding, variable, first = declarations(producer, consumer)
    binding["binding"].update(id=PRIVATE, location={"area": "request_json", "pointer": PRIVATE})
    variable["variable"].update(id=PRIVATE, value_type=PRIVATE)
    invalid_selector = deepcopy(first)
    invalid_selector["extractor"]["selector"] = {PRIVATE: PRIVATE}
    bad = {"pointer": binding, "type": variable, "shape": {**first, PRIVATE: PRIVATE},
           "unknown": {"op": PRIVATE}, "selector": invalid_selector}[kind]
    error = _reject(app, ws, changes(tmp_path, producer, [first, bad]))
    assert (error.code, error.operation_index) == ("CHANGE_INVALID", 1)
    assert error.record_id == ("ext_id" if kind == "selector" else None)
    assert error.location == "/operations/1" + field and reason in str(error)


def test_retained_binding_not_misattributed_to_removal(tmp_path: Path) -> None:
    app, ws, producer, consumer = setup(tmp_path)
    change = changes(tmp_path, producer, declarations(producer, consumer))
    assert app.changes_validate(ws, change)["data"]["proposed_revision"] == 2
    app.changes_apply(ws, change)
    assert app.changes_apply(ws, change)["data"]["replayed"] is True
    removal = changes(tmp_path, producer, [{"op": "remove_variable", "id": "var_id"}],
                      identifier="remove", base=2)
    error = _reject(app, ws, removal)
    assert (error.operation_index, error.record_id, error.entity_id) == (None, "bind_id", consumer)
    assert error.location == "/parameters/bindings/0/variable_id"


def test_unattributable_final_dependency_cycle_has_no_operation(tmp_path: Path) -> None:
    app, ws, producer, _ = setup(tmp_path)
    ops = [{"op": "upsert_helper", "helper": helper(id=k, symbol=k, depends_on=[d], source=PRIVATE)}
           for k, d in (("first", "second"), ("second", "first"))]
    error = _reject(app, ws, changes(tmp_path, producer, ops))
    assert error.code == "EXTENSION_INVALID"
    assert (error.operation_index, error.record_id, error.entity_id) == (None, None, None)


@pytest.mark.parametrize(("row", "code", "path"), [
    ({"location": "/request/" + PRIVATE}, "EVIDENCE_PATH_MISSING", "/evidence/1/location"),
    ({"location": "/response/headers/0/name"}, "EVIDENCE_PATH_MISSING", "/response/headers/0/name"),
    ({"location": "~" + PRIVATE}, "CHANGE_INVALID", "/evidence/1/location"),
    ({"exchange_id": PRIVATE}, "SCENARIO_INVALID", "/evidence/1/exchange_id"),
    ({PRIVATE: PRIVATE}, "CHANGE_INVALID", "/evidence/1"),
])
def test_evidence_does_not_blame_operations(tmp_path: Path, row: Row, code: str, path: str) -> None:
    app, ws, producer, consumer = setup(tmp_path)
    change = changes(tmp_path, producer, declarations(producer, consumer))
    document = json.loads(change.read_bytes())
    document["evidence"].append({**document["evidence"][0], **row})
    change.write_text(json.dumps(document))
    error = _reject(app, ws, change)
    assert (error.operation_index, error.code, error.location) == (None, code, path)
    assert error.entity_id == (producer if code == "EVIDENCE_PATH_MISSING" else None)


@pytest.mark.parametrize("record_id", [PRIVATE, "sk_live_secret"])
def test_credential_shaped_record_id_suppressed_without_losing_index(tmp_path: Path,
                                                                     record_id: str) -> None:
    app, ws, producer, consumer = setup(tmp_path)
    ops = declarations(producer, consumer)
    ops[0]["binding"].update(id=record_id, exchange_id=PRIVATE)
    error = _reject(app, ws, changes(tmp_path, producer, ops))
    assert (error.operation_index, error.record_id, error.entity_id) == (0, None, None)


def test_edit_failure_points_to_known_field_not_unknown_id(tmp_path: Path) -> None:
    app, ws, producer, consumer = setup(tmp_path)
    ops = [*declarations(producer, consumer), {"op": "remove_extractor", "id": PRIVATE}]
    error = _reject(app, ws, changes(tmp_path, producer, ops))
    assert error.code == "PARAMETER_INVALID" and "does not exist" in str(error)
    assert (error.operation_index, error.record_id, error.location) == (3, None, "/operations/3/id")


def test_non_domain_parser_error_localized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, ws, producer, consumer = setup(tmp_path)
    ops = declarations(producer, consumer)

    def reject_selector(*_: object) -> None:
        raise ValueError(PRIVATE)

    monkeypatch.setattr("har2load.parameters.validate_selector", reject_selector)
    error = _reject(app, ws, changes(tmp_path, producer, ops))
    assert (error.code, error.operation_index, error.location) == (
        "CHANGE_INVALID", 2, "/operations/2")


@pytest.mark.parametrize("verb", ["validate", "apply"])
def test_cli_serializes_safe_context(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                     verb: str) -> None:
    _, ws, producer, consumer = setup(tmp_path)
    ops = declarations(producer, consumer)
    ops[0]["binding"]["location"]["pointer"] = "/" + PRIVATE
    diag = _cli_rejection(verb, ws, changes(tmp_path, producer, ops), capsys)
    assert diag["operation_index"] == 0
    assert (diag["record_id"], diag["entity_id"]) == ("bind_id", consumer)
    assert diag["location"] == "/operations/0/binding/location/pointer"


def _cli_rejection(verb: str, ws: Path, change: Path, capsys: pytest.CaptureFixture[str]) -> Row:
    before = _snapshot(ws)
    assert main(["changes", verb, str(change), "--workspace", str(ws)]) == 3
    output = capsys.readouterr()
    assert output.err == "" and PRIVATE not in output.out
    assert _snapshot(ws) == before
    return json.loads(output.out)["diagnostics"][0]


@pytest.mark.parametrize("verb", ["validate", "apply"])
def test_invalid_pointer_keeps_safe_id_but_no_unverified_exchange(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], verb: str,
) -> None:
    _, ws, producer, consumer = setup(tmp_path)
    binding, _, first = declarations(producer, consumer)
    binding["binding"]["location"]["pointer"] = "~" + PRIVATE
    diag = _cli_rejection(verb, ws, changes(tmp_path, producer, [first, binding]), capsys)
    assert diag["code"] == "CHANGE_INVALID" and "RFC 6901" in diag["message"]
    assert (diag["operation_index"], diag["record_id"], diag["entity_id"]) == (1, "bind_id", None)
    assert diag["location"] == "/operations/1/binding/location/pointer"


@pytest.mark.parametrize("verb", ["validate", "apply"])
@pytest.mark.parametrize(("index", "reason"), [(3, "out of range"), (0, "not Content-Type")])
def test_header_selection_points_to_index_with_specific_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], verb: str, index: int, reason: str,
) -> None:
    entry: Row = raw_entry()
    entry["request"]["headers"][0] = {"name": PRIVATE, "value": PRIVATE}
    capture = import_entries(entry)
    source, ws, change = tmp_path / "source.har", tmp_path / "ws", tmp_path / "change.json"
    source.write_bytes(capture.raw_bytes)
    Application().import_capture(source, ws)
    op = resolve(capture, REQUEST_MIME, "header", header_index=index)
    change.write_text(json.dumps(change_document(capture, resolve(capture), op)))
    diag = _cli_rejection(verb, ws, change, capsys)
    assert diag["code"] == "SCENARIO_INVALID" and reason in diag["message"]
    assert (diag["operation_index"], diag["entity_id"]) == (1, capture.exchanges[0].id)
    assert diag["location"] == "/operations/1/header_index"
