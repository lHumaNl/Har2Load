"""Synthetic, already-generated bundles only; no native execution or traffic."""

import json
import xml.etree.ElementTree as ET
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application
from har2load.domain import Capture, Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.exchange_review_rows import rows
from har2load.importer import HarImporter
from har2load.jmeter import ARTIFACT
from har2load.jmeter_composition import _parse
from tests.test_compose_business_layout import layout
from tests.test_parameter_application import changes, declarations, setup

type _Bundle = tuple[Capture, dict[str, Any], dict[str, Any], ET.Element]
_SECRET = "PRIVATE_DO_NOT_EMIT"
_ORIGIN = "https://example.invalid"


def _entry(method: str = "GET") -> dict[str, Any]:
    fields = [("Connection", "X-Drop"), ("X-Drop", _SECRET), ("Host", "example.invalid"),
              ("X-Duplicate", _SECRET), ("X-Duplicate", "different"), ("User-Agent", _SECRET),
              ("Referer", _ORIGIN + "/?token=" + _SECRET), ("Cookie", "key=" + _SECRET)]
    request: dict[str, Any] = {
        "method": method, "url": _ORIGIN + "/same?token=" + _SECRET + "#fragment",
        "headers": [{"name": name, "value": value} for name, value in fields]}
    if method == "POST":
        request["postData"] = {"text": "key=" + _SECRET, "mimeType":
                               "application/x-www-form-urlencoded"}
    return {"comment": "endpoint?private=" + _SECRET,
            "request": request, "response": {"status": 200, "content": {"mimeType": "text/plain",
                                                                       "text": "ok"}}}


def _import(path: Path, entries: list[dict[str, Any]]) -> tuple[Application, Path]:
    source, workspace = path / "source.har", path / "w"
    source.write_text(json.dumps({"log": {"entries": entries}}))
    app = Application()
    app.import_capture(source, workspace)
    return app, workspace


def _bundle(app: Application, workspace: Path, **options: Any) -> _Bundle:
    snapshot = app.store.load(workspace)
    destination = workspace.parent / "generated"
    app.generate(workspace, targets=("jmeter",), output=destination, **options)
    report = json.loads((destination / "report.json").read_bytes())
    assert report["targets"]["jmeter"]["status"] == "generated"
    return (HarImporter().parse(snapshot.raw_bytes), snapshot.scenario, report,
            _parse((destination / ARTIFACT).read_bytes()))


@pytest.fixture
def bundle(tmp_path: Path) -> _Bundle:
    return _bundle(*_import(tmp_path, [_entry(), _entry()]), include_query=True)


def test_duplicate_labels_do_not_disclose_data_or_break_identity(bundle: _Bundle) -> None:
    capture, _, report, _ = bundle
    maps = [m for m in report["source_map"] if m["kind"] == "request"]
    assert maps[0]["locator"]["component_path"] == maps[1]["locator"]["component_path"]
    page: Any = rows(*bundle, [3, 5], 1, 1)
    assert len(page) == 1
    row = page[0]
    assert (row["exchange_id"], row["import_index"], row["source_index"]) == (
        capture.exchanges[1].id, 1, 5)
    assert row["source_path"] == row["emitted_path"] == "/same"
    assert row["method"] == "GET" and row["step_ordinal"] == 1
    assert row["argument_representation"] == "editable" and row["emitted_body"] == "none"
    assert [h["disposition"] for h in row["headers"]["items"]] == [
        "omitted", "omitted", "rewritten", "retained", "retained", "rewritten",
        "rewritten", "omitted"]
    assert _SECRET not in json.dumps(page) and "example.invalid" not in json.dumps(page)


def test_form_arguments_are_body_for_post_and_separate_from_query(tmp_path: Path) -> None:
    bundle = _bundle(*_import(tmp_path, [_entry("POST")]))
    row: Any = rows(*bundle, None, 0, 1)[0]
    assert row["source_index"] is None
    assert row["source_body"] == "text" and row["emitted_body"] == "form_arguments"
    assert row["emitted_body_kind"] == row["source_body_kind"] == "form"
    assert row["headers"]["items"][-1] == {
        "name": "Content-Type", "index": None, "disposition": "added"}
    assert _SECRET not in json.dumps(row)


def test_runtime_producers_consumers_and_source_ids(tmp_path: Path) -> None:
    app, workspace, first, last = setup(tmp_path)
    app.changes_apply(workspace, changes(tmp_path, first, declarations(first, last)))
    out = tmp_path / "bundle"
    app.generate(workspace, targets=("jmeter",), output=out)
    verified = review_exchanges(app, workspace, out, source=None, selection=None, offset=0,
                                limit=2, review_pin=None)
    first_row, last_row = verified["data"]["rows"]
    source = {"variable_id": "var_id", "source_kind": "extracted", "extractor_id": "ext_id"}
    assert first_row["producers"] == {"count": 1, "items": [source]}
    assert first_row["extractors"] == {"count": 1, "items": ["ext_id"]}
    assert first_row["recorded_extraction_checks"]["items"] == [
        {"extractor_id": "ext_id", "variable_id": "var_id", "status": "matched"}]
    assert last_row["consumers"] == {"count": 1, "items": [
        {**source, "binding_id": "bind_id", "area": "request_json",
         "implementation": "runtime_reference"}]}
    assert last_row["emitted_body"] == "raw" and last_row["emitted_body_kind"] == "json"


def _review(bundle: _Bundle) -> Any:
    return rows(*bundle, None, 0, 10)


def _corrupt_branch(root: ET.Element, damage: str) -> None:
    sample = list(root.iter("HTTPSamplerProxy"))[-1]
    branch = next(b for b in root.iter("hashTree") if sample in b)
    if damage == "missing":
        del branch[-2:]
    elif damage == "extra":
        branch.extend([deepcopy(sample), ET.Element("hashTree")])
    elif damage == "misplaced":
        sample.append(ET.Element("HTTPSamplerProxy"))
    elif damage == "order":
        branch[:] = list(branch)[2:] + list(branch)[:2]
    elif damage == "duplicate_property":
        ET.SubElement(sample, "stringProp", name="Har2Load.exchange_id").text = _SECRET
    elif damage == "header":
        branch[-1].find(".//stringProp[@name='Header.name']").text = _SECRET
    else:
        sample.find(f"*[@name='{damage}']").text = _SECRET


@pytest.mark.parametrize("damage", [
    "missing", "extra", "misplaced", "order", "Har2Load.exchange_id", "HTTPSampler.method",
    "HTTPSampler.path", "HTTPSampler.postBodyRaw", "header", "duplicate_property"])
def test_unrequested_jmx_tail_must_still_match(bundle: _Bundle, damage: str) -> None:
    _corrupt_branch(bundle[-1], damage)
    with pytest.raises(Har2LoadError, match="do not agree") as exc:
        rows(*bundle, None, 0, 1)
    assert _SECRET not in str(exc.value)


@pytest.mark.parametrize("damage", ["path", "locator_id", "locator_type", "argument", "digest",
                                    "short_map", "historical"])
def test_unrequested_map_tail_must_still_match(bundle: _Bundle, damage: str) -> None:
    report = bundle[2]
    maps = [m for m in report["source_map"] if m["kind"] == "request"]
    if damage == "path":
        maps[-1]["locator"]["component_path"][1] = _SECRET
    elif damage == "locator_id":
        maps[-1]["locator"]["request_exchange_id"] = maps[0]["entity_id"]
    elif damage == "locator_type":
        maps[-1]["locator"]["element_type"] = "GenericController"
    elif damage == "argument":
        maps[-1]["argument_representation"] = _SECRET
    elif damage == "digest":
        maps[-1]["artifact_sha256"] = "f" * 64
    elif damage == "short_map":
        report["source_map"].remove(maps[-1])
    else:
        report["targets"]["jmeter"]["host_layout"] = "defaults"
    with pytest.raises(Har2LoadError, match="do not agree") as exc:
        rows(*bundle, None, 0, 1)
    assert _SECRET not in str(exc.value)


@pytest.mark.parametrize("indices", [[1, 1], [1], [False, 1], [3, -1]])
def test_invalid_source_map_shape(bundle: _Bundle, indices: list[int]) -> None:
    with pytest.raises(Har2LoadError):
        rows(*bundle, indices, 1, 1)


def test_escaped_size_bounded_continuation_does_not_skip_rows(tmp_path: Path) -> None:
    entry = _entry()
    entry["request"]["headers"].extend({"name": "X-Long-" + "a" * 48, "value": _SECRET}
                                       for _ in range(13))
    bundle = _bundle(*_import(tmp_path, [entry] * 100))
    offset = 0
    while offset < 100:
        page: Any = rows(*bundle, None, offset, 100)
        assert page and len(page) < 100 and len(json.dumps(page)) <= 60 * 1024
        assert all(r["headers"]["count"] == 21 and len(r["headers"]["items"]) < 21 for r in page)
        assert [r["import_index"] for r in page] == list(range(offset, offset + len(page)))
        offset += len(page)
    assert rows(*bundle, None, offset, 100) == []


@pytest.mark.parametrize("damage", ["missing_binding", "extractor_element", "producer_exchange"])
def test_exchange_declarations_require_corresponding_generated_maps(tmp_path: Path, damage):
    app, ws, first, last = setup(tmp_path)
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    bundle = _bundle(app, ws)
    maps = bundle[2]["source_map"]
    current = {row["kind"]: row for row in maps if row["target"] == "jmeter"}
    if damage == "missing_binding":
        maps.remove(current["binding"])
    elif damage == "extractor_element":
        current["extractor"]["locator"]["element_type"] = "GenericController"
    else:
        current["variable"]["locator"]["request_exchange_id"] = last
    with pytest.raises(Har2LoadError, match="do not agree"):
        rows(*bundle, None, 0, 1)


def test_selected_content_type_tracks_duplicate_original_indices(tmp_path: Path) -> None:
    entry = _entry("POST")
    headers = entry["request"]["headers"]
    headers.extend([{"name": "Content-Type", "value": "text/plain"},
                    {"name": "Content-Type", "value": "application/x-www-form-urlencoded"}])
    app, workspace = _import(tmp_path, [entry])
    eid = app.store.load(workspace).scenario["ordered_exchange_ids"][0]
    choice = {"op": "resolve_representation", "exchange_id": eid,
              "location": "/request/postData/mimeType", "representation": "header",
              "header_index": len(headers) - 1}
    app.changes_apply(workspace, changes(tmp_path, eid, [choice]))
    row = _review(_bundle(app, workspace))[0]
    assert row["headers"]["items"][-2:] == [
        {"index": len(headers) - 2, "name": "Content-Type", "disposition": "omitted"},
        {"index": len(headers) - 1, "name": "Content-Type", "disposition": "retained"}]


def test_get_placeholder_not_misreported_as_raw_and_nominated_host_not_restored(
    tmp_path: Path,
) -> None:
    entry = _entry()
    request = entry["request"]
    request.update({"bodySize": 0, "postData": {"mimeType": "", "text": ""}})
    request["headers"][0]["value"] = "X-Drop, Host"
    row = _review(_bundle(*_import(tmp_path, [entry])))[0]
    assert row["source_body"] == "text" and row["emitted_body"] == "none"
    assert row["headers"]["items"][2]["disposition"] == "omitted"


def test_bound_path_and_header_are_not_treated_as_literal_or_authority_rewrites(
    tmp_path: Path,
) -> None:
    app, workspace = _import(tmp_path, [_entry()])
    eid = app.store.load(workspace).scenario["ordered_exchange_ids"][0]
    variable = {"id": "v", "name": "value", "value_type": "string", "scope": "iteration",
                "reset": "iteration_start", "initialize": {"event": "iteration_start"},
                "purpose": "Synthetic input", "sensitive": True,
                "source": {"kind": "literal", "value": "seed"}}
    bindings = [{"op": "upsert_binding", "binding": {"id": area, "variable_id": "v",
                 "exchange_id": eid, "location": {"area": area, "index": i}}}
                for area, i in [("request_path", 0), ("request_header", 5)]]
    app.changes_apply(workspace, changes(tmp_path, eid, [
        {"op": "upsert_variable", "variable": variable}, *bindings]))
    row = _review(_bundle(app, workspace))[0]
    assert row["path_changed"] and row["source_path"] == "/{bound}"
    assert row["emitted_path"] == "/{bound}"
    assert row["headers"]["items"][5]["disposition"] == "bound"
    assert row["consumers"]["count"] == 2 and _SECRET not in json.dumps(row)


def test_nested_url_path_is_withheld_and_opaque_headers_are_not_labels(tmp_path: Path) -> None:
    entry = _entry()
    request = entry["request"]
    request["url"] = _ORIGIN + "/redirect/https%3A%2F%2Fname%3A" + _SECRET + "%40example.invalid"
    request["headers"].append({"name": "Field#" + _SECRET, "value": "ok"})
    row = _review(_bundle(*_import(tmp_path, [entry])))[0]
    assert row["source_path"] is None and row["emitted_path"] is None
    assert row["headers"]["items"][-1]["name"] is None and _SECRET not in json.dumps(row)


def test_business_geometry_reports_safe_step_id_not_uc_or_comment_label(tmp_path: Path) -> None:
    app, workspace, first, last = setup(tmp_path)
    declared = layout([first, last])
    operations = [{"op": "upgrade_jmeter_layout"}, {"op": "set_jmeter_layout", "layout": declared}]
    app.changes_apply(workspace, changes(tmp_path, first, operations))
    result = _review(_bundle(app, workspace))
    assert result[0]["layout"] == {"role": "prerequisite"}
    assert result[1]["layout"] == {"role": "business", "step_id": "submit"}
    assert declared["name"] not in json.dumps(result)


def test_valid_but_different_method_fails_even_for_raw_bodyless_request(tmp_path: Path) -> None:
    bundle = _bundle(*_import(tmp_path, [_entry()]), argument_mode="raw")
    sampler = next(bundle[-1].iter("HTTPSamplerProxy"))
    sampler.find("stringProp[@name='HTTPSampler.method']").text = "HEAD"
    with pytest.raises(Har2LoadError, match="do not agree"):
        _review(bundle)


def test_duplicate_ids_cannot_be_hidden_by_coherent_duplicate_map(bundle: _Bundle) -> None:
    capture, _, report, root = bundle
    eid = capture.exchanges[0].id
    sample = list(root.iter("HTTPSamplerProxy"))[-1]
    sample.find("stringProp[@name='Har2Load.exchange_id']").text = eid
    last = [row for row in report["source_map"] if row["kind"] == "request"][-1]
    last["entity_id"] = last["locator"]["request_exchange_id"] = eid
    with pytest.raises(Har2LoadError, match="do not agree"):
        rows(*bundle, None, 2, 1)
