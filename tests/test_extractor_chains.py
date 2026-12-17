"""Offline evidence and XML for native, ordered variable-scope post-processors."""

import json
import xml.etree.ElementTree as ET

import pytest

from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.parameters import ParameterModel
from tests.test_exchange_review_fields import _repin
from tests.test_parameter_application import changes, declarations, setup


def _ops(first, key, selector, *, random=False):
    _, var, ext = declarations(first, "unused")
    var["variable"].update(id=key, name=key, value_type="string",
                           source={"kind": "extracted", "extractor_id": "e_" + key})
    ext["extractor"].update(id="e_" + key, selector=selector,
                            cardinality="random_one" if random else "exactly_one")
    return [var, ext]


def _chain(path, **extra):
    return {"dialect": "json_chain_v1", "path": path, **extra}


def _case(tmp_path, current="old"):
    body = {"nested": json.dumps([{"id": current}]), "items": [
        {"id": "old", "active": True}, {"id": "new", "active": True},
        {"id": "gone", "active": False}, {"id": "outside", "active": True}]}
    app, ws, first, last = setup(tmp_path, body=json.dumps(body), target="new")
    ops = _ops(first, "zText", {"dialect": "json_path_subset_v1", "expression": "$.nested"})
    ops += _ops(first, "current", _chain("$[0].id", variable_id="zText"))
    ops += _ops(first, "chosen", _chain("$.items", take=3, document=True, where=[
        {"field": "active", "op": "==", "value": True},
        {"field": "id", "op": "!=", "variable_id": "current"}]), random=True)
    ops += _ops(first, "answer", _chain("$.id", variable_id="chosen"))
    use = declarations(first, last)[0]
    use["binding"]["variable_id"] = "answer"
    return app, ws, first, [use, *ops]


def test_native_topology_no_offline_draw(tmp_path):
    app, ws, first, ops = _case(tmp_path)
    app.changes_apply(ws, changes(tmp_path, first, ops))
    out = tmp_path / "out"
    result = app.generate(ws, targets=("jmeter",), output=out)
    assert result["data"]["generation_status"] == "generated", result["diagnostics"]
    checks = {c["variable_id"]: c for c in json.loads(
        (out / "report.json").read_bytes())["extraction_checks"]}
    assert checks["current"]["value"] == "old"
    for key in ["chosen", "answer"]:
        assert checks[key]["match_count"] == 1
        assert checks[key]["value_selected"] is False and checks[key]["value"] is None
    root = ET.parse(out / "jmeter/scenario.jmx")
    nodes = list(root.iter("JSONPostProcessor"))
    assert [n.findtext("*[@name='JSONPostProcessor.referenceNames']") for n in nodes] == [
        "zText", "current", "chosen", "answer"]
    assert nodes[1].findtext("*[@name='Scope.variable']") == "zText"
    assert nodes[2].findtext("*[@name='JSONPostProcessor.match_numbers']") == "0"
    assert nodes[2].findtext("*[@name='JSONPostProcessor.jsonPathExprs']") == (
        "$.items[:3][?(@.active == true && @.id != '${current}')]")
    assert nodes[3].findtext("*[@name='Sample.scope']") == "variable"
    assert nodes[3].findtext("*[@name='Scope.variable']") == "chosen"
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    assert review_exchanges(app, ws, out, source=None, selection=None, offset=0,
                            limit=2, review_pin=None)["data"]["total"] == 2
    _repin(out, root.getroot(), version="0.24.0a2")
    with pytest.raises(Har2LoadError):
        review_exchanges(app, ws, out, source=None, selection=None, offset=0,
                         limit=2, review_pin=None)


@pytest.mark.parametrize("later", [False, True])
def test_legacy_random_pool_requires_coverage_for_every_same_response_choice(tmp_path, later):
    body = '{"ids":["a","b"],"rows":[{"id":"a"}]}'
    app, ws, first, last = setup(tmp_path, body=body)
    if later:
        raw = json.loads((tmp_path / "source.har").read_bytes())
        raw["log"]["entries"][1]["response"]["content"] = {
            "mimeType": "application/json", "text": body}
        source, ws = tmp_path / "later.har", tmp_path / "later"
        source.write_text(json.dumps(raw))
        app.import_capture(source, ws)
        first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    ops = _ops(first, "old", {"dialect": "json_path_candidates_v1",
                              "expression": "$.ids[*]"}, random=True)
    ops += _ops(last if later else first, "hit", _chain("$.rows", where=[
        {"field": "id", "op": "==", "variable_id": "old"}], field="id"))
    app.changes_apply(ws, changes(tmp_path, first, ops))
    checks = app.validate(ws)["data"]["checks"]
    hit = next(c for c in checks if c["variable_id"] == "hit")
    assert hit["status"] == ("partial" if later else "missing")
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == ("generated" if later else "blocked")
    if later:
        assert "CAPTURED_CHAIN_PARTIAL" in [d["code"] for d in result["diagnostics"]]


@pytest.mark.parametrize(("url", "status"), [
    ("/a&state=wrong&b?state=right", "invalid"),
    ("/a?state=right#&state=wrong", "matched"),
    ("/a?state=right&state=no", "multiple"),
    ("/a?state=a%20b", "invalid"),
])
def test_query_token_uses_only_unambiguous_query_fields(tmp_path, url, status):
    app, ws, first, _ = setup(tmp_path, body=json.dumps({"url": url}))
    ops = _ops(first, "url", {"dialect": "json_path_subset_v1", "expression": "$.url"})
    ops += _ops(first, "state", {"dialect": "query_token_v1", "variable_id": "url", "key": "state"})
    app.changes_apply(ws, changes(tmp_path, first, ops))
    row = next(c for c in app.validate(ws)["data"]["checks"] if c["variable_id"] == "state")
    assert row["status"] == status


def test_recorded_chain_respects_pinned_order_not_raw_array_order(tmp_path):
    app, ws, first, last = setup(tmp_path, body='{"url":"/x?state=ok"}')
    ops = _ops(first, "url", {"dialect": "json_path_subset_v1", "expression": "$.url"})
    ops += _ops(last, "state", {"dialect": "query_token_v1", "variable_id": "url", "key": "state"})
    app.changes_apply(ws, changes(tmp_path, first, ops))
    snapshot, capture, _ = app._load(ws, 2)
    params = snapshot.scenario["parameters"]
    with pytest.raises(Har2LoadError):
        ParameterModel.checks(params, capture, [last, first])
    assert all(c["status"] == "matched" for c in ParameterModel.checks(params, capture,
                                                                       [first, last]))


@pytest.mark.parametrize("eligible", [True, False])
def test_inherited_partial_does_not_replace_local_random_pool_check(tmp_path, eligible):
    app, _, _, _ = setup(tmp_path, body='{"ids":["a","b"]}')
    raw = json.loads((tmp_path / "source.har").read_bytes())
    row = {"id": "a", "options": [{"valid": eligible, "id": "one"}]}
    raw["log"]["entries"][1]["response"]["content"] = {
        "mimeType": "application/json", "text": json.dumps({"rows": [row]})}
    source, ws = tmp_path / "partial.har", tmp_path / "partial"
    source.write_text(json.dumps(raw))
    app.import_capture(source, ws)
    first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    ops = _ops(first, "old", {"dialect": "json_path_candidates_v1",
                              "expression": "$.ids[*]"}, random=True)
    ops += _ops(last, "hit", _chain("$.rows", where=[
        {"field": "id", "op": "==", "variable_id": "old"}], document=True))
    ops += _ops(last, "choice", _chain("$.options", variable_id="hit", field="id",
                                        where=[{"field": "valid", "op": "==", "value": True}]),
                random=True)
    app.changes_apply(ws, changes(tmp_path, first, ops))
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == ("generated" if eligible else "blocked")
    assert "CAPTURED_CHAIN_PARTIAL" in [d["code"] for d in result["diagnostics"]]
    choice = next(c for c in app.validate(ws)["data"]["checks"] if c["variable_id"] == "choice")
    assert choice["status"] == ("partial" if eligible else "missing")


@pytest.mark.parametrize("dependency", ["chosen", "answer", "missing"])
def test_missing_or_cyclic_input_rejected(tmp_path, dependency):
    app, ws, first, ops = _case(tmp_path)
    ops[-1]["extractor"]["selector"]["variable_id"] = dependency
    if dependency == "chosen":
        ops[-3]["extractor"]["selector"]["where"][1]["variable_id"] = dependency
    with pytest.raises(Har2LoadError):
        app.changes_validate(ws, changes(tmp_path, first, ops))


@pytest.mark.parametrize("unsafe", ["a'b", "a;b", "a\\b", "${id}"])
def test_unsafe_dynamic_predicate_fails_closed(tmp_path, unsafe):
    app, ws, first, ops = _case(tmp_path, unsafe)
    app.changes_apply(ws, changes(tmp_path, first, ops))
    assert app.generate(ws, targets=("jmeter",))["data"]["generation_status"] == "blocked"
