"""Rehashed synthetic bundles: correct locators and IDs do not prove a binding was emitted."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from har2load.cli import main
from har2load.jmeter import ARTIFACT
from har2load.reporting import ReportBuilder
from tests.test_compose_application import digest
from tests.test_exchange_review_rows import _entry, _import
from tests.test_parameter_application import changes, declarations, setup

_REPLACEMENT = "PRIVATE_REPLACEMENT"
_ALIAS = "syntheticService"
_BODY = "stringProp[@name='Argument.value']"
_AREAS = ("request_header", "request_path", "request_query", "request_form", "request_text",
          "request_json")
type _Row = dict[str, Any]


def _selection(request: _Row, area: str) -> _Row:
    pairs = [{"name": "same", "value": "one"}, {"name": "same", "value": "two"}]
    if area == "request_form":
        request["postData"].update({"text": "unused=source", "params": pairs})
        path, rep = "/request/postData/params", "params"
    else:
        request["queryString"] = pairs
        path, rep = "/request/queryString", "queryString"
    return {"op": "resolve_representation", "location": path, "representation": rep}


def _request(area: str, *, post: bool = False) -> tuple[_Row, _Row, list[_Row]]:
    entry = _entry("POST" if post or area in _AREAS[3:] else "GET")
    request = entry["request"]
    request["url"] = "https://example.invalid/fixed/old?k=one&k=two"
    location: _Row = {"area": area, "index": {"request_header": 4}.get(area, 1)}
    selections = []
    if area == "request_json":
        request["postData"] = {"mimeType": "application/json", "text": '{"a":"old","b":"old"}'}
        location = {"area": area, "pointer": "/b"}
    elif area == "request_text":
        request["postData"] = {"mimeType": "text/plain", "text": "first OLD last"}
        location = {"area": area, "start": 6, "end": 9}
    elif area in ("request_form", "request_query"):
        selections.append(_selection(request, area))
    return entry, location, selections


def _declarations(eid: str, location: _Row, runtime: bool) -> list[_Row]:
    source = ({"kind": "external", "allow_empty": False, "key": "given",
               "initial_value": _REPLACEMENT}
              if runtime else {"kind": "literal", "value": _REPLACEMENT})
    variable = {"id": "v", "name": "exported", "value_type": "string", "scope": "iteration",
                "reset": "iteration_start", "initialize": {"event": "iteration_start"},
                "purpose": "Synthetic", "sensitive": True, "source": source}
    return [{"op": "upsert_variable", "variable": variable}, {"op": "upsert_binding", "binding":
             {"id": "use", "variable_id": "v", "exchange_id": eid, "location": location}}]


def _fixture(path: Path, area: str, runtime: bool, mode: str, *, post: bool = False,
             blocked: bool = False,
             ) -> tuple[Path, Path]:
    entry, location, selections = _request(area, post=post)
    app, workspace = _import(path, [_entry(), entry])
    eid = app.store.load(workspace).scenario["ordered_exchange_ids"][1]
    operations = [{**s, "exchange_id": eid} for s in selections]
    operations.extend(_declarations(eid, location, runtime))
    app.changes_apply(workspace, changes(path, eid, operations))
    config = path / "aliases.json"
    config.write_text(json.dumps({"schema_version": "1.0", "aliases":
                                 {"https://example.invalid": _ALIAS}}))
    bundle = path / "generated"
    result = app.generate(workspace, targets=("jmeter",), output=bundle, argument_mode=mode,
                          udv_config=config)
    if blocked:
        assert result["data"]["targets"]["jmeter"]["status"] == "blocked"
        assert not (bundle / ARTIFACT).exists()
        assert {d["code"] for d in result["diagnostics"]} >= {
            "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED"}
    else:
        assert result["data"]["targets"]["jmeter"]["status"] == "generated"
    return workspace, bundle


def _review(io: pytest.CaptureFixture[str], ws: Path, bundle: Path, expected: int) -> _Row:
    # Only the unbound prefix is requested. The verifier must still check the tail.
    code = main(["review", "exchanges", "--workspace", str(ws), "--bundle", str(bundle),
                 "--limit", "1"])
    raw = io.readouterr().out
    assert code == expected, raw
    assert _REPLACEMENT not in raw
    return json.loads(raw)


def _repin(bundle: Path, root: ET.Element, version: str | None = None) -> None:
    report = json.loads((bundle / "report.json").read_bytes())
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    (bundle / ARTIFACT).write_bytes(data)
    checksum = digest(data)
    manifest["files"][ARTIFACT] = checksum
    report["generation"]["native_artifact_digests"][ARTIFACT] = checksum
    for row in report["source_map"]:
        if row.get("artifact") == ARTIFACT:
            row["artifact_sha256"] = checksum
    if version is not None:
        report["producer_version"] = report["generation"]["producer_version"] = version
    rendered = ReportBuilder().render(report)
    for name, raw in (("report.json", rendered.json_bytes), ("report.md", rendered.markdown_bytes)):
        (bundle / name).write_bytes(raw)
        manifest["files"][name] = digest(raw)
    manifest["report_sha256"] = manifest["files"]["report.json"]
    (bundle / "manifest.json").write_text(json.dumps(manifest))


def test_static_legacy_cannot_inject_loop(tmp_path, capsys):
    ws, bundle = _fixture(tmp_path, "request_json", False, "editable")
    root = ET.parse(bundle / ARTIFACT).getroot()
    _repin(bundle, root, "0.21.0a4")
    _review(capsys, ws, bundle, 0)
    controller = next(root.iter("TransactionController"))
    controller.tag = "LoopController"
    controller.set("testclass", "LoopController")
    controller.set("guiclass", "LoopControlPanel")
    _repin(bundle, root)
    _review(capsys, ws, bundle, 3)


def test_old_primary_alias_allowed_only_for_pre_028_bundles(tmp_path, capsys):
    ws, bundle = _fixture(tmp_path, "request_json", False, "editable")
    root = ET.parse(bundle / ARTIFACT).getroot()
    for node in root.iter():
        for suffix in ("Host", "PortSuffix", "Port"):
            key = "main" + suffix
            if node.text:
                node.text = node.text.replace(key, _ALIAS + suffix)
            if node.get("name") == key:
                node.set("name", _ALIAS + suffix)
    _repin(bundle, root, "0.27.0a1")
    _review(capsys, ws, bundle, 0)
    _repin(bundle, root, "0.28.0a1")
    _review(capsys, ws, bundle, 3)


def _damage(root: ET.Element, area: str, *, raw: bool, post: bool = False) -> None:
    sampler = list(root.iter("HTTPSamplerProxy"))[-1]
    if area == "request_header":
        tree = next(b[i + 1] for b in root.iter("hashTree")
                    for i, n in enumerate(b) if n is sampler)
        headers = [n for n in tree.findall("HeaderManager/collectionProp/elementProp")
                   if n.findtext("stringProp[@name='Header.name']") == "X-Duplicate"]
        headers[1].find("stringProp[@name='Header.value']").text = "different"
    elif area == "request_path" or area == "request_query" and (raw or post):
        suffix = "" if area == "request_path" else "?same=one&same=two"
        sampler.find("stringProp[@name='HTTPSampler.path']").text = "/fixed/old" + suffix
    else:
        args = sampler.findall(f"elementProp/collectionProp/elementProp/{_BODY}")
        if len(args) == 2:
            args[0].text, args[1].text = args[1].text, args[0].text
        elif area == "request_json":
            original = json.loads(args[0].text)
            args[0].text = json.dumps({"a": original["b"], "b": "old"}, separators=(",", ":"))
        else:
            args[0].text = "first OLD last" if area == "request_text" else "same=one&same=two"


@pytest.mark.parametrize("runtime,area", [(False, area) for area in _AREAS]
                         + [(True, area) for area in ("request_text", "request_query",
                                                       "request_form")])
def test_bound_fields_match_the_pinned_declarations_after_hash_verification(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], runtime: bool, area: str,
) -> None:
    ws, bundle = _fixture(tmp_path, area, runtime, "auto")
    assert _review(capsys, ws, bundle, 0)["data"]["rows"]
    root = ET.parse(bundle / ARTIFACT).getroot()
    _damage(root, area, raw=False)
    _repin(bundle, root)
    assert _review(capsys, ws, bundle, 3)["diagnostics"][0]["code"] == "REVIEW_BOUND_FIELD_MISMATCH"


@pytest.mark.parametrize("area,mode,post", [
    ("request_query", "raw", False), ("request_form", "raw", True),
    ("request_query", "editable", True)])
def test_raw_query_raw_form_and_post_query_are_verified_at_the_correct_location(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], area: str, mode: str, post: bool,
) -> None:
    ws, bundle = _fixture(tmp_path, area, False, mode, post=post)
    _review(capsys, ws, bundle, 0)
    root = ET.parse(bundle / ARTIFACT).getroot()
    _damage(root, area, raw=mode == "raw", post=post)
    _repin(bundle, root)
    assert _review(capsys, ws, bundle, 3)["diagnostics"][0]["code"] == "REVIEW_BOUND_FIELD_MISMATCH"


@pytest.mark.parametrize("version", ["0.20.0a4", "0.20.0a5"])
def test_historical_dynamic_bundle_is_explicitly_unsupported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], version: str,
) -> None:
    ws, bundle = _fixture(tmp_path, "request_query", True, "auto")
    _repin(bundle, ET.parse(bundle / ARTIFACT).getroot(), version)
    error = _review(capsys, ws, bundle, 3)["diagnostics"][0]
    assert error["code"] == "REVIEW_BUNDLE_INVALID"


@pytest.mark.parametrize("area,mode,post", [
    ("request_json", "auto", False), ("request_header", "auto", False),
    ("request_query", "raw", False), ("request_form", "raw", True),
])
def test_unencodable_input_is_blocked_instead_of_emitting_script_or_raw_reference(
    tmp_path: Path, area: str, mode: str, post: bool,
) -> None:
    _fixture(tmp_path, area, True, mode, post=post, blocked=True)


@pytest.mark.parametrize("area,post", [("request_path", False), ("request_query", True)])
def test_native_encoded_runtime_fields_verified_after_rehash(tmp_path, capsys, area, post):
    ws, bundle = _fixture(tmp_path, area, True, "editable", post=post)
    _review(capsys, ws, bundle, 0)
    root = ET.parse(bundle / ARTIFACT).getroot()
    node = list(root.iter("HTTPSamplerProxy"))[-1]
    assert "${__urlencode(${given})}" in node.findtext("*[@name='HTTPSampler.path']")
    _damage(root, area, raw=False, post=post)
    _repin(bundle, root)
    assert _review(capsys, ws, bundle, 3)["diagnostics"][0]["code"] == "REVIEW_BOUND_FIELD_MISMATCH"


def test_native_json_extractor_uses_full_typed_plan_for_consumer_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    app, ws, first, last = setup(tmp_path)
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    bundle = tmp_path / "generated"
    app.generate(ws, output=bundle, targets=("jmeter",))
    _review(capsys, ws, bundle, 0)
    root = ET.parse(bundle / ARTIFACT).getroot()
    sampler = list(root.iter("HTTPSamplerProxy"))[-1]
    sampler.find(f"elementProp/collectionProp/elementProp/{_BODY}").text = '{"orderId":7}'
    _repin(bundle, root)
    assert _review(capsys, ws, bundle, 3)["diagnostics"][0]["code"] == "REVIEW_BOUND_FIELD_MISMATCH"


def test_disabled_header_manager_is_not_an_active_bound_destination(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, bundle = _fixture(tmp_path, "request_header", False, "auto")

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Read-only offline review attempted execution or publication.")

    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.socket", forbidden)
    monkeypatch.setattr("har2load.reporting.ReportPublisher.publish", forbidden)
    _review(capsys, ws, bundle, 0)
    root = ET.parse(bundle / ARTIFACT).getroot()
    list(root.iter("HeaderManager"))[-1].set("enabled", "false")
    _repin(bundle, root)
    assert _review(capsys, ws, bundle, 3)["diagnostics"][0]["code"] == "REVIEW_BOUND_FIELD_MISMATCH"
