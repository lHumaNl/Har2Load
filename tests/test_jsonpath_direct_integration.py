import json
import xml.etree.ElementTree as ET

import pytest

from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.exchange_review_rows import rows
from tests.test_parameter_application import changes, declarations, setup


def _edited(tmp_path, records, *, value_type="integer", selected=37):
    app, ws, first, last = setup(tmp_path, body=json.dumps({"rows": records}), target=selected)
    ops = declarations(first, last)
    ops[1]["variable"]["value_type"] = value_type
    ops[2]["extractor"]["selector"] = {
        "dialect": "json_path_filter_v1", "expression": "$.rows[?(@.kind == 'chosen')].id"}
    app.changes_apply(ws, changes(tmp_path, first, ops))
    return app, ws


def test_target_specific_filter_default_and_strict_refusal(tmp_path):
    app, ws = _edited(tmp_path, [{"kind": "other", "id": 5}, {"kind": "chosen", "id": 37}])
    out = tmp_path / "out"
    result = app.generate(ws, output=out)["data"]
    assert result["generation_status"] == "partial"
    assert result["targets"]["jmeter"]["status"] == "generated"
    assert result["targets"]["loadrunner"]["status"] == "blocked"
    assert not (out / "loadrunner").exists()
    root = ET.parse(out / "jmeter/scenario.jmx")
    post, = root.iter("JSONPostProcessor")
    assert post.findtext("*[@name='JSONPostProcessor.jsonPathExprs']") == (
        "$.rows[?(@.kind == 'chosen')].id")
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    reviewed = review_exchanges(app, ws, out, source=None, selection=None, offset=0, limit=2,
                                review_pin=None)
    assert reviewed["data"]["total"] == 2
    strict = app.generate(ws, targets=("jmeter",), json_extractor="strict")
    assert strict["data"]["generation_status"] == "blocked"
    assert any(d["code"] == "JMETER_RUNTIME_SELECTOR_UNSUPPORTED" for d in strict["diagnostics"])


@pytest.mark.parametrize("records", [
    [{"kind": "else", "id": 1}],
    [{"kind": "chosen", "id": 37}, {"kind": "chosen", "id": 38}],
    [{"kind": "chosen", "id": "37"}],
])
def test_unproven_recorded_filter_does_not_silently_render_first_match(tmp_path, records):
    app, ws = _edited(tmp_path, records)
    assert app.generate(ws, targets=("jmeter",))["data"]["generation_status"] == "blocked"


def test_recorded_string_needing_escape_uses_strict_transform(tmp_path):
    app, ws, first, last = setup(tmp_path, body=json.dumps({"id": 'a"b'}), target="ok")
    ops = declarations(first, last)
    ops[1]["variable"]["value_type"] = "string"
    app.changes_apply(ws, changes(tmp_path, first, ops))
    out = tmp_path / "out"
    result = app.generate(ws, targets=("jmeter",), output=out)["data"]
    assert result["targets"]["jmeter"]["status"] == "generated"
    assert result["targets"]["jmeter"]["native_json_extractor_count"] == 0
    assert list(ET.parse(out / "jmeter/scenario.jmx").iter("JSR223PostProcessor"))


@pytest.mark.parametrize("damage", ["defaultValues", "jsonPathExprs", "match_numbers", "scope"])
def test_review_checks_actual_direct_extractor_against_pinned_model(tmp_path, damage):
    app, ws = _edited(tmp_path, [{"kind": "chosen", "id": 37}])
    out = tmp_path / "out"
    app.generate(ws, targets=("jmeter",), output=out)
    root = ET.parse(out / "jmeter/scenario.jmx").getroot()
    post, = root.iter("JSONPostProcessor")
    if damage == "scope":
        ET.SubElement(post, "stringProp", name="Sample.scope").text = "variable"
    else:
        post.find(f"*[@name='JSONPostProcessor.{damage}']").text = "wrong"
    snap, capture, _ = app._load(ws, None)
    report = json.loads((out / "report.json").read_bytes())
    with pytest.raises(Har2LoadError, match="do not agree"):
        rows(capture, snap.scenario, report, root, None, 0, 1)
