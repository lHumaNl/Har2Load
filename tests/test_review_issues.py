"""Offline evidence and privacy checks with synthetic captures and ordinary test bundles."""

import json
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application
from har2load.domain import Har2LoadError
from har2load.har_selection import select_har
from har2load.http1_convert import convert_http1
from har2load.review_issues import review_issues
from har2load.serialization import canonical_bytes
from tests.test_all_concat_workflow import _fixture as pool_workspace
from tests.test_delivery_verify import _capture, _digest, _entry
from tests.test_extractor_chains import _chain, _ops
from tests.test_parameter_application import changes, declarations, setup

type _Row = dict[str, Any]


def _import(folder: Path, entries: list[_Row]) -> tuple[Application, Path]:
    app, ws = Application(), folder / "ws"
    app.import_capture(_capture(folder, entries), ws)
    return app, ws


def _safe(result: _Row) -> None:
    text = json.dumps(result).lower()
    for token in ("private", "example.invalid", "bind_id", "orderid", "order_id",
                  "ext_id", "var_id", "error_order", '"ex_'):
        assert token not in text


def test_pinned_mismatch_and_overlap_are_independent(tmp_path: Path) -> None:
    app, ws, first, last = setup(tmp_path, target=8, producer_time=1001)
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    before = {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}
    result: Any = review_issues(app, ws, 2)
    assert review_issues(app, ws, 2) == result
    assert result["operation"] == "review.issues" and result["status"] == "ok"
    data = result["data"]
    _safe(result)
    base = {"binding_index": 0, "producer_import_index": 0, "import_index": 1}
    assert data["rows"] == [
        {"kind": "binding_different", **base}, {"kind": "timing_overlap", **base}]
    assert data["total"] == sum(data["counts"].values()) == 2
    assert data["generation_status"] == "not_supplied" and not data["write_performed"]
    assert data["native_validation"] == data["execution"] == "not_run"
    old: Any = review_issues(app, ws, 1)["data"]
    assert not old["rows"] and old["model_sha256"] != data["model_sha256"]
    assert old["capture_sha256"] == data["capture_sha256"] == _digest(tmp_path / "source.har")
    assert before == {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}


@pytest.mark.parametrize(("body", "kind", "status"), [
    ({}, "extraction_unverified", "unavailable"),
    ({"text": "{}"}, "extraction_failed", "missing"),
    ({"text": '{"id":"PrivateText"}'}, "extraction_failed", "type_mismatch"),
])
def test_extraction_status_and_unknown_timing(tmp_path: Path, body: _Row, kind: str,
                                             status: str) -> None:
    producer = _entry(0)
    producer.pop("time")
    producer["response"]["content"] = {"mimeType": "application/json", **body}
    app, ws = _import(tmp_path, [producer, _entry(1)])
    summary: Any = app.summary(ws)["data"]
    first, last = (r["id"] for r in summary["entries"])
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    result: Any = review_issues(app, ws, 2)
    _safe(result)
    rows = result["data"]["rows"]
    assert result["status"] == "ok"
    assert rows[0]["kind"] == "binding_unverified" and rows[0]["reason"] == "extraction_not_matched"
    assert rows[1]["kind"] == "timing_unknown"
    assert rows[2] == {"kind": kind, "status": status, "check_index": 0, "import_index": 0}


def test_partial_is_not_a_failure_even_without_a_binding(tmp_path: Path) -> None:
    entries = [_entry(0), _entry(1)]
    for entry in entries:
        entry["response"]["content"]["text"] = '{"ids":["a","b"],"rows":[{"id":"a"}]}'
    app, ws = _import(tmp_path, entries)
    summary: Any = app.summary(ws)["data"]
    first, last = (r["id"] for r in summary["entries"])
    ops = _ops(first, "old", {"dialect": "json_path_candidates_v1",
                              "expression": "$.ids[*]"}, random=True)
    ops += _ops(last, "hit", _chain("$.rows", where=[
        {"field": "id", "op": "==", "variable_id": "old"}], field="id"))
    app.changes_apply(ws, changes(tmp_path, first, ops))
    data: Any = review_issues(app, ws, 2)["data"]
    assert data["check_count"] == 2 and data["binding_count"] == 0
    assert data["rows"] == [{"kind": "extraction_unverified", "status": "partial",
                             "check_index": 0, "import_index": 1}]


def test_verified_pools_remain_unverified_dependencies(tmp_path: Path) -> None:
    app, ws = pool_workspace(tmp_path)
    data: Any = review_issues(app, ws, 2)["data"]
    assert data["counts"]["binding_unverified"] == 2
    assert {r["reason"] for r in data["rows"] if r["kind"] == "binding_unverified"} == {
        "random_one", "all_concat"}
    assert data["counts"]["extraction_failed"] == 0


@pytest.mark.parametrize("source", [
    {"kind": "external", "key": "PrivateKey", "initial_value": "PrivateSeed", "allow_empty": False},
    {"kind": "literal", "value": "PrivateSeed"},
    {"kind": "generated", "generator": "uuid"},
])
def test_non_extracted_counts_are_not_issues(tmp_path: Path, source: _Row) -> None:
    app, ws, first, last = setup(tmp_path, target="PrivateConsumption")
    binding, variable, _ = declarations(first, last)
    variable["variable"].update(name="PrivateName", value_type="string", source=source)
    app.changes_apply(ws, changes(tmp_path, first, [binding, variable]))
    result: Any = review_issues(app, ws, 2)
    _safe(result)
    data = result["data"]
    assert data["external_input_count"] == int(source["kind"] == "external")
    assert data["binding_count"] == data["non_extracted_bindings"][source["kind"]] == 1
    assert not data["rows"] and data["total"] == data["counts"]["binding_unverified"] == 0


def test_selected_conflict_does_not_survive_as_capture_error(tmp_path: Path) -> None:
    item = _entry(0)
    item["request"]["queryString"] = [{"name": "PrivateQuery", "value": "PrivateValue"}]
    app, ws = _import(tmp_path, [item])
    summary: Any = app.summary(ws)["data"]
    entity = summary["entries"][0]["id"]
    ops = [{"op": "resolve_representation", "exchange_id": entity,
            "location": "/request/queryString", "representation": "queryString"}]
    app.changes_apply(ws, changes(tmp_path, entity, ops))
    before: Any = review_issues(app, ws, 1)["data"]
    after: Any = review_issues(app, ws, 2)["data"]
    assert before["rows"] == [{"kind": "representation_unresolved", "import_index": 0,
                               "conflict_index": 0}]
    assert not after["rows"]


def test_failed_capture_body_gaps_and_bodyless_exceptions(tmp_path: Path) -> None:
    items = [_entry(i) for i in range(6)]
    items[0]["response"] = {"status": -1, "_failureText": "PrivateFailure"}
    items[1]["response"] = {"status": 200, "content": {"_file": "PrivatePath"}}
    items[2]["response"] = {"status": 204}
    items[3]["request"] = {"method": "HEAD", "url": "https://example.invalid"}
    items[3]["response"] = {"status": 200}
    items[4]["response"]["status"] = 503
    items[4]["request"].update(postData={}, bodySize=5)
    items[5]["request"]["url"] = False
    result: Any = review_issues(*_import(tmp_path, items), 1)
    _safe(result)
    rows = result["data"]["rows"]
    assert {r["import_index"] for r in rows} == {0, 1, 4, 5}
    assert {"FAILED_REQUEST", "STATUS_UNKNOWN", "HTTP_5XX", "TEXT_ABSENT", "EXTERNAL_CONTENT",
            "HAR_INVALID_FIELD"} <= {r.get("code") for r in rows}
    assert {"kind": "request_body_gap", "import_index": 4, "status": "unavailable"} in rows


def test_size_discrepancy_is_not_missing_content(tmp_path: Path) -> None:
    entry = _entry(0)
    entry["response"]["content"]["size"] = 0
    result: Any = review_issues(*_import(tmp_path, [entry]), 1)
    assert result["data"]["counts"]["response_body_gap"] == 0
    assert result["data"]["counts"]["response_body_conflict"] == 1


def test_empty_request_and_contradictory_framing_are_distinct(tmp_path: Path) -> None:
    items = [_entry(i) for i in range(6)]
    for i, item in enumerate(items):
        req = item["request"]
        req["bodySize"] = [-1, 42, 0, 0, 42, 0][i]
        if i in (0, 2):
            del req["postData"]
        elif i < 4:
            req["postData"]["text"] = ""
        else:
            req["postData"] = {"mimeType": "application/x-www-form-urlencoded", "params": []}
    items[0]["request"]["headers"].append({"name": "Content-Length", "value": "42"})
    data: Any = review_issues(*_import(tmp_path, items), 1)["data"]
    assert [r["import_index"] for r in data["rows"] if r["kind"] == "request_body_gap"] == [
        0, 1, 4]


def test_bounded_preview_complete_private_export_no_overwrite(tmp_path: Path) -> None:
    items = [dict(_entry(i), _error="PrivateFailure") for i in range(40)]
    app, ws = _import(tmp_path, items)
    result: Any = review_issues(app, ws, 1)
    data = result["data"]
    assert result["truncated"] and data["rows_truncated"] and result["continuation"] is None
    assert len(data["rows"]) == 32 and data["total"] == data["counts"]["capture_error"] == 40
    output = tmp_path / "issues.json"
    saved: Any = review_issues(app, ws, 1, output=output)
    doc = json.loads(output.read_bytes())
    _safe(doc)
    assert not saved["truncated"] and "rows" not in saved["data"]
    assert saved["data"]["output_sha256"] == _digest(output) and saved["data"]["write_performed"]
    assert doc["counts"] == data["counts"] and not doc["rows_truncated"]
    assert [r["import_index"] for r in doc["rows"]] == list(range(40))
    assert doc["rows"][:32] == data["rows"]
    with pytest.raises(Har2LoadError) as err:
        review_issues(app, ws, 1, output=output)
    assert err.value.code == "VIEW_DESTINATION_EXISTS"


def test_partial_generation_error_is_evidence_not_review_failure(tmp_path: Path) -> None:
    item = _entry(0)
    item["request"]["headers"].append({"name": "X-Private0", "value": "PrivateValue"})
    app, ws = _import(tmp_path, [item])
    bundle = tmp_path / "bundle"
    app.generate(ws, output=bundle)
    result: Any = review_issues(app, ws, 1, bundle=bundle)
    _safe(result)
    assert result["status"] == "ok" and result["data"]["generation_status"] == "partial"
    assert result["data"]["rows"] == [{
        "kind": "generation_error", "import_index": 0, "target": "loadrunner",
        "code": "LOADRUNNER_DUPLICATE_HEADER_UNSUPPORTED", "diagnostic_index": 0}]


def _selected(folder: Path) -> tuple[Path, Path, Path]:
    entries = [_entry(i, "HTTP/2") for i in range(3)]
    entries[1]["request"]["headers"].append({"name": "Cookie", "value": "PrivateCookie=abc"})
    entries[2]["request"]["postData"]["text"] = '{"orderId":8}'
    source = _capture(folder, entries)
    plan, selection, converted = (folder / p for p in ("plan", "sel", "v1.har"))
    plan.write_text(json.dumps({
        "schema_version": "1.0", "index_base": 0, "source_sha256": _digest(source),
        "decisions": [{"start": 0, "end": 0, "action": "exclude", "reason": "manual"},
                      {"start": 1, "end": 2, "action": "keep", "reason": "business"}]}))
    select_har(source, plan, selection)
    convert_http1(selection / "selected.har", converted)
    return source, selection, converted


def _bundle(folder: Path) -> tuple[Application, Path, dict[str, Path]]:
    source, selection, converted = _selected(folder)
    before, bundle = selection / "selected.har", folder / "bundle"
    app, ws = Application(), folder / "ws"
    app.import_capture(converted, ws)
    summary: Any = app.summary(ws)["data"]
    first, last = (r["id"] for r in summary["entries"])
    app.changes_apply(ws, changes(folder, first, declarations(first, last)))
    app.generate(ws, targets=("jmeter",), output=bundle)
    return app, ws, dict(bundle=bundle, source=source, selection=selection, before_http1=before)


def test_pinned_generation_and_original_indices_require_evidence(tmp_path: Path) -> None:
    app, ws, paths = _bundle(tmp_path)
    plain: Any = review_issues(app, ws, 2, bundle=paths["bundle"])["data"]
    assert "source_index" not in json.dumps(plain["rows"])
    result: Any = review_issues(app, ws, 2, **paths)
    _safe(result)
    data = result["data"]
    assert data["generation_status"] == "generated" and data["source_sha256"] == _digest(
        paths["source"])
    assert data["manifest_sha256"] == _digest(paths["bundle"] / "manifest.json")
    assert data["review_pin"] != plain["review_pin"]
    assert data["rows"][0] == {"kind": "binding_different", "binding_index": 0,
                               "import_index": 1, "source_index": 2,
                               "producer_import_index": 0, "producer_source_index": 1}
    assert data["counts"]["generation_warning"] == 1
    assert data["rows"][1]["code"] == "GENERATION_COOKIE_AUTH_UNVERIFIED"
    assert data["rows"][1]["import_index"] is None


def test_extra_diagnostic_never_echoes_arbitrary_fields(tmp_path: Path) -> None:
    app, ws, paths = _bundle(tmp_path)
    report, manifest = (paths["bundle"] / f"{p}.json" for p in ("report", "manifest"))
    doc, pins = json.loads(report.read_bytes()), json.loads(manifest.read_bytes())
    doc["generation"]["diagnostics"].append({
        "target": "jmeter", "severity": "warning", "code": "PRIVATE_CODE",
        "entity_id": doc["scenario"]["ordered_exchange_ids"][1], "message": "PrivateFailure"})
    report.write_bytes(canonical_bytes(doc))
    pins["report_sha256"] = pins["files"]["report.json"] = _digest(report)
    manifest.write_bytes(canonical_bytes(pins))
    result: Any = review_issues(app, ws, 2, **paths)
    _safe(result)
    assert result["data"]["rows"][-1] == {
        "kind": "generation_warning", "target": "jmeter", "diagnostic_index": 1,
        "code": "OTHER", "import_index": 1, "source_index": 2}


@pytest.mark.parametrize("part", ["revision", "source", "selection", "before_http1", "bundle"])
def test_unverified_inputs_fail_before_publication(tmp_path: Path, part: str) -> None:
    app, ws, paths = _bundle(tmp_path)
    output = tmp_path / "must-not-exist"
    if part != "revision":
        path = paths[part]
        if path.is_dir():
            path /= "selection-map.json" if part == "selection" else "report.json"
            path.write_bytes(path.read_bytes() + b"PrivateTampering")
        else:
            path.write_bytes(path.read_bytes().replace(b"PrivatePath", b"PrivateTampering"))
    with pytest.raises(Har2LoadError) as err:
        review_issues(app, ws, 1 if part == "revision" else 2, **paths, output=output)
    assert err.value.exit_code == 3 and not output.exists()
    assert "Private" not in str(err.value)


@pytest.mark.parametrize("revision", [None, 0, -1, True])
def test_explicit_revision_required(tmp_path: Path, revision: Any) -> None:
    with pytest.raises(Har2LoadError) as err:
        review_issues(Application(), tmp_path, revision)
    assert err.value.code == "ARGUMENT_INVALID"


@pytest.mark.parametrize("argument", ["source", "selection", "before_http1"])
def test_cannot_supply_provenance_without_bundle(tmp_path: Path, argument: str) -> None:
    with pytest.raises(Har2LoadError) as err:
        review_issues(Application(), tmp_path, 1, **{argument: tmp_path})
    assert err.value.code == "REVIEW_ARGUMENT_INVALID"


def test_cannot_publish_inside_inputs(tmp_path: Path) -> None:
    app, ws, paths = _bundle(tmp_path)
    for folder in (ws, paths["bundle"], paths["selection"]):
        output = folder / "issues.json"
        with pytest.raises(Har2LoadError) as err:
            review_issues(app, ws, 2, **paths, output=output)
        assert err.value.code == "VIEW_OUTPUT_UNSAFE" and not output.exists()
