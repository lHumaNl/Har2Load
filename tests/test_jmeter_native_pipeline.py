"""A native producer and a local authored operation must coexist in the same response."""

import json
import xml.etree.ElementTree as ET

import pytest

from har2load.application import Application
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from tests.test_exchange_review_fields import _repin
from tests.test_extension_application import block
from tests.test_parameter_application import changes, declarations

SOURCE = ("def sizes = ['B2': 'oversize', 'S1': 'standard']\n"
          "vars.put('displaySize', sizes.get(vars.get('sizeCode'), 'unknown'))")


def catalog_case(path, *, code="B2", destination="local", json_outputs=None):
    app, ws = Application(), path / "workspace"
    raw = path / "catalog.har"
    raw.write_text(json.dumps({"log": {"entries": [
        {"request": {"method": "GET", "url": "https://example.invalid/catalog"},
         "response": {"status": 200, "content": {"mimeType": "application/json",
                                                 "text": json.dumps({"sizeCode": code})}}},
        {"request": ({"method": "POST", "url": "https://example.invalid/search",
                      "postData": {"mimeType": "application/json", "text": '{"size":"old"}'}}
                     if destination in ("json", "local_json") else
                     {"method": "GET", "url": "https://example.invalid/search?size=oversize"}),
         "response": {"status": 200}}]}}))
    app.import_capture(raw, ws)
    first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    use, size, extractor = declarations(first, last)
    size["variable"].update(name="sizeCode", value_type="string")
    extractor["extractor"]["selector"]["expression"] = "$.sizeCode"
    output = {**size["variable"], "id": "display", "name": "displaySize",
              "source": {"kind": "agent_code", "behavior_id": "classify"}}
    use["binding"].update(variable_id="display", location={"area": "request_query", "index": 0})
    script = {**block(first), "behavior_id": "classify", "inputs": ["var_id"],
              "outputs": ["display"], "source": SOURCE, "purpose": "Classify catalog size codes",
              "runtime_abi": "jmeter_local_groovy_v1", "reset_outputs": False,
              "failure_policy": "author_managed", "failed_input_policy": "author_managed",
              "placement": {"event": "after_response", "exchange_id": first}}
    ops = [use, size, extractor]
    if destination in ("local", "local_json"):
        if destination == "local_json":
            use["binding"]["location"] = {"area": "request_json", "pointer": "/size"}
        if json_outputs is not None:
            script["json_string_outputs"] = json_outputs
        ops.extend([{"op": "upsert_variable", "variable": output},
                    {"op": "upsert_code_block", "block": script}])
    else:
        use["binding"]["variable_id"] = "var_id"
        if destination == "json":
            use["binding"]["location"] = {"area": "request_json", "pointer": "/size"}
    change = changes(path, first, ops)
    app.changes_apply(ws, change)
    return app, ws, raw, change


def test_local_string_needs_explicit_json_content_contract(tmp_path):
    app, ws, _, _ = catalog_case(tmp_path, destination="local_json")
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == "blocked"
    assert "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED" in {
        d["code"] for d in result["diagnostics"]}


def test_declared_json_string_has_one_set_of_quotes_and_no_wrapper(tmp_path):
    app, ws, _, _ = catalog_case(tmp_path, destination="local_json", json_outputs=["display"])
    out = tmp_path / "out"
    result = app.generate(ws, targets=("jmeter",), output=out)
    assert result["data"]["generation_status"] == "generated", result["diagnostics"]
    root = ET.parse(out / "jmeter/scenario.jmx")
    _, consumer = root.iter("HTTPSamplerProxy")
    assert consumer.findtext(".//*[@name='Argument.value']") == '{"size":"${displaySize}"}'
    script, = [n for n in root.iter() if n.tag.startswith("JSR223")]
    assert script.findtext("*[@name='script']") == SOURCE
    target = json.loads((out / "report.json").read_bytes())["targets"]["jmeter"]
    assert target["local_json_string_policy"] == "author_escaped_contents_v1"
    assert review_exchanges(app, ws, out, source=None, selection=None, offset=0,
                            limit=2, review_pin=None)["data"]["total"] == 2


@pytest.mark.parametrize("outputs", [[], ["var_id"], ["display", "display"], "display"])
def test_json_string_contract_requires_unique_declared_outputs(tmp_path, outputs):
    with pytest.raises(Har2LoadError) as caught:
        catalog_case(tmp_path, destination="local_json", json_outputs=outputs)
    assert caught.value.code == "CHANGE_INVALID"


def test_escaped_json_content_is_not_a_query_value(tmp_path):
    app, ws, _, _ = catalog_case(tmp_path, json_outputs=["display"])
    assert app.generate(ws, targets=("jmeter",))["data"]["generation_status"] == "blocked"


def test_json_output_must_be_a_string_even_without_a_consumer(tmp_path):
    app, ws, _, change = catalog_case(tmp_path, destination="local_json", json_outputs=["display"])
    ops = json.loads(change.read_bytes())["operations"]
    first = app.summary(ws)["data"]["entries"][0]["id"]
    variable = next(op for op in ops if op.get("variable", {}).get("id") == "display")
    variable["variable"]["value_type"] = "integer"
    bad = changes(tmp_path, first, [variable, {"op": "remove_binding", "id": "bind_id"}],
                  identifier="bad_type", base=2)
    with pytest.raises(Har2LoadError) as caught:
        app.changes_validate(ws, bad)
    assert caught.value.code == "EXTENSION_INVALID"


def test_one_correct_json_binding_does_not_authorize_another_encoding(tmp_path):
    app, ws, _, _ = catalog_case(tmp_path, destination="local_json", json_outputs=["display"])
    first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    mixed = {"op": "upsert_binding", "binding": {
        "id": "extra", "variable_id": "display", "exchange_id": last,
        "location": {"area": "request_path", "index": 0}}}
    app.changes_apply(ws, changes(tmp_path, first, [mixed], identifier="mixed", base=2))
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == "blocked"
    assert any(d["entity_id"] == "extra" for d in result["diagnostics"])


@pytest.mark.parametrize("damage", ["quotes", "version"])
def test_review_rejects_rehashed_local_json_contract_drift(tmp_path, damage):
    app, ws, _, _ = catalog_case(tmp_path, destination="local_json", json_outputs=["display"])
    out = tmp_path / "out"
    app.generate(ws, targets=("jmeter",), output=out)
    root = ET.parse(out / "jmeter/scenario.jmx").getroot()
    _, consumer = root.iter("HTTPSamplerProxy")
    if damage == "quotes":
        consumer.find(".//*[@name='Argument.value']").text = '{"size":${displaySize}}'
    _repin(out, root, version="0.24.0a1" if damage == "version" else None)
    with pytest.raises(Har2LoadError) as caught:
        review_exchanges(app, ws, out, source=None, selection=None, offset=0,
                         limit=1, review_pin=None)
    assert caught.value.exit_code == 3


def test_native_extract_then_local_postprocessor_then_visible_consumer(tmp_path):
    app, ws, _, _ = catalog_case(tmp_path)
    out = tmp_path / "out"
    check = app.generate(ws, targets=("jmeter",))
    result = app.generate(ws, targets=("jmeter",), output=out)
    assert check["data"]["files"] == result["data"]["files"]
    assert result["data"]["generation_status"] == "generated", result["diagnostics"]
    root = ET.parse(out / "jmeter/scenario.jmx")
    first, last = root.iter("HTTPSamplerProxy")
    branch, = [b[i + 1] for b in root.iter("hashTree") for i, n in enumerate(b) if n is first]
    native, local = [n for n in branch if n.tag in ("JSONPostProcessor", "JSR223PostProcessor")]
    assert (native.tag, local.tag) == ("JSONPostProcessor", "JSR223PostProcessor")
    assert native.findtext("*[@name='JSONPostProcessor.referenceNames']") == "sizeCode"
    assert local.findtext("*[@name='script']") == SOURCE
    assert [n for n in root.iter() if n.tag.startswith("JSR223")] == [local]
    assert last.findtext(".//*[@name='Argument.value']") == "${displaySize}"
    report = json.loads((out / "report.json").read_bytes())
    target = report["targets"]["jmeter"]
    assert target["native_extractor_count"] == target["local_groovy_count"] == 1
    assert report["generation"]["failure_changes_json_type"] is False
    declared = next(v for v in report["variables"] if v["id"] == "display")
    assert declared["failure_policy"]["jmeter"]["policy"] == "author_managed"
    assert not any(m["kind"] == "reset_outputs" and m["target"] == "jmeter"
                   for m in report["source_map"])
    assert review_exchanges(app, ws, out, source=None, selection=None, offset=0,
                            limit=2, review_pin=None)["data"]["total"] == 2


@pytest.mark.parametrize("destination", ["form", "json", "local"])
def test_recorded_quotes_only_block_an_actual_unescaped_json_destination(tmp_path, destination):
    app, ws, _, _ = catalog_case(tmp_path, code='a"b', destination=destination)
    out = tmp_path / "out"
    result = app.generate(ws, targets=("jmeter",), output=out)
    jmx = out / "jmeter/scenario.jmx"
    if destination == "json":
        assert result["data"]["generation_status"] == "blocked" and not jmx.exists()
        return
    assert result["data"]["generation_status"] == "generated"
    root = ET.parse(jmx)
    assert len(list(root.iter("JSONPostProcessor"))) == 1
    assert len(list(root.iter("JSR223PostProcessor"))) == (destination == "local")
    expected = "${sizeCode}" if destination == "form" else "${displaySize}"
    _, consumer = root.iter("HTTPSamplerProxy")
    assert consumer.findtext(".//*[@name='Argument.value']") == expected
    assert consumer.findtext(".//*[@name='HTTPArgument.always_encode']") == "true"
