import json
import xml.etree.ElementTree as ET

import pytest

from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from tests.test_exchange_review_fields import _repin
from tests.test_parameter_application import changes, declarations, setup


def _fixture(path, expression, items, *, value_type="integer", selected=7):
    app, ws, first, last = setup(path, body=json.dumps({"content": items}), target=selected)
    ops = declarations(first, last)
    ops[1]["variable"]["value_type"] = value_type
    ops[2]["extractor"].update(cardinality="random_one", selector={
        "dialect": "json_path_candidates_v1", "expression": expression})
    change = changes(path, first, ops)
    app.changes_validate(ws, change)
    app.changes_apply(ws, change)
    return app, ws


@pytest.mark.parametrize(("expression", "count"), [
    ("$.content[*].id", 3), ("$.content[?(@.kind == 'enabled')].id", 2),
])
def test_random_one_no_preparation_draw_and_one_native_extractor(tmp_path, expression, count):
    app, ws = _fixture(tmp_path, expression, [
        {"kind": "other", "id": 41}, {"kind": "enabled", "id": 7}, {"kind": "enabled", "id": 15}])
    summary, = app.validate(ws)["data"]["checks"]
    assert summary["match_count"] == count and summary["selection_policy"] == "random_one"
    assert summary["value_selected"] is False
    args = {"targets": ("jmeter",)}
    before = app.generate(ws, **args)["data"]["files"]
    bundle = tmp_path / "out"
    assert app.generate(ws, **args, output=bundle)["data"]["files"] == before
    report = json.loads((bundle / "report.json").read_bytes())
    check, = report["extraction_checks"]
    assert check["status"] == "matched" and check["value"] is None and check["match_count"] == count
    root = ET.parse(bundle / "jmeter/scenario.jmx").getroot()
    post, = root.iter("JSONPostProcessor")
    assert post.findtext("*[@name='JSONPostProcessor.jsonPathExprs']") == expression
    assert post.findtext("*[@name='JSONPostProcessor.match_numbers']") == "0"
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    consumer = list(root.iter("HTTPSamplerProxy"))[1]
    assert '${order_id}' in consumer.findtext(".//*[@name='Argument.value']")
    audited = review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=1,
                               review_pin=None)
    assert audited["data"]["rows"][0]["recorded_extraction_checks"]["items"][0][
        "selection_policy"] == "random_one"
    post.find("*[@name='JSONPostProcessor.match_numbers']").text = "1"
    _repin(bundle, root)
    with pytest.raises(Har2LoadError) as err:
        review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=1,
                         review_pin=None)
    assert err.value.code == "REVIEW_BOUND_FIELD_MISMATCH"


@pytest.mark.parametrize("items", [[], [{"id": 7}, {"id": "wrong"}], [{"id": [7]}]])
def test_random_one_rejects_empty_or_bad_pool_not_just_first(tmp_path, items):
    app, ws = _fixture(tmp_path, "$.content[*].id", items)
    assert app.validate(ws)["data"]["captured_failures"] == 1
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == "blocked"
    assert any(d["code"] == "JMETER_RANDOM_POOL_UNVERIFIED" for d in result["diagnostics"])


def test_random_one_never_falls_back_to_first_for_other_targets(tmp_path):
    app, ws = _fixture(tmp_path, "$.content[*].id", [{"id": 7}])
    assert app.generate(ws)["data"]["generation_status"] == "partial"
    for layout in ("auto", "defaults", "literal"):
        result = app.generate(ws, targets=("jmeter",), host_layout=layout)
        assert result["data"]["generation_status"] == "blocked"


@pytest.mark.parametrize(("body", "path", "kind"), [
    ('{"content":[{"kind":"enabled","id":7},{"kind":"\\u0065\x7fnabled","id":{}}]}',
     "$.content[?(@.kind == 'enabled')].id", "integer"),
    ('{"content":[{"id":7},{"id":5e-324}]}', "$.content[*].id", "number"),
])
def test_native_parser_or_numeric_ambiguity_fails_closed(tmp_path, body, path, kind):
    app, ws, first, last = setup(tmp_path, body=body)
    ops = declarations(first, last)
    ops[1]["variable"]["value_type"] = kind
    ops[2]["extractor"].update(cardinality="random_one", selector={
        "dialect": "json_path_candidates_v1", "expression": path})
    app.changes_apply(ws, changes(tmp_path, first, ops))
    assert app.validate(ws)["data"]["captured_failures"] == 1
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == "blocked"


def test_random_string_draw_reused_in_two_json_fields_and_unchanged_across_checks(tmp_path):
    app, ws, first, last = setup(tmp_path, body='{"content":[{"id":"a"},{"id":"b"}]}',
                                 target="a")
    ops = declarations(first, last)
    ops[1]["variable"]["value_type"] = "string"
    ops[2]["extractor"].update(cardinality="random_one", selector={
        "dialect": "json_path_candidates_v1", "expression": "$.content[*].id"})
    # A second consumer in another location of the same captured request.
    raw = json.loads((tmp_path / "source.har").read_bytes())
    req = raw["log"]["entries"][1]["request"]["postData"]
    req["text"] = '{"orderId":"a","copy":"a"}'
    fresh = tmp_path / "two.har"
    fresh.write_text(json.dumps(raw))
    ws = tmp_path / "two"
    app.import_capture(fresh, ws)
    first, last = (r["id"] for r in app.summary(ws)["data"]["entries"])
    ops[0]["binding"]["exchange_id"] = last
    ops[1]["variable"]["initialize"]["exchange_id"] = ops[2]["extractor"]["exchange_id"] = first
    ops.append({"op": "upsert_binding", "binding": {**ops[0]["binding"], "id": "copy_id",
                "location": {"area": "request_json", "pointer": "/copy"}}})
    app.changes_apply(ws, changes(tmp_path, first, ops))
    out = tmp_path / "generated"
    app.generate(ws, targets=("jmeter",), output=out)
    root = ET.parse(out / "jmeter/scenario.jmx")
    post, = root.iter("JSONPostProcessor")
    assert post.findtext("*[@name='JSONPostProcessor.defaultValues']") == "ERROR_order_id"
    _, sampler = root.iter("HTTPSamplerProxy")
    assert sampler.findtext(".//*[@name='Argument.value']") == (
        '{"orderId":"${order_id}","copy":"${order_id}"}')
