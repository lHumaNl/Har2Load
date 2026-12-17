"""Synthetic, offline delivery checks; no viewers, native runners or recorded traffic."""

import json
import xml.etree.ElementTree as ET
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application
from har2load.cli import main
from har2load.delivery_verify import verify_delivery
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.har_selection import select_har
from har2load.http1_convert import convert_http1
from har2load.jmeter import ARTIFACT
from har2load.saz_export import export_saz
from har2load.serialization import canonical_bytes
from tests.test_exchange_review_fields import _repin
from tests.test_extractor_chains import _ops
from tests.test_parameter_application import changes, declarations

type _Row = dict[str, Any]
type _Case = tuple[Application, Path, Path, Path]
_HTTP1 = "HTTP/1.1"
_LABEL = "PrivateStep"


def _entry(i: int, version: str = _HTTP1) -> _Row:
    headers = [{"name": f"X-Private{i}", "value": "PrivateValue"} for i in range(15)]
    return {
        "startedDateTime": f"2026-12-01T10:00:{i % 60:02d}Z", "time": 5,
        "timings": {"send": 1, "wait": 2, "receive": 2}, "comment": f"{_LABEL}{i}",
        "request": {"method": "POST", "url": f"https://example.invalid/PrivatePath{i}",
                    "headers": headers, "httpVersion": version,
                    "postData": {"mimeType": "application/json", "text": '{"orderId":7}'}},
        "response": {"status": 200, "statusText": "OK", "headers": [], "httpVersion": version,
                     "content": {"mimeType": "application/json", "text": '{"id":7}'}},
    }


def _capture(folder: Path, entries: list[_Row]) -> Path:
    source = folder / "source.har"
    source.write_text(json.dumps({"log": {"entries": entries}}))
    return source


def _build(source: Path, *, runtime: bool = False, **saz_options: bool) -> _Case:
    app = Application()
    folder = source.parent
    workspace, bundle, saz = (folder / name for name in ("ws", "bundle", "copy.saz"))
    app.import_capture(source, workspace)
    if runtime:
        data: Any = app.summary(workspace)["data"]
        first, last = (row["id"] for row in data["entries"])
        app.changes_apply(workspace, changes(folder, first, declarations(first, last)))
    result: Any = app.generate(workspace, targets=("jmeter",), output=bundle)
    assert result["data"]["generation_status"] == "generated"
    export_saz(source, saz, **saz_options)
    return app, workspace, bundle, saz


@pytest.fixture
def case(tmp_path: Path) -> _Case:
    return _build(_capture(tmp_path, [_entry(0), _entry(1)]), runtime=True)


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def test_rehashed_report_cannot_hide_cookie_warning(tmp_path: Path) -> None:
    entry = _entry(0)
    entry["request"]["headers"].append({"name": "Cookie", "value": "x=1"})
    case = _build(_capture(tmp_path, [entry]))
    bundle = case[2]
    assert "GENERATION_WARNINGS" in verify_delivery(*case, revision=1)["data"]["warnings"]
    report, manifest = bundle / "report.json", bundle / "manifest.json"
    doc, pins = json.loads(report.read_bytes()), json.loads(manifest.read_bytes())
    doc["generation"]["diagnostics"] = []
    report.write_bytes(canonical_bytes(doc))
    pins["report_sha256"] = pins["files"]["report.json"] = _digest(report)
    manifest.write_bytes(canonical_bytes(pins))
    with pytest.raises(Har2LoadError):
        verify_delivery(*case, revision=1)


def _private_free(result: _Row) -> None:
    text = json.dumps(result)
    assert "Private" not in text and "example.invalid" not in text and "order_id" not in text
    assert "rows" not in result["data"] and "rows" not in result["data"].get("audit", {})


def test_pinned_check_is_repeatable_and_does_not_write(case: _Case, tmp_path: Path) -> None:
    before = {p: _digest(p) for p in tmp_path.rglob("*") if p.is_file()}
    result: Any = verify_delivery(*case, revision=2)
    assert verify_delivery(*case, revision=2) == result
    assert before == {p: _digest(p) for p in tmp_path.rglob("*") if p.is_file()}
    _private_free(result)
    data = result["data"]
    assert not data["write_performed"] and data["status"] == "verified"
    assert data["native_validation"] == data["execution"] == "not_run"
    assert data["audit"]["counts"] == {"equal": 1, "different": 0, "unverified": 0}
    assert data["audit"]["timing_counts"]["ordered"] == 1
    assert data["comment_count"] == data["entry_count"] == data["total"] == 2
    assert data["manifest_sha256"] == _digest(case[2] / "manifest.json")
    assert data["saz_sha256"] == _digest(case[3])
    counts = data["xml_counts"]
    assert counts["HTTPSamplerProxy"] == 2 and counts["JSONPostProcessor"] == 1
    assert counts["TestFragmentController"] == counts["ModuleController"] > 0
    assert counts["JSR223"] == counts["variable_scope"] == 0


def test_private_report_has_every_join_and_no_overwrite(case: _Case, tmp_path: Path) -> None:
    path = tmp_path / "verified.json"
    result: Any = verify_delivery(*case, revision=2, output=path)
    _private_free(result)
    doc = json.loads(path.read_bytes())
    assert result["data"]["output_sha256"] == _digest(path)
    assert doc["review_pin"] == result["data"]["review_pin"]
    assert doc["scenario_revision"] == 2 and doc["status"] == "verified"
    assert doc["providers"][0]["name"] == "order_id"
    assert doc["consumers"][0]["location"]["pointer"] == "/orderId"
    assert doc["audit"]["rows"][0]["status"] == "equal"
    first, last = doc["rows"]
    assert first["producers"]["items"][0]["variable_id"] == "var_id"
    assert last["consumers"]["items"][0]["binding_id"] == "bind_id"
    assert len(last["headers"]["items"]) == last["headers"]["count"] > 12
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2, output=path)
    assert err.value.exit_code == 4 and result["data"]["output_sha256"] == _digest(path)


@pytest.mark.parametrize("file", [ARTIFACT, "report.md", "report.json", "saz", "extra"])
def test_tampering_never_publishes(case: _Case, tmp_path: Path, file: str) -> None:
    path = case[3] if file == "saz" else case[2] / file
    with path.open("ab") as stream:
        stream.write(b"PrivateTampering")
    output = tmp_path / "failed"
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2, output=output)
    assert err.value.exit_code == 3 and not output.exists()
    assert "Private" not in str(err.value)


@pytest.mark.parametrize("field,value", [("native_validation", "ok"), ("unknown", "x"),
                                         ("initial_cookie_count", False)])
def test_exact_manifest(case: _Case, field: str, value: Any) -> None:
    path = case[2] / "manifest.json"
    path.write_bytes(canonical_bytes({**json.loads(path.read_bytes()), field: value}))
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2)
    assert err.value.code == "DELIVERY_MANIFEST_INVALID"


def test_rehashed_sampler_drift_outside_first_page_fails(case: _Case) -> None:
    bundle = case[2]
    root = ET.parse(bundle / ARTIFACT).getroot()
    list(root.iter("HTTPSamplerProxy"))[-1].set("testname", "PrivateChange")
    _repin(bundle, root)
    manifest = bundle / "manifest.json"
    manifest.write_bytes(canonical_bytes(json.loads(manifest.read_bytes())))
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2)
    assert err.value.code == "REVIEW_BOUND_FIELD_MISMATCH"


def test_scoped_extractors_counted_without_echoing_names(tmp_path: Path) -> None:
    entry = _entry(0)
    entry["response"]["content"]["text"] = json.dumps({"nested": '{"name":"example"}'})
    app, ws, _, saz = _build(_capture(tmp_path, [entry]))
    data: Any = app.summary(ws)["data"]
    first = data["entries"][0]["id"]
    ops = _ops(first, "PrivateText", {"dialect": "json_path_subset_v1", "expression": "$.nested"})
    ops += _ops(first, "PrivateName", {"dialect": "json_chain_v1", "path": "$.name",
                                       "variable_id": "PrivateText"})
    app.changes_apply(ws, changes(tmp_path, first, ops))
    bundle = tmp_path / "scoped"
    app.generate(ws, targets=("jmeter",), output=bundle)
    result: Any = verify_delivery(app, ws, bundle, saz, revision=2)
    _private_free(result)
    counts = result["data"]["xml_counts"]
    assert counts["variable_scope"] == counts["scope_variable_references"] == 1


@pytest.mark.parametrize("rev", [True, 0, 1, 3])
def test_revision_is_not_inferred(case: _Case, rev: int) -> None:
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=rev)
    assert err.value.code == ("ARGUMENT_INVALID" if type(rev) is not int or rev == 0
                              else "REVIEW_REVISION_MISMATCH")


def test_source_and_profile_must_match(case: _Case, tmp_path: Path) -> None:
    source = tmp_path / "source.har"
    data: Any = verify_delivery(*case, revision=2, source=source)["data"]
    assert data["source_sha256"] == _digest(source)
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2, source=source)
    assert err.value.code == "REVIEW_SOURCE_MISMATCH"
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2, capture_review=True)
    assert err.value.code == "DELIVERY_SAZ_MISMATCH"


def test_missing_comment_is_not_a_valid_delivery(tmp_path: Path) -> None:
    source = _capture(tmp_path, [_entry(0), dict(_entry(1), comment="  ")])
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*_build(source), revision=1)
    assert err.value.code == "DELIVERY_COMMENT_MISSING"


def test_reconstructed_form_requires_matching_export_options(tmp_path: Path) -> None:
    entry = _entry(0)
    entry["request"]["postData"] = {"mimeType": "application/x-www-form-urlencoded",
                                    "params": [{"name": "a", "value": "b"}]}
    files = _build(_capture(tmp_path, [entry]), reconstruct_forms=True)
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*files, revision=1)
    assert err.value.code == "SAZ_REQUEST_BODY"
    result: Any = verify_delivery(*files, revision=1, reconstruct_forms=True)
    assert result["data"]["reconstructed_form_count"] == 1
    assert "SAZ_FORM_RECONSTRUCTED" in result["data"]["warnings"]


def test_gaps_and_differences_remain_visible(tmp_path: Path) -> None:
    last = _entry(1)
    last["response"].pop("content")
    last["request"]["postData"]["text"] = '{"orderId":99}'
    files = _build(_capture(tmp_path, [_entry(0), last]), runtime=True, capture_review=True)
    result: Any = verify_delivery(*files, revision=2, capture_review=True)
    data = result["data"]
    assert data["status"] == "verified_with_warnings" and data["missing_response_body_count"] == 1
    assert data["audit"]["counts"]["different"] == 1
    assert {"BINDING_DIFFERENT", "SAZ_RESPONSE_BODY_UNAVAILABLE"} <= set(data["warnings"])
    _private_free(result)


def _chain(folder: Path) -> tuple[_Case, dict[str, Path]]:
    source = _capture(folder, [_entry(i, "HTTP/2") for i in range(3)])
    selection, plan, converted = (folder / p for p in ("selected", "plan", "converted.har"))
    plan.write_text(json.dumps({
        "schema_version": "1.0", "index_base": 0, "source_sha256": _digest(source),
        "decisions": [{"start": 0, "end": 0, "action": "exclude", "reason": "manual"},
                      {"start": 1, "end": 2, "action": "keep", "reason": "business"}]}))
    select_har(source, plan, selection)
    before = selection / "selected.har"
    convert_http1(before, converted)
    return _build(converted), {"source": source, "selection": selection, "before_http1": before}


def test_original_indices_survive_both_derivations(tmp_path: Path) -> None:
    files, chain = _chain(tmp_path)
    output = tmp_path / "report"
    data: Any = verify_delivery(*files, revision=1, output=output, **chain)["data"]
    assert data["before_http1_sha256"] == _digest(chain["before_http1"])
    assert data["source_sha256"] == _digest(chain["source"])
    assert [r["source_index"] for r in json.loads(output.read_bytes())["rows"]] == [1, 2]
    page: Any = review_exchanges(*files[:3], offset=0, limit=1, review_pin=None, **chain)
    pin = page["continuation"]["review_pin"]
    assert pin == data["review_pin"]
    with pytest.raises(Har2LoadError) as err:
        review_exchanges(*files[:3], source=None, selection=None, offset=1, limit=1,
                         review_pin=pin, before_http1=chain["before_http1"])
    assert err.value.code == "REVIEW_PIN_MISMATCH"


@pytest.mark.parametrize("part", ["source", "selection", "before_http1"])
def test_invalid_derivation_is_not_an_index_hint(tmp_path: Path, part: str) -> None:
    files, chain = _chain(tmp_path)
    if part == "before_http1":
        path = chain[part]
        doc = json.loads(path.read_bytes())
        doc["log"]["entries"].reverse()
        path.write_text(json.dumps(doc))
    elif part == "selection":
        (chain[part] / "selection-map.json").write_bytes(b"{}")
    else:
        chain[part].write_bytes(chain[part].read_bytes() + b"\n")
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*files, revision=1, **chain)
    assert err.value.exit_code == 3


def test_reject_outputs_within_input_directories_and_aliases(tmp_path: Path) -> None:
    files, chain = _chain(tmp_path)
    alias = tmp_path / "shortcut"
    alias.symlink_to(files[1], target_is_directory=True)
    for folder in (files[1], files[2], chain["selection"], alias):
        output = folder / "review"
        with pytest.raises(Har2LoadError) as err:
            verify_delivery(*files, revision=1, output=output, **chain)
        assert err.value.code == "VIEW_OUTPUT_UNSAFE" and not output.exists()


def test_review_full_output_skips_page_and_item_limits(tmp_path: Path) -> None:
    files = _build(_capture(tmp_path, [_entry(i) for i in range(23)]))
    path = tmp_path / "review"
    result: Any = review_exchanges(*files[:3], source=None, selection=None, offset=0,
                                   limit=1, review_pin=None, output=path)
    _private_free(result)
    doc = json.loads(path.read_bytes())
    assert doc["review_pin"] == result["data"]["review_pin"]
    assert len(doc["rows"]) == result["data"]["total"] == 23
    assert len(doc["rows"][-1]["headers"]["items"]) > 12
    assert not result["truncated"] and result["continuation"] is None


def test_output_budget_never_writes_partial_rows(
        case: _Case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("har2load.full_view.MAX_VIEW_BYTES", 1)
    path = tmp_path / "new"
    with pytest.raises(Har2LoadError) as err:
        verify_delivery(*case, revision=2, output=path)
    assert err.value.code == "VIEW_OUTPUT_LIMIT" and not path.exists()


def test_cli_summary_and_paging_exclusion(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (_, ws, bundle, saz), chain = _chain(tmp_path)
    args = ["--workspace", str(ws), "--bundle", str(bundle)]
    for name, file in chain.items():
        args.extend(["--" + name.replace("_", "-"), str(file)])
    assert main(["verify", "delivery", *args, "--saz", str(saz), "--revision", "1"]) == 0
    result = json.loads(capsys.readouterr().out)
    _private_free(result)
    assert result["operation"] == "verify.delivery"
    path = tmp_path / "full"
    cmd = ["review", "exchanges", *args, "--output", str(path)]
    assert main([*cmd, "--offset", "0"]) == 2 and not path.exists()
    capsys.readouterr()
    assert main(cmd) == 0
    _private_free(json.loads(capsys.readouterr().out))
    assert json.loads(path.read_bytes())["review_pin"] == result["data"]["review_pin"]
