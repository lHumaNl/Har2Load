"""Editable JSON inside a JSON string. No script, process or real traffic."""

import json
import xml.etree.ElementTree as ET

import pytest

from har2load.bulk_proposal import _Destination, _json_overlaps, _site
from har2load.domain import Har2LoadError
from har2load.json_token_spans import binding_spans
from tests.test_exchange_review_fields import _repin
from tests.test_extractor_chains import _chain, _ops
from tests.test_native_url_workflow import _review
from tests.test_parameter_application import changes, declarations, setup


def test_inner_offsets_leave_original_escapes_untouched():
    raw = r'{"x":"{\"\\u0061\":\"\ud800\udc00\",\"b\":\u0031,\"c\":\"X\"}"}'
    bindings = [{"location": {"pointer": "/x", "inner_pointer": "/" + k}} for k in "cba"]
    assert [raw[s.start:s.end] for s, _ in binding_spans(raw, bindings)] == [
        r'\"\ud800\udc00\"', r"\u0031", r'\"X\"']


def _inner_case(tmp_path, name="Office"):
    row = {"name": name, "id": 34, "flag": False}
    target = json.dumps([{**row, "constant": "unchanged"}])
    app, ws, first, last = setup(tmp_path, body=json.dumps({"row": row}), target=target)
    ops = _ops(first, "doc", _chain("$.row", document=True))
    for key, kind in [("id", "integer"), ("flag", "boolean"), ("name", "string")]:
        get = _ops(first, key, _chain("$." + key, variable_id="doc"))
        get[0]["variable"]["value_type"] = kind
        use = declarations(first, last)[0]
        use["binding"].update(id="use_" + key, variable_id=key)
        use["binding"]["location"]["inner_pointer"] = "/0/" + key
        ops += [*get, use]
    app.changes_apply(ws, changes(tmp_path, first, ops))
    return app, ws, tmp_path / "out"


def test_three_nested_bindings_same_string_round_trip_and_review(tmp_path):
    app, ws, out = _inner_case(tmp_path)
    result = app.generate(ws, targets=("jmeter",), output=out)
    assert result["data"]["generation_status"] == "generated", result["diagnostics"]
    root = ET.parse(out / "jmeter/scenario.jmx")
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    arg = list(root.iter("HTTPSamplerProxy"))[-1].findtext(".//*[@name='Argument.value']")
    assert r'\"${name}\"' in arg
    expected = {"id": 78, "flag": True, "name": "Other", "constant": "unchanged"}
    for failed in [False, True]:
        body = arg
        for node in root.iter("JSONPostProcessor"):
            key = node.findtext("*[@name='JSONPostProcessor.referenceNames']")
            if key == "doc":
                continue
            default = node.findtext("*[@name='JSONPostProcessor.defaultValues']")
            value = expected[key] if key == "name" else json.dumps(expected[key])
            body = body.replace("${" + key + "}", default if failed else value)
        row, = json.loads(json.loads(body)["orderId"])
        assert row == ({**expected, "id": "ERROR_id", "name": "ERROR_name", "flag": "ERROR_flag"}
                       if failed else expected)
    assert _review((app, ws, out))["rows"][1]["consumers"]["count"] == 3
    _repin(out, root.getroot(), version="0.25.0a1")
    with pytest.raises(Har2LoadError):
        _review((app, ws, out))


@pytest.mark.parametrize("name", ['a"b', "c\\d", "e\nf"])
def test_unsafe_dynamic_string_blocks_instead_of_emitting_invalid_json(tmp_path, name):
    app, ws, _ = _inner_case(tmp_path, name)
    assert app.generate(ws, targets=("jmeter",))["data"]["generation_status"] == "blocked"


def test_bulk_cannot_replace_whole_string_owning_nested_fields():
    location = {"area": "request_json", "pointer": "/value"}
    site = _site("scope", "exchange", "var", location, "eligible", "ordered")
    _json_overlaps([_Destination({**location, "inner_pointer": "/id"}, {"id": "existing"}, []),
                    _Destination(location, None, [site])])
    assert site.status == "conflict" and site.reason == "existing_binding_overlap"


def test_nested_concat_does_not_guarantee_failure_marker(tmp_path):
    app, ws, first, last = setup(tmp_path, body='{"ids":[7,29,7]}', target='{"ids":"7,29,7"}')
    use, var, ext = declarations(first, last)
    use["binding"]["location"]["inner_pointer"] = "/ids"
    var["variable"].update(name="equipment_ALL", value_type="string")
    ext["extractor"].update(cardinality="all_concat", on_failure="native_concat",
                            selector={"dialect": "json_path_candidates_v1",
                                      "expression": "$.ids[*]"})
    app.changes_apply(ws, changes(tmp_path, first, [use, var, ext]))
    result = app.generate(ws, targets=("jmeter",))
    assert "JMETER_CONCAT_EXPORT_UNSUPPORTED" in {r["code"] for r in result["diagnostics"]}


@pytest.mark.parametrize("city,identifier,success", [
    ("Город 2", "id-1", True), ("Other", "id-1", False), ("Город 2", "unknown", False),
    ("invalid'", "id-1", False)])
def test_confirm_city_before_matching_building(tmp_path, city, identifier, success):
    data = {"city": city, "selected": identifier, "cities": [
        {"name": "Город 2", "rows": [{"id": "id-1", "active": True}]}]}
    app, ws, first, _ = setup(tmp_path, body=json.dumps(data))
    ops = _ops(first, "city", _chain("$.city"))
    ops += _ops(first, "wanted", _chain("$.selected"))
    ops += _ops(first, "confirmed", _chain("$.cities", document=True, where=[
        {"field": "name", "op": "==", "variable_id": "city", "operand": "label_v1"}]))
    ops += _ops(first, "building", _chain("$.rows", variable_id="confirmed", where=[
        {"field": "active", "op": "==", "value": True},
        {"field": "id", "op": "==", "variable_id": "wanted"}], field="id"))
    app.changes_apply(ws, changes(tmp_path, first, ops))
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == ("generated" if success else "blocked")
