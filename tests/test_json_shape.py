import json
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application, error_response
from har2load.cli import main
from har2load.domain import Har2LoadError, JSONValue
from har2load.json_shape import inspect_json
from har2load.parameters import MAX_LOCATION_LENGTH
from har2load.values import MAX_JSON_DEPTH, MAX_TEXT_BYTES
from tests.test_changes_application import write_change

type _Fixture = tuple[Application, Path, str]


def _workspace(tmp_path: Path, text: str | None, *, request: JSONValue = None,
               **metadata: JSONValue) -> _Fixture:
    content = {"mimeType": "application/json", **metadata}
    if text is not None:
        content["text"] = text
    req: dict[str, JSONValue] = {"method": "POST", "url": "https://example.invalid/"}
    if request is not None:
        req["postData"] = request
    entry = {"request": req, "response": {"status": 200, "content": content}}
    source, workspace = tmp_path / "synthetic.har", tmp_path / "ws"
    source.write_text(json.dumps({"log": {"entries": [entry]}}))
    app = Application()
    app.import_capture(source, workspace)
    return app, workspace, app.importer.parse(source.read_bytes()).exchanges[0].id


def _view(fixture: _Fixture, **options: Any) -> dict[str, Any]:
    app, workspace, exchange = fixture
    args = {"revision": 1, "exchange_id": exchange, "side": "response", "pointer": "",
            "decode_string": False, "offset": 0, "limit": 20, **options}
    return inspect_json(app, workspace, **args)


def test_shape_has_only_immediate_children_in_source_order(tmp_path: Path) -> None:
    fixture = _workspace(tmp_path, '{"z/~":{"private":1},"":[true,null],"0":"hidden"}')
    result = _view(fixture)
    assert result["operation"] == "inspect-json" and result["status"] == "ok"
    assert result["scenario_revision"] == 1 and result["workspace_id"]
    data = result["data"]
    assert data["contains_sensitive_data"] and data["redaction"] == "off"
    assert (data["pointer"], data["inner_pointer"]) == ("", None)
    assert (data["type"], data["cardinality"]) == ("object", 3)
    assert data["children"] == [
        {"key": "z/~", "pointer": "/z~1~0", "type": "object", "cardinality": 1},
        {"key": "", "pointer": "/", "type": "array", "cardinality": 2},
        {"key": "0", "pointer": "/0", "type": "string", "cardinality": None},
    ]
    assert "hidden" not in json.dumps(result)
    assert _view(fixture, pointer="/z~1~0")["data"]["children"][0]["pointer"] == "/z~1~0/private"


def test_array_paging_and_scalar_shapes_are_value_free(tmp_path: Path) -> None:
    fixture = _workspace(tmp_path, '{"a":[null,false,1234567,1.25,"hidden",{},[]]}')
    first = _view(fixture, pointer="/a", limit=3)
    assert first["truncated"] and first["data"]["cardinality"] == 7
    assert "1234567" not in json.dumps(first)
    assert [row["type"] for row in first["data"]["children"]] == ["null", "boolean", "number"]
    second = _view(fixture, **first["continuation"])
    assert second["data"]["children"] == [
        {"index": 3, "pointer": "/a/3", "type": "number", "cardinality": None},
        {"index": 4, "pointer": "/a/4", "type": "string", "cardinality": None},
        {"index": 5, "pointer": "/a/5", "type": "object", "cardinality": 0},
    ]
    last = _view(fixture, **second["continuation"])
    assert not last["truncated"] and last["continuation"] is None
    assert last["data"]["children"][0]["index"] == 6
    scalar = _view(fixture, pointer="/a/4")
    assert scalar["data"]["children"] == [] and "hidden" not in json.dumps(scalar)


def test_decode_is_explicit_and_inner_paths_do_not_address_the_body(tmp_path: Path) -> None:
    embedded = json.dumps({"a/b~": ["private-value"], "nested": '{"hidden":42}'})
    fixture = _workspace(tmp_path, json.dumps({"content": [embedded]}))
    outer = _view(fixture, pointer="/content/0")
    assert outer["data"]["type"] == "string" and outer["data"]["children"] == []
    result = _view(fixture, pointer="/content/0", decode_string=True, limit=1)
    assert result["data"]["inner_pointer"] == ""
    assert result["data"]["children"] == [
        {"key": "a/b~", "inner_pointer": "/a~1b~0", "type": "array", "cardinality": 1}]
    assert result["continuation"] == {
        "exchange_id": fixture[2], "side": "response", "pointer": "/content/0",
        "decode_string": True, "revision": 1, "offset": 1, "limit": 1,
    }
    second = _view(fixture, **result["continuation"])
    assert second["data"]["children"][0]["type"] == "string"
    assert "hidden" not in json.dumps(second) and "private-value" not in json.dumps(result)


def test_decode_of_string_root_stops_at_one_layer(tmp_path: Path) -> None:
    fixture = _workspace(tmp_path, json.dumps(json.dumps('{"hidden":true}')))
    result = _view(fixture, decode_string=True)
    assert result["data"]["type"] == "string"
    assert result["data"]["children"] == [] and "hidden" not in json.dumps(result)


def test_cli_can_follow_inner_pointer_without_printing_values(tmp_path, capsys):
    inner = json.dumps([{"item": "PRIVATE_VALUE", "qty": 500}])
    _, ws, eid = _workspace(tmp_path, json.dumps({"settings": inner}))
    args = ["inspect-json", "--workspace", str(ws), "--revision", "1", "--exchange", eid,
            "--side", "response", "--pointer", "/settings", "--inner-pointer", "/0", "--limit", "1"]
    assert main(args) != 0
    capsys.readouterr()
    assert main([*args, "--decode-string"]) == 0
    raw = capsys.readouterr().out
    assert "PRIVATE_VALUE" not in raw
    result = json.loads(raw)
    assert result["data"]["children"][0]["inner_pointer"] == "/0/item"
    assert result["continuation"]["inner_pointer"] == "/0"


@pytest.mark.parametrize(("inner", "code"), [
    ('{"a":1,"a":2}', "JSON_STRING_INVALID"),
    ("[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1), "JSON_LIMIT_EXCEEDED"),
])
def test_embedded_json_obeys_the_same_strict_limits(tmp_path: Path, inner: str, code: str) -> None:
    fixture = _workspace(tmp_path, json.dumps([inner]))
    assert _view(fixture, pointer="/0")["data"]["type"] == "string"
    with pytest.raises(Har2LoadError) as caught:
        _view(fixture, pointer="/0", decode_string=True)
    assert caught.value.code == code


def test_revision_selects_only_the_requested_body_without_writes(tmp_path: Path) -> None:
    request = {"mimeType": "application/json", "text": '{"field":null}', "params": []}
    fixture = _workspace(tmp_path, "W10=", request=request, encoding="base64")
    app, workspace, entity = fixture
    change = write_change(tmp_path, entity, [{
        "op": "resolve_representation", "exchange_id": entity,
        "location": "/request/postData/params", "representation": "text",
    }])
    app.changes_apply(workspace, change)
    before = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    with pytest.raises(Har2LoadError) as caught:
        _view(fixture, side="request", revision=1)
    assert caught.value.code == "BINDING_REPRESENTATION_CONFLICT"
    assert _view(fixture, revision=1)["data"]["type"] == "array"
    selected = _view(fixture, side="request", revision=2)
    assert selected["scenario_revision"] == 2 and selected["data"]["type"] == "object"
    assert before == {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}


@pytest.mark.parametrize(("text", "code"), [
    (None, "JSON_BODY_UNAVAILABLE"), ("", "JSON_BODY_EMPTY"),
    ("<html>hidden</html>", "JSON_INVALID"), ('{"hidden":1,"hidden":2}', "JSON_INVALID"),
    ("NaN", "JSON_INVALID"), ('"\\ud800"', "JSON_INVALID"),
    (" " * MAX_TEXT_BYTES + "0", "JSON_LIMIT_EXCEEDED"),
    ("[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1), "JSON_LIMIT_EXCEEDED"),
], ids=["absent", "empty", "html", "duplicate", "nonfinite", "surrogate", "bytes", "depth"])
def test_invalid_or_missing_bodies_do_not_disclose_values(
    tmp_path: Path, text: str | None, code: str,
) -> None:
    with pytest.raises(Har2LoadError) as caught:
        _view(_workspace(tmp_path, text))
    assert caught.value.code == code
    assert "hidden" not in json.dumps(error_response("inspect-json", caught.value))


@pytest.mark.parametrize(("metadata", "code"), [
    ({"mimeType": "application/octet-stream"}, "JSON_BODY_NONTEXT"),
    ({"encoding": "unknown"}, "JSON_BODY_UNSUPPORTED"),
    ({"encoding": "base64"}, "JSON_BODY_INVALID"),
])
def test_unavailable_views_never_fall_back_to_raw_har_text(
    tmp_path: Path, metadata: dict[str, JSONValue], code: str,
) -> None:
    fixture = _workspace(tmp_path, '{"hidden":1}', **metadata)
    with pytest.raises(Har2LoadError) as caught:
        _view(fixture)
    assert (caught.value.code, caught.value.exit_code) == (code, 3)


@pytest.mark.parametrize(("options", "code"), [
    ({"side": "Response"}, "VIEW_ARGUMENT_CONFLICT"), ({"side": ""}, "VIEW_ARGUMENT_CONFLICT"),
    ({"revision": None}, "REVISION_NOT_FOUND"), ({"revision": 2}, "REVISION_NOT_FOUND"),
    ({"exchange_id": "hidden"}, "EXCHANGE_NOT_FOUND"), ({"offset": -1}, "VIEW_RANGE_INVALID"),
    ({"limit": 51}, "VIEW_RANGE_INVALID"), ({"limit": 0}, "VIEW_RANGE_INVALID"),
    ({"pointer": "/~2"}, "LOCATION_INVALID"), ({"pointer": "/00"}, "LOCATION_NOT_FOUND"),
    ({"pointer": "/0/a"}, "LOCATION_NOT_FOUND"), ({"decode_string": 1}, "VIEW_ARGUMENT_CONFLICT"),
    ({"pointer": "/" * (MAX_LOCATION_LENGTH + 1)}, "LOCATION_TOO_LONG"),
    ({"decode_string": True}, "JSON_STRING_REQUIRED"),
    ({"pointer": "/0", "decode_string": True}, "JSON_STRING_INVALID"),
])
def test_rejected_selections(tmp_path: Path, options: dict[str, Any], code: str) -> None:
    with pytest.raises(Har2LoadError) as caught:
        _view(_workspace(tmp_path, '["hidden()"]'), **options)
    assert caught.value.code == code
    assert "hidden" not in json.dumps(error_response("inspect-json", caught.value))


def test_oversized_keys_never_become_misleading_pointers(tmp_path: Path) -> None:
    too_long = "x" * (MAX_LOCATION_LENGTH + 1)
    escaped = "/" * (MAX_LOCATION_LENGTH // 2)
    fixture = _workspace(tmp_path, json.dumps({too_long: [], escaped: {}, "ok": 1}))
    first, second, last = _view(fixture)["data"]["children"]
    assert first["key"] is None and second["key"] == escaped
    for row in first, second:
        assert row["pointer"] is None and row["pointer_error"] == "LOCATION_TOO_LONG"
    assert last["pointer"] == "/ok"
    assert _view(fixture, offset=10**100)["data"]["children"] == []


def test_escaped_output_budget_pages_whole_rows_without_skips(tmp_path: Path) -> None:
    keys = ["😀" * (MAX_LOCATION_LENGTH - 3) + str(i) for i in range(50)]
    pointer = "/" + "😀" * (MAX_LOCATION_LENGTH - 1)
    body = {pointer[1:]: json.dumps(dict.fromkeys(keys))}
    fixture = _workspace(tmp_path, json.dumps(body))
    result = _view(fixture, pointer=pointer, decode_string=True, limit=50)
    assert result["truncated"]
    seen = []
    while True:
        assert len(json.dumps(result)) < 65536
        rows = result["data"]["children"]
        assert rows and result["data"]["offset"] == len(seen)
        seen.extend(row["key"] for row in rows)
        if result["continuation"] is None:
            break
        result = _view(fixture, **result["continuation"])
    assert seen == keys
