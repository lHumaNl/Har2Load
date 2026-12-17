"""Verify JMESPath component properties, ordered evidence and publication via the real CLI model."""

import json
import xml.etree.ElementTree as ET

import pytest

from har2load.domain import Har2LoadError
from har2load.extraction import ExtractorChecker
from tests.test_exchange_review_fields import _repin
from tests.test_extraction import body, extractor
from tests.test_extractor_chains import _chain, _ops
from tests.test_native_url_workflow import _review
from tests.test_parameter_application import changes, declarations, setup


def _jmes(path, **extra):
    return {"dialect": "jmespath_v1", "path": path, **extra}


@pytest.mark.parametrize("draw", [False, True])
def test_native_room_choice_and_review(tmp_path, draw):
    data = {"rooms": [{"id": "a", "free": True, "seats": 3},
                      {"id": "b", "free": True, "seats": 7},
                      {"id": "c", "free": False, "seats": 10}]}
    app, ws, first, last = setup(tmp_path, body=json.dumps(data), target="b")
    selector = _jmes("$.rooms", where=[{"field": "free", "op": "==", "value": True}], field="id")
    if not draw:
        selector["max_by"] = "seats"
    ops = _ops(first, "room", selector, random=draw)
    use = declarations(first, last)[0]
    use["binding"]["variable_id"] = "room"
    app.changes_apply(ws, changes(tmp_path, first, [use, *ops]))
    out = tmp_path / "out"
    result = app.generate(ws, targets=("jmeter",), output=out)
    assert result["data"]["generation_status"] == "generated"
    assert app.generate(ws, targets=("loadrunner",))["data"]["generation_status"] == "blocked"
    report = json.loads((out / "report.json").read_bytes())
    check, = report["extraction_checks"]
    assert check["status"] == "matched"
    assert check["value"] == (None if draw else "b")
    assert check["match_count"] == (2 if draw else 1)
    assert report["targets"]["jmeter"]["native_jmespath_extractor_count"] == 1
    root = ET.parse(out / "jmeter/scenario.jmx")
    node, = root.iter("JMESPathExtractor")
    assert node.get("guiclass") == "JMESPathExtractorGui"
    assert node.findtext("*[@name='JMESExtractor.referenceName']") == "room"
    assert node.findtext("*[@name='JMESExtractor.defaultValue']") == "ERROR_room"
    assert node.findtext("*[@name='JMESExtractor.matchNumber']") == ("0" if draw else "1")
    expr = node.findtext("*[@name='JMESExtractor.jmesPathExpr']")
    assert "free" in expr and ("max_by" in expr) != draw
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    assert _review((app, ws, out))["rows"][1]["consumers"]["count"] == 1
    _repin(out, root.getroot(), version="0.25.0a1")
    with pytest.raises(Har2LoadError):
        _review((app, ws, out))


def test_variable_scoped_projection_feeds_json_path(tmp_path):
    app, ws, first, last = setup(tmp_path, body='{"x":{"building":"abc"}}', target="abc")
    ops = _ops(first, "zSource", _chain("$.x", document=True))
    ops += _ops(first, "mapped", _jmes("$", variable_id="zSource",
                                       project={"id": "building", "checked": True}, document=True))
    ops += _ops(first, "answer", _chain("$.id", variable_id="mapped"))
    app.changes_apply(ws, changes(tmp_path, first, ops))
    out = tmp_path / "out"
    app.generate(ws, targets=("jmeter",), output=out)
    checks = json.loads((out / "report.json").read_bytes())["extraction_checks"]
    assert next(c["value"] for c in checks if c["variable_id"] == "answer") == "abc"
    generation = json.loads((out / "report.json").read_bytes())["generation"]
    assert generation["jmeter_direct_export_semantics"] == "native_main_sample_or_variable_text"
    root = ET.parse(out / "jmeter/scenario.jmx")
    nodes = [n for n in root.iter() if n.tag in ("JSONPostProcessor", "JMESPathExtractor")]
    assert [n.tag for n in nodes] == ["JSONPostProcessor", "JMESPathExtractor", "JSONPostProcessor"]
    assert nodes[1].findtext("*[@name='Sample.scope']") == "variable"
    assert nodes[1].findtext("*[@name='Scope.variable']") == "zSource"


@pytest.mark.parametrize("policy", ["exactly_one", "random_one"])
def test_standalone_jmes_check_needs_graph(policy):
    rule = _jmes("$.items", field="id", where=[{"field": "free", "op": "==", "value": True}])
    ext = extractor(selector=rule, cardinality=policy)
    assert ExtractorChecker.check(ext, body('{"items":[]}')).status == "unavailable"


def test_duplicate_ids_count_in_draw_population(tmp_path):
    rows = [{"free": True, "id": value} for value in ["a", "a", "b"]]
    app, ws, first, _ = setup(tmp_path, body=json.dumps({"items": rows}))
    rule = _jmes("$.items", field="id", where=[{"field": "free", "op": "==", "value": True}])
    app.changes_apply(ws, changes(tmp_path, first, _ops(first, "choice", rule, random=True)))
    row, = app.validate(ws)["data"]["checks"]
    assert row["match_count"] == 3 and row["value_selected"] is False


@pytest.mark.parametrize("later", [False, True])
def test_scoped_lookup_uses_document_origin_not_attachment_time(tmp_path, later):
    data = '{"ids":["a","b"],"doc":{"rows":[{"id":"a"}]}}'
    app, _, _, _ = setup(tmp_path, body=data)
    raw = json.loads((tmp_path / "source.har").read_bytes())
    raw["log"]["entries"][1]["response"]["content"] = {
        "mimeType": "application/json", "text": data}
    source, ws = tmp_path / "lookup.har", tmp_path / "lookup"
    source.write_text(json.dumps(raw))
    app.import_capture(source, ws)
    first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    ops = _ops(first, "picked", {"dialect": "json_path_candidates_v1",
                                 "expression": "$.ids[*]"}, random=True)
    ops += _ops(last if later else first, "original", _chain("$.doc", document=True))
    ops += _ops(last, "doc", _jmes("$", variable_id="original", document=True))
    ops += _ops(last, "hit", _chain("$.rows", variable_id="doc", field="id",
                                   where=[{"field": "id", "op": "==", "variable_id": "picked"}]))
    app.changes_apply(ws, changes(tmp_path, first, ops))
    checks = app.validate(ws)["data"]["checks"]
    row = next(c for c in checks if c["variable_id"] == "hit")
    assert row["status"] == ("partial" if later else "missing")
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == ("generated" if later else "blocked")
