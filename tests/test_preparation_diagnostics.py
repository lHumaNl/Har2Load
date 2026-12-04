import json

from tests.test_changes_application import setup_workspace, write_change
from tests.test_host_rule_cli import invoke
from tests.test_materialization import build, fixture


def test_http2_header_diagnostic_locates_the_exact_raw_field():
    case = fixture({"headers": [{"name": "X-OK", "value": "ok"},
                                {"name": ":authority", "value": "private.invalid"}]})
    item = next(d for d in build(case).diagnostics if d.code == "GENERATION_HEADER_INVALID")
    assert item.entity_id == case[0].exchanges[0].id and item.location == "/request/headers/1/name"
    assert "convert http1" in item.message and "private.invalid" not in item.message


def test_unbound_postdata_has_its_own_diagnostic():
    case = fixture({"method": "POST", "postData": {"mimeType": "application/json",
                                                    "text": '{"x":1}', "params": []}})
    item = next(d for d in build(case).diagnostics
                if d.code == "REQUEST_BODY_REPRESENTATION_REQUIRED")
    assert item.location == "/request/postData/params"


def test_invalid_header_value_reports_raw_index_not_the_data():
    case = fixture({"headers": [{"name": "X-Preview", "value": "secret\x00data"}]})
    item = next(d for d in build(case).diagnostics if d.code == "GENERATION_HEADER_INVALID")
    assert item.location == "/request/headers/0/value" and "secret" not in item.message


def test_changes_errors_identify_exchange_and_pointer(tmp_path, capsys):
    _, _, ws, entity, group = setup_workspace(tmp_path)
    change = write_change(tmp_path, entity, [{"op": "rename_group", "name": "correct",
                                              "group_id": group}])
    document = json.loads(change.read_bytes())
    document["evidence"][0]["location"] = "/response/body"
    change.write_text(json.dumps(document))
    result = invoke(capsys, "changes", "validate", change, "--workspace", ws, code=3)
    error = result["diagnostics"][0]
    assert (error["code"], error["location"], error["entity_id"]) == (
        "EVIDENCE_PATH_MISSING", "/response/body", entity)
    document["evidence"][0]["location"] = "/response"
    document["operations"] = [{"op": "resolve_representation", "exchange_id": entity,
                               "location": "/request/postData/params", "representation": "text"}]
    change.write_text(json.dumps(document))
    error = invoke(capsys, "changes", "validate", change, "--workspace", ws,
                   code=3)["diagnostics"][0]
    assert (error["code"], error["entity_id"]) == ("RESOLVE_WITHOUT_CONFLICT", entity)
