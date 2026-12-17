"""Pinned file exports are complete, private and separate from stdout continuations."""

import hashlib
import json

import pytest

from har2load.cli import main
from tests.test_parameter_application import changes, declarations, setup


def invoke(capsys, *args, code=0):
    result = main(list(map(str, args)))
    raw = capsys.readouterr().out
    assert result == code, raw[:400]
    assert "private-value" not in raw
    return json.loads(raw)


def test_inspect_file_unwraps_json_and_pins_index(tmp_path, capsys):
    app, ws, first, _ = setup(tmp_path, body='{"id":"private-value"}')
    out = tmp_path / "response.json"
    args = ("inspect", "--workspace", ws, "--index", 0, "--section", "response", "--output", out)
    invoke(capsys, *args, code=2)
    assert not out.exists()
    result = invoke(capsys, *args, "--revision", 1)
    assert result["data"]["output_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    doc = json.loads(out.read_bytes())
    assert doc["scenario_revision"] == 1 and doc["exchange_id"] == first
    assert json.loads(doc["content"]["content"]["text"])["id"] == "private-value"
    invoke(capsys, *args, "--revision", 1, code=4)
    invoke(capsys, *args, "--revision", 1, "--limit", 1, code=2)
    invoke(capsys, *args, "--revision", 1, "--offset", 0, code=2)
    invoke(capsys, *args, "--revision", 1, "--exchange", first, code=2)
    assert app.summary(ws)["scenario_revision"] == 1


@pytest.mark.parametrize("command", ["inspect", "validate", "audit", "inspect-json"])
def test_pinned_file_modes(tmp_path, capsys, command):
    app, ws, first, last = setup(tmp_path, body=json.dumps({"id": 7, "items": list(range(150))}))
    app.changes_apply(ws, changes(tmp_path, first, declarations(first, last)))
    out = tmp_path / "new.json"
    options = {"inspect": ["--section", "parameters"], "audit": ["bindings"], "validate": [],
               "inspect-json": ["--index", 0, "--side", "response", "--pointer", "/items"]}
    args = (command, *options[command], "--workspace", ws, "--revision", 2)
    invoke(capsys, *args, "--output", ws / "new.json", code=3)
    assert not (ws / "new.json").exists()
    result = invoke(capsys, *args, "--output", out)
    doc = json.loads(out.read_bytes())
    assert result["continuation"] is None and doc["scenario_revision"] == 2
    if command == "validate":
        assert len(doc["checks"]) == 1 and not doc["diagnostics"]
    elif command == "audit":
        assert len(doc["rows"]) == 1 and doc["counts"]["equal"] == 1
    elif command == "inspect-json":
        assert len(doc["children"]) == 150
    else:
        assert doc["content"]["bindings"][0]["id"] == "bind_id"


@pytest.mark.parametrize("key,actual,limit", [("evidence", 50, 32), ("operations", 116, 100)])
def test_limit_message_is_actionable(tmp_path, capsys, key, actual, limit):
    _, ws, first, last = setup(tmp_path)
    path = changes(tmp_path, first, declarations(first, last))
    data = json.loads(path.read_bytes())
    data[key] = [data[key][-1]] * actual
    path.write_text(json.dumps(data))
    err = invoke(capsys, "changes", "validate", path, "--workspace", ws, code=3)["diagnostics"][0]
    assert err["code"] == "CHANGE_INVALID" and err["location"] == "/" + key
    assert str(actual) in err["message"] and str(limit) in err["message"]


def test_field_map_links_equal_scalars_without_printing_values(tmp_path, capsys):
    _, ws, _, _ = setup(tmp_path, body='{"id":"private-value","items":[1,1,1]}',
                         target="private-value")
    file = tmp_path / "fields"
    invoke(capsys, "inspect", "--workspace", ws, "--revision", 1,
           "--section", "field-map", "--output", file)
    assert "private-value" not in file.read_text()
    a, b = json.loads(file.read_bytes())["content"]["entries"]
    assert a["response"]["fields"]["id"] == b["request"]["fields"]["orderId"]
    assert a["response"]["fields"]["items"]["count"] == 3


def test_field_map_header_only_json_and_typed_equality(tmp_path, capsys):
    app, *_ = setup(tmp_path, body='{"id":7.00,"other":7.0000000000000000001,"flag":true,"n":1}')
    src = tmp_path / "source.har"
    raw = json.loads(src.read_bytes())
    first, last = raw["log"]["entries"]
    for msg, key in [(first["response"], "content"), (last["request"], "postData")]:
        del msg[key]["mimeType"]
        msg["headers"] = [{"name": "Content-Type", "value": "application/json"}]
    ws, out = tmp_path / "header", tmp_path / "map"
    src.write_text(json.dumps(raw))
    app.import_capture(src, ws)
    invoke(capsys, "inspect", "--workspace", ws, "--revision", 1,
           "--section", "field-map", "--output", out)
    a, b = json.loads(out.read_bytes())["content"]["entries"]
    fields = a["response"]["fields"]
    assert fields["id"] == b["request"]["fields"]["orderId"]
    assert fields["id"] != fields["other"]
    assert fields["flag"]["alias"] != fields["n"]["alias"]
