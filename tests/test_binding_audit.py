"""Synthetic, revision-pinned evidence only. No target execution."""

import json
from pathlib import Path
from typing import Any, cast

import pytest

from har2load import binding_audit
from har2load.application import Application
from har2load.binding_audit import audit_bindings
from har2load.cli import main
from har2load.domain import Har2LoadError
from tests import test_extension_application as extensions
from tests.test_all_concat_workflow import _fixture as pool_workspace
from tests.test_parameter_application import changes, declarations, files, setup

type _Row = dict[str, Any]
_URL = "https://private.example.invalid/"
_SECRET = "PRIVATE_PAYLOAD"


def _capture(path: Path, request: _Row,
             value: object = _SECRET) -> tuple[Application, Path, str, str]:
    source, ws = path / "synthetic.har", path / "workspace"
    source.write_text(json.dumps({"log": {"entries": [
        {"request": {"method": "GET", "url": _URL},
         "response": {"status": 200, "content": {
             "mimeType": "application/json", "text": json.dumps({"id": value})}}},
        {"request": {"method": "POST", "url": _URL, **request}, "response": {"status": 200}},
    ]}}))
    app = Application()
    app.import_capture(source, ws)
    entries = cast(_Row, app.summary(ws)["data"])["entries"]
    return app, ws, entries[0]["id"], entries[1]["id"]


def _operations(producer: str, consumer: str, *locations: _Row) -> list[_Row]:
    _, variable, extractor = declarations(producer, consumer)
    variable["variable"].update(value_type="string", sensitive=True)
    return [variable, extractor, *[
        {"op": "upsert_binding", "binding": {
            "id": f"bind{i}", "variable_id": "var_id", "exchange_id": consumer,
            "location": location,
        }} for i, location in enumerate(locations)
    ]]


def _data(app: Application, ws: Path, revision: int = 2) -> _Row:
    return cast(_Row, audit_bindings(app, ws, revision, offset=0, limit=20)["data"])


def test_different_is_not_a_failure_or_native_verdict(tmp_path: Path) -> None:
    app, ws, producer, consumer = setup(tmp_path, target=8, producer_time=1000)
    app.changes_apply(ws, changes(tmp_path, producer, declarations(producer, consumer)))
    before = files(ws)
    result = audit_bindings(app, ws, 2, offset=0, limit=50)
    assert result["operation"] == "audit.bindings" and result["status"] == "ok"
    data = cast(_Row, result["data"])
    assert data["model_contract"] == "valid" and data["verification"] == "recorded_bindings_only"
    assert data["execution"] == data["native_validation"] == "not_run"
    assert data["target_readiness"] == "not_evaluated"
    assert data["rows"] == [{
        "binding_index": 0, "binding_id": "bind_id", "variable_id": "var_id",
        "extractor_id": "ext_id", "source_kind": "extracted", "value_type": "integer",
        "area": "request_json", "consumer_exchange_id": consumer,
        "producer_exchange_id": producer, "extraction_status": "matched",
        "status": "different", "timing": "ordered", "reason": None,
    }]
    assert _data(app, ws, 1)["total"] == 0
    assert files(ws) == before


@pytest.mark.parametrize(("body", "target", "kind", "status", "extraction"), [
    ('{"id":null}', None, "null", "equal", "matched"),
    ('{"id":false}', False, "boolean", "equal", "matched"),
    ('{"id":true}', 1, "integer", "unverified", "type_mismatch"),
    ('{"id":7.00}', 7, "integer", "equal", "matched"),
    ('{"id":7.00000000000000000001}', 7, "number", "different", "matched"),
    ('{"id":"7"}', 7, "number", "unverified", "type_mismatch"),
    ('{"id":""}', "", "string", "unverified", "empty"),
    ("{}", None, "null", "unverified", "missing"),
    ("{", 7, "integer", "unverified", "invalid"),
])
def test_exact_json_and_overlap(tmp_path: Path, body: str, target: object, kind: str,
                                status: str, extraction: str) -> None:
    app, ws, producer, consumer = setup(tmp_path, body, target, producer_time=1001)
    ops = declarations(producer, consumer)
    ops[1]["variable"]["value_type"] = kind
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    row = _data(app, ws)["rows"][0]
    assert row["timing"] == "overlap"
    assert (row["status"], row["extraction_status"]) == (status, extraction)
    assert row["reason"] == ("extraction_not_matched" if status == "unverified" else None)


def test_recorded_text_is_not_decoded_or_normalized(tmp_path: Path) -> None:
    value = "x%2B+"
    request = {"headers": [{"name": "X-Key", "value": v} for v in ("other", value)],
               "postData": {"mimeType": "text/plain", "text": "é" + value + "!"}}
    app, ws, producer, consumer = _capture(tmp_path, request, value)
    ops = _operations(producer, consumer, {"area": "request_text", "start": 1, "end": 6},
                      {"area": "request_header", "index": 1},
                      {"area": "request_header", "index": 0})
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    data = _data(app, ws)
    assert [r["status"] for r in data["rows"]] == ["equal", "equal", "different"]
    assert data["timing_counts"] == {"unknown": 3, "ordered": 0, "overlap": 0, "not_applicable": 0}


def test_decode_once_after_splitting_and_preserve_path_plus(tmp_path: Path) -> None:
    fields = "id=no&id=a%2B%252F+%2F"
    request = {"url": _URL + "a+%252F%20%2F?" + fields, "postData": {
        "mimeType": "application/x-www-form-urlencoded", "text": fields}}
    app, ws, producer, consumer = _capture(tmp_path, request, "a+%2F /")
    ops = _operations(producer, consumer, {"area": "request_query", "index": 1},
                      {"area": "request_form", "index": 1}, {"area": "request_path", "index": 0})
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    assert _data(app, ws)["counts"] == {"equal": 3, "different": 0, "unverified": 0}


def test_non_string_producer_uses_exact_scalar_spelling_for_text_slots(tmp_path: Path) -> None:
    app, ws, producer, consumer = _capture(tmp_path, {"url": _URL + "true?q=True"}, True)
    ops = _operations(producer, consumer, {"area": "request_path", "index": 0},
                      {"area": "request_query", "index": 0})
    ops[0]["variable"]["value_type"] = "boolean"
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    assert [row["status"] for row in _data(app, ws)["rows"]] == ["equal", "different"]


def test_invalid_path_encoding_is_local_to_selected_segment(tmp_path: Path) -> None:
    app, ws, producer, consumer = _capture(tmp_path, {"url": _URL + "%zz/%FF/%/ok"}, "ok")
    ops = _operations(producer, consumer, *[{"area": "request_path", "index": i} for i in range(4)])
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    data = _data(app, ws)
    assert data["counts"] == {"equal": 1, "different": 0, "unverified": 3}
    assert [r["reason"] for r in data["rows"]] == ["invalid_encoding"] * 3 + [None]


@pytest.mark.parametrize(("area", "request_fields"), [
    ("request_query", {"url": _URL + "?x=%x"}),
    ("request_form", {"postData": {"mimeType": "application/x-www-form-urlencoded",
                                   "text": "x=%FF"}}),
])
def test_invalid_form_encoding_fails_before_audit(tmp_path: Path, area: str,
                                                  request_fields: _Row) -> None:
    app, ws, producer, consumer = _capture(tmp_path, request_fields)
    ops = _operations(producer, consumer, {"area": area, "index": 0})
    with pytest.raises(Har2LoadError) as error:
        app.changes_apply(ws, changes(tmp_path, producer, ops))
    assert error.value.code == "BINDING_TARGET_INVALID"
    assert _data(app, ws, 1)["total"] == 0


def test_selected_arrays_are_not_decoded_twice(tmp_path: Path) -> None:
    value = "%2B+"
    pairs = [{"name": "q", "value": value}]
    request = {"url": _URL + "?q=other", "queryString": pairs, "postData": {
        "mimeType": "application/x-www-form-urlencoded", "text": "q=other", "params": pairs}}
    app, ws, producer, consumer = _capture(tmp_path, request, value)
    ops = _operations(producer, consumer, {"area": "request_query", "index": 0},
                      {"area": "request_form", "index": 0})
    for location, choice in [("queryString", "queryString"), ("postData/params", "params")]:
        ops.append({"op": "resolve_representation", "exchange_id": consumer,
                    "location": "/request/" + location, "representation": choice})
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    assert _data(app, ws)["counts"]["equal"] == 2


def test_public_rows_omit_payloads_dynamic_names_and_unsafe_ids(tmp_path: Path) -> None:
    request = {"postData": {"mimeType": "application/json",
                            "text": json.dumps({"PRIVATE_KEY/~": _SECRET})}}
    app, ws, producer, consumer = _capture(tmp_path, request)
    location = {"area": "request_json", "pointer": "/PRIVATE_KEY~1~0"}
    v, e, b = _operations(producer, consumer, location)
    v["variable"].update(id="PRIVATE_VAR", name="PRIVATE_NAME", purpose="PRIVATE_PURPOSE")
    v["variable"]["source"]["extractor_id"] = e["extractor"]["id"] = "PRIVATE_EXTRACTOR"
    b["binding"].update(id="PRIVATE_BINDING", variable_id="PRIVATE_VAR")
    app.changes_apply(ws, changes(tmp_path, producer, [v, e, b]))
    result = audit_bindings(app, ws, 2, offset=0, limit=20)
    assert "private" not in json.dumps(result).lower()
    row = cast(_Row, result["data"])["rows"][0]
    assert row["binding_id"] is row["variable_id"] is row["extractor_id"] is None
    assert row["binding_index"] == 0 and row["status"] == "equal"


@pytest.mark.parametrize("source", [
    {"kind": "literal", "value": _SECRET},
    {"kind": "external", "key": "PRIVATE_INPUT", "initial_value": _SECRET, "allow_empty": False},
    {"kind": "generated", "generator": "uuid"},
])
def test_non_extracted_never_uses_seeds_or_orphan_extractor(tmp_path: Path, source: _Row) -> None:
    app, ws, producer, consumer = setup(tmp_path, json.dumps({"id": _SECRET}), _SECRET)
    ops = declarations(producer, consumer)
    ops[1]["variable"].update(value_type="string", source=source)
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    result = _data(app, ws)
    assert "PRIVATE" not in json.dumps(result)
    row = result["rows"][0]
    assert row["status"] == "unverified" and row["reason"] == "not_extracted"
    assert row["producer_exchange_id"] is row["extraction_status"] is None
    assert row["timing"] == "not_applicable"


def test_authored_code_is_not_evidence(tmp_path: Path) -> None:
    app, ws, entity = extensions.setup(tmp_path)
    app.changes_apply(ws, extensions.changes(tmp_path, entity, extensions.operations(entity)))
    row = _data(app, ws)["rows"][0]
    assert row["source_kind"] == "agent_code" and "PRIVATE" not in json.dumps(row)
    assert row["reason"] == "not_extracted" and row["status"] == "unverified"


def test_valid_pools_are_not_selected_or_assembled(tmp_path: Path) -> None:
    app, ws = pool_workspace(tmp_path)
    data = _data(app, ws)
    assert data["counts"] == {"equal": 0, "different": 0, "unverified": 2}
    assert {row["reason"] for row in data["rows"]} == {"random_one", "all_concat"}
    assert all(row["extraction_status"] == "matched" for row in data["rows"])


def test_cli_default_page_and_totals_include_unverified_off_page(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    headers = [{"name": "X-Private", "value": _SECRET} for _ in range(21)]
    app, ws, producer, consumer = _capture(tmp_path, {"headers": headers})
    locations = [{"area": "request_header", "index": i} for i in range(len(headers))]
    ops = _operations(producer, consumer, *locations)
    ops[1]["extractor"]["selector"]["expression"] = "$.missing"
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    assert main(["audit", "bindings", "--workspace", str(ws), "--revision", "2"]) == 0
    output = capsys.readouterr()
    assert "private" not in (output.out + output.err).lower()
    result = json.loads(output.out)
    assert result["data"]["counts"]["unverified"] == 21
    assert len(result["data"]["rows"]) == 20
    assert result["continuation"] == {"revision": 2, "offset": 20, "limit": 20}


def test_pages_count_full_revision_and_reuse_one_table(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    app, ws, producer, consumer = _capture(tmp_path, {"url": _URL + "?x=7&x=8&x=7"}, "7")
    locations = [{"area": "request_query", "index": i} for i in range(3)]
    ops = _operations(producer, consumer, *locations)
    app.changes_apply(ws, changes(tmp_path, producer, ops))
    calls: list[str] = []
    parse = binding_audit._form
    monkeypatch.setattr(binding_audit, "_form", lambda text: calls.append(text) or parse(text))
    first = audit_bindings(app, ws, 2, offset=0, limit=2)
    assert len(calls) == 1 and first["truncated"]
    assert first["continuation"] == {"offset": 2, "limit": 2, "revision": 2}
    app.changes_apply(ws, changes(tmp_path, producer, [{"op": "remove_binding", "id": "bind2"}],
                                  "remove", 2))
    last = audit_bindings(app, ws, **cast(_Row, first["continuation"]))
    data = cast(_Row, last["data"])
    assert data["counts"] == cast(_Row, first["data"])["counts"] == {
        "equal": 2, "different": 1, "unverified": 0}
    assert last["continuation"] is None and data["rows"][0]["binding_index"] == 2
    assert data["total"] == 3 and _data(app, ws, 3)["total"] == 2


@pytest.mark.parametrize(("revision", "offset", "limit", "code"), [
    (1, -1, 1, "VIEW_RANGE_INVALID"), (1, 0, 0, "VIEW_RANGE_INVALID"),
    (1, 0, 51, "VIEW_RANGE_INVALID"), (0, 0, 20, "ARGUMENT_INVALID"),
    (True, 0, 20, "ARGUMENT_INVALID"), (None, 0, 20, "ARGUMENT_INVALID"),
])
def test_arguments_rejected_before_load(tmp_path: Path, revision: Any, offset: int,
                                        limit: int, code: str) -> None:
    with pytest.raises(Har2LoadError) as error:
        audit_bindings(Application(), tmp_path, revision, offset=offset, limit=limit)
    assert error.value.code == code
