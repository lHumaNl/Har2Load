"""Rehashed synthetic bundles. No target, captured code or external config is executed."""

import json
import xml.etree.ElementTree as ET
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.jmeter import ARTIFACT
from har2load.reporting import ReportBuilder
from tests.test_exchange_review_fields import _repin
from tests.test_extension_application import block
from tests.test_parameter_application import changes, declarations, setup

type _Row = dict[str, Any]
type _Fixture = tuple[Application, Path, Path]
_SOURCE = "// Authored only: < & >\n/* café */\n"
_ABI = "jmeter_local_groovy_v1"


def _review(case: _Fixture) -> _Row:
    app, ws, bundle = case
    return review_exchanges(app, ws, bundle, source=None, selection=None, offset=0,
                            limit=1, review_pin=None)


def _generate(app: Application, ws: Path, **options: Any) -> _Fixture:
    bundle = ws.parent / "generated"
    result: Any = app.generate(ws, targets=("jmeter",), output=bundle, **options)
    assert result["data"]["generation_status"] == "generated", result["diagnostics"]
    return app, ws, bundle


@pytest.fixture
def local(tmp_path: Path) -> _Fixture:
    app, ws, first, last = setup(tmp_path)
    authored = dict(block(last), source=_SOURCE, outputs=[], runtime_abi=_ABI,
                    failure_policy="author_managed", failed_input_policy="author_managed",
                    reset_outputs=False)
    ops = [{"op": "upsert_code_block", "block": authored}]
    app.changes_apply(ws, changes(tmp_path, first, ops))
    return _generate(app, ws)


def _branches(root: ET.Element) -> list[ET.Element]:
    return [b for tree in root.iter("hashTree")
            for n, b in zip(tree[::2], tree[1::2], strict=True) if n.tag == "HTTPSamplerProxy"]


def _damage_script(root: ET.Element, damage: str) -> None:
    first, last = _branches(root)
    node, = last.findall("JSR223PreProcessor")
    pair = [node, last[list(last).index(node) + 1]]
    if damage in {"parameters", "filename", "script", "scriptLanguage"}:
        next(p for p in node if p.get("name") == damage).text = "different"
    elif damage == "wrong_event":
        node.tag = "JSR223PostProcessor"
        node.set("testclass", node.tag)
    elif damage == "outside_sampler":
        root[0][1].extend(map(deepcopy, pair))
    elif damage == "duplicate":
        last.extend(map(deepcopy, pair))
    else:
        for item in pair:
            last.remove(item)
        if damage == "wrong_sampler":
            first.extend(pair)


def test_local_source_is_verbatim_and_review_is_offline(local: _Fixture,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Unexpected external operation")

    root = ET.parse(local[2] / ARTIFACT)
    assert root.findtext(".//JSR223PreProcessor/stringProp[@name='script']") == _SOURCE
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.socket", forbidden)
    result = _review(local)
    assert not result["data"]["write_performed"] and _SOURCE not in json.dumps(result)


@pytest.mark.parametrize("damage", ["parameters", "filename", "script", "scriptLanguage",
                                    "wrong_event", "wrong_sampler", "duplicate", "outside_sampler",
                                    "missing"])
def test_local_scripts_checked_beyond_requested_page(local: _Fixture, damage: str) -> None:
    root = ET.parse(local[2] / ARTIFACT).getroot()
    _damage_script(root, damage)
    _repin(local[2], root)
    with pytest.raises(Har2LoadError) as err:
        _review(local)
    assert err.value.code == "REVIEW_EXCHANGE_MISMATCH"


def _text_operations(first: str, last: str, kind: str) -> list[_Row]:
    _, var, ext = declarations(first, last)
    var["variable"]["value_type"] = "string"
    ext["extractor"].update(allow_empty=True, cardinality="occurrence", occurrence=1)
    if kind == "BoundaryExtractor":
        ext["extractor"]["selector"] = {"dialect": "boundary_v1", "left": "<", "right": ">"}
    else:
        ext["extractor"].update(area="response_headers", selector={"dialect": "name_v1",
                                                                  "name": "X-Id"})
    return [var, ext]


def _extractor_fixture(path: Path, kind: str) -> _Fixture:
    app, ws, first, last = setup(path, body='{"id":7,"text":"<abc>"}')
    if kind == "RegexExtractor":
        source = path / "source.har"
        raw = json.loads(source.read_text())
        raw["log"]["entries"][0]["response"]["headers"] = [{"name": "X-Id", "value": "abc"}]
        source = path / "headers.har"
        source.write_text(json.dumps(raw))
        ws = path / "header-workspace"
        app.import_capture(source, ws)
        first, last = (r["id"] for r in app.summary(ws)["data"]["entries"])
    ops = declarations(first, last) if kind == "JSONPostProcessor" else _text_operations(
        first, last, kind)
    app.changes_apply(ws, changes(path, first, ops))
    return _generate(app, ws)


@pytest.mark.parametrize(("kind", "property_name"), [
    ("BoundaryExtractor", "lboundary"), ("BoundaryExtractor", "rboundary"),
    ("RegexExtractor", "regex"), ("RegexExtractor", "useHeaders"), ("RegexExtractor", "refname"),
    ("JSONPostProcessor", "referenceNames"), ("JSONPostProcessor", "match_numbers"),
])
def test_native_extractor_fields_rederived(tmp_path: Path, kind: str, property_name: str) -> None:
    case = _extractor_fixture(tmp_path, kind)
    assert _review(case)["data"]["total"] == 2
    root = ET.parse(case[2] / ARTIFACT).getroot()
    node, = root.iter(kind)
    next(p for p in node if p.get("name") == f"{kind}.{property_name}").text = "changed"
    _repin(case[2], root)
    with pytest.raises(Har2LoadError) as err:
        _review(case)
    assert err.value.code == "REVIEW_BOUND_FIELD_MISMATCH"


def test_native_review_does_not_read_original_udv_configuration(tmp_path: Path) -> None:
    app, ws, _, _ = setup(tmp_path)
    config = tmp_path / "custom.json"
    config.write_text(json.dumps({"schema_version": "1.0", "aliases": {
        "https://example.invalid": "custom"}, "groups": {"Address": ["customPort"]}}))
    case = _generate(app, ws, udv_config=config)
    config.unlink()
    assert _review(case)["data"]["total"] == 2


def _repin_report(bundle: Path, report: _Row) -> None:
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    rendered = ReportBuilder().render(report)
    files = (("report.json", rendered.json_bytes), ("report.md", rendered.markdown_bytes))
    for name, data in files:
        (bundle / name).write_bytes(data)
        manifest["files"][name] = sha256(data).hexdigest()
    manifest["report_sha256"] = manifest["files"]["report.json"]
    manifest_path.write_text(json.dumps(manifest))


@pytest.mark.parametrize("kind", ["code_block", "BoundaryExtractor", "RegexExtractor",
                                  "JSONPostProcessor"])
def test_native_map_cannot_be_substituted_without_changing_xml(
        kind: str, local: _Fixture, tmp_path: Path) -> None:
    case = local
    if kind != "code_block":
        folder = tmp_path / "extractor"
        folder.mkdir()
        case = _extractor_fixture(folder, kind)
    report = json.loads((case[2] / "report.json").read_bytes())
    map_kind = "code_block" if kind == "code_block" else "extractor"
    row, = [r for r in report["source_map"] if r["target"] == "jmeter" and r["kind"] == map_kind]
    row["locator"]["component_path"][-1] += " changed"
    _repin_report(case[2], report)
    with pytest.raises(Har2LoadError) as err:
        _review(case)
    assert err.value.code == "REVIEW_EXCHANGE_MISMATCH"


def test_historical_static_without_bindings_never_accepts_scripts(tmp_path: Path) -> None:
    app, ws, _, _ = setup(tmp_path)
    case = _generate(app, ws)
    root = ET.parse(case[2] / ARTIFACT).getroot()
    first, _ = _branches(root)
    first.extend([ET.Element("JSR223PreProcessor", testclass="JSR223PreProcessor",
                             testname="unexpected", enabled="true"), ET.Element("hashTree")])
    _repin(case[2], root, "0.21.0a4")
    with pytest.raises(Har2LoadError) as err:
        _review(case)
    assert err.value.code == "REVIEW_BOUND_FIELD_MISMATCH"


def test_native_input_map_names_the_external_key_not_the_variable(tmp_path: Path) -> None:
    app, ws, first, last = setup(tmp_path)
    _, var, _ = declarations(first, last)
    var["variable"].update(name="display_name", value_type="string",
                           initialize={"event": "iteration_start"}, source={
                               "kind": "external", "key": "actual_key", "allow_empty": False,
                               "initial_value": "example"})
    app.changes_apply(ws, changes(tmp_path, first, [var]))
    case = _generate(app, ws)
    _review(case)
    report = json.loads((case[2] / "report.json").read_bytes())
    row, = [r for r in report["source_map"] if r["target"] == "jmeter" and r["kind"] == "variable"]
    assert row["locator"]["argument_name"] == "actual_key"
    row["locator"]["argument_name"] = "display_name"
    _repin_report(case[2], report)
    with pytest.raises(Har2LoadError) as err:
        _review(case)
    assert err.value.code == "REVIEW_EXCHANGE_MISMATCH"
