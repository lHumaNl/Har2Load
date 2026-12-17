"""Synthetic, offline row evidence: never align independently selected columns."""

import json
from typing import cast

import pytest

from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.importer import HarImporter
from har2load.row_loop_model import check_evidence, expand, validate

type _Row = dict[str, JSONValue]
_ROOM: _Row = {"name": "initialRoom", "source": "roomAoid", "target": "objectId"}
_PHOTO: _Row = {"name": "initialFile", "source": "photo", "target": "fileId", "optional": True}
_COMPACT: _Row = {
    "name": "initialPhotos", "producer": 0, "start": 1, "end": 3, "path": "$.content",
    "fields": [_ROOM, _PHOTO], "constants": {"getPreview": True},
}
_ROWS: list[JSONValue] = [
    {"roomAoid": "a", "photo": "f/1", "extra": {"unused": True}},
    {"roomAoid": "b"},
    {"roomAoid": "a", "photo": "f/3"},
]
_BODIES = (
    r'{"getPreview": true, "fileId": "f\/1", "objectId": "a"}',
    '{"objectId":"b","getPreview":true}',
    '{"objectId":"a","getPreview":true,"fileId":"f/3"}',
)


def _capture(response: str = json.dumps({"content": _ROWS}), bodies: tuple[str, ...] = _BODIES,
             *, method: str = "POST", media: str = "application/json",
             conflict: bool = False) -> Capture:
    headers: list[JSONValue] = [{"name": "Content-Type", "value": "image/png"}] if conflict else []
    entries: list[JSONValue] = [{
        "request": {"method": "GET", "url": "https://example.invalid/list"},
        "response": {"status": 200, "headers": headers,
                     "content": {"mimeType": "application/json", "text": response}},
    }]
    for text in bodies:
        body: _Row = {"mimeType": media, "text": text}
        if conflict:
            body["params"] = []
        entries.append({"request": {"url": "https://example.invalid/file", "method": method,
                                    "postData": body}, "response": {"status": 200}})
    return HarImporter().parse(json.dumps({"log": {"entries": entries}}).encode())


def _ids(capture: Capture) -> list[str]:
    return [e.id for e in capture.exchanges]


def _persisted(ids: list[str], **updates: JSONValue) -> _Row:
    return {"name": "initialPhotos", "path": "$.content", "fields": [_ROOM, _PHOTO],
            "constants": {"getPreview": True}, "producer_id": ids[0],
            "exchange_ids": list(ids[1:]), **updates}


def _reject(capture: Capture, scenario: _Row | None = None, *, slot: int | None = None) -> None:
    with pytest.raises(Har2LoadError) as caught:
        check_evidence(expand([_COMPACT], capture), capture, scenario or {})
    error = caught.value
    assert error.code == "ROW_LOOP_EVIDENCE" and error.exit_code == 3
    assert error.location == "/row_loops/0" + (f"/exchange_ids/{slot}" if slot is not None else "")
    assert "private" not in str(error) and error.entity_id is None


def test_zero_based_inclusive_expansion_is_separate_from_selected_evidence() -> None:
    capture = _capture(conflict=True)
    original = capture.raw_bytes
    ids = _ids(capture)
    loops = expand([_COMPACT], capture)
    assert loops == [_persisted(ids)]
    assert cast(_Row, loops[0])["fields"] is not _COMPACT["fields"]
    _reject(capture)
    choices: list[JSONValue] = [{"exchange_id": ids[0], "location": "/response/content/mimeType",
                                 "representation": "mimeType"}]
    _reject(capture, {"representation_selections": choices}, slot=0)
    choices.extend({"exchange_id": key, "location": "/request/postData/params",
                    "representation": "text"} for key in ids[1:])
    check_evidence(loops, capture, {"representation_selections": choices})
    assert capture.raw_bytes == original and capture.exchanges[0].response_body.text is None


def test_sparse_rows_preserve_slashes_duplicates_and_nested_path() -> None:
    capture = _capture(json.dumps({"data": {"content": _ROWS}}), media="application/vnd.test+json")
    loops = expand([{**_COMPACT, "path": "$.data.content"}], capture)
    check_evidence(loops, capture, {})
    check_evidence(expand([], capture), capture, {})


def test_dense_loop_with_explicit_false_and_two_adjacent_consumers() -> None:
    capture = _capture(json.dumps({"content": [_ROWS[0], _ROWS[2]]}),
                       bodies=(_BODIES[0], _BODIES[2]))
    plan: _Row = {**_COMPACT, "end": 2, "fields": [_ROOM, {**_PHOTO, "optional": False}]}
    check_evidence(expand([plan], capture), capture, {})
    capture = _capture()
    plan["end"] = 3
    with pytest.raises(Har2LoadError) as caught:
        check_evidence(expand([plan], capture), capture, {})
    assert caught.value.location == "/row_loops/0/exchange_ids/1"


@pytest.mark.parametrize("changes", [
    {"producer": -1}, {"producer": False}, {"start": True}, {"end": 3.0}, {"start": 2},
    {"end": 1}, {"end": 4}, {"producer": 2}, {"producer_id": "private"}, {"extra": "private"},
])
def test_reject_invalid_compact_coordinates_and_properties(changes: _Row) -> None:
    with pytest.raises(Har2LoadError) as caught:
        expand([{**_COMPACT, **changes}], _capture())
    assert caught.value.code == "ROW_LOOP_INVALID" and "private" not in str(caught.value)


@pytest.mark.parametrize("value", [None, {}, [False], [[]], [_COMPACT]])
def test_strict_persisted_records(value: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as caught:
        validate(value, _ids(_capture()))
    assert caught.value.code == "ROW_LOOP_INVALID"


@pytest.mark.parametrize("changes", [
    {"producer_id": "unknown"}, {"producer_id": []}, {"producer_id": "a"},
    {"exchange_ids": ["b", "c"]}, {"exchange_ids": ["a", "c"]}, {"exchange_ids": ["a"]},
    {"exchange_ids": ["a", "a"]}, {"exchange_ids": ["a", {}]}, {"exchange_ids": "abc"},
    {"producer": 0}, {"unknown": "private"}, {"constants": None}, {"constants": {"p": 1}},
    {"constants": {"objectId": False}}, {"constants": {"bad.key": True}},
    {"fields": []}, {"fields": [_PHOTO]},
    {"fields": [_ROOM, _PHOTO, {**_PHOTO, "name": "p", "source": "x", "target": "y"}]},
    {"fields": [{**_ROOM, "optional": 0}]}, {"fields": [{**_ROOM, "source": "a.b"}]},
    {"fields": [{**_ROOM, "target": "_name"}]}, {"fields": [{**_ROOM, "extra": True}]},
    {"fields": [_ROOM, {**_PHOTO, "target": "objectId"}]},
    {"fields": [_ROOM, {**_PHOTO, "source": "roomAoid"}]},
    {"fields": [_ROOM, {**_PHOTO, "name": "initialRoom"}]},
    {"fields": [{**_ROOM, "name": "initialPhotos"}]}, {"fields": [{**_ROOM, "name": "x_4"}]},
])
def test_strict_references_fields_constants_and_uniqueness(changes: _Row) -> None:
    ids = ["producer", "a", "b", "c"]
    with pytest.raises(Har2LoadError) as caught:
        validate([_persisted(ids, **changes)], ids)
    assert caught.value.code == "ROW_LOOP_INVALID" and caught.value.location == "/row_loops/0"
    assert "private" not in str(caught.value)


@pytest.mark.parametrize("name", [
    "", "_x", "0name", "a" * 49, "n/1", "a.b", "é", "x_matchNr", "x_N", "x_10", "x_ALL",
    "x_g1", "H2L_private", "COOKIE_key", "protocol", "serviceHost", "userAgent2",
])
def test_reject_reserved_or_unsafe_names(name: str) -> None:
    with pytest.raises(Har2LoadError) as caught:
        expand([{**_COMPACT, "name": name}], _capture())
    assert caught.value.code == "ROW_LOOP_INVALID" and "private" not in str(caught.value)


@pytest.mark.parametrize("path", [
    "$", "$.", "$..a", "$.a.", "$.a[*]", "$.a[0]", "$.a.1", "$['a']", "$.a.b()", "$.a-b",
    "$.a.*", "$.a\n", "$.x${private}", "$" + ".a" * 65, "$" + ".abcde" * 50,
])
def test_only_simple_dot_paths(path: str) -> None:
    with pytest.raises(Har2LoadError) as caught:
        expand([{**_COMPACT, "path": path}], _capture())
    assert caught.value.code == "ROW_LOOP_INVALID" and "private" not in str(caught.value)


def test_field_and_row_boundaries() -> None:
    ids = [f"ex{i}" for i in range(1002)]
    fields: list[JSONValue] = [
        {"name": f"v{i}", "source": f"s{i}", "target": f"t{i}"} for i in range(9)
    ]
    validate([_persisted(ids[:-1], name="a" * 48, fields=fields[:-1], constants={})], ids)
    for bad in (_persisted(ids), _persisted(ids[:3], fields=fields)):
        with pytest.raises(Har2LoadError):
            validate([bad], ids)


def test_loop_order_disjoint_producers_and_cross_loop_names() -> None:
    ids = [f"ex{i}" for i in range(6)]
    first = _persisted(ids[:3])
    second = _persisted(ids[3:], name="other", fields=[{**_ROOM, "name": "otherRoom"}])
    validate([first, second], tuple(ids))
    for loops in ([second, first], [first, {**second, "producer_id": "ex2",
                                           "exchange_ids": ["ex3", "ex4"]}],
                  [first, {**second, "name": "initialRoom"}],
                  [first, {**second, "fields": [_ROOM]}],
                  [first, {**second, "producer_id": "ex0", "exchange_ids": ["ex1", "ex2"]}]):
        with pytest.raises(Har2LoadError) as caught:
            validate(cast(list[JSONValue], loops), ids)
        assert caught.value.code == "ROW_LOOP_INVALID" and caught.value.location == "/row_loops/1"


@pytest.mark.parametrize("text", [
    "private", "{}", "[]", '{"content":{}}', '{"content":[]}', '{"content":[{},{}]}',
    '{"content":[{},{},{},{}]}', '{"content":[],"content":[{},{},{}]}',
])
def test_missing_ambiguous_or_miscounted_producer(text: str) -> None:
    _reject(_capture(text))


@pytest.mark.parametrize("row", [
    None, [], {}, {"roomAoid": "private"}, {"roomAoid": "b", "photo": None},
    {"roomAoid": "b", "photo": "f/3"},
])
def test_missing_required_nonobject_or_unpaired_optional(row: JSONValue) -> None:
    _reject(_capture(json.dumps({"content": [_ROWS[0], row, _ROWS[2]]})), slot=1)


@pytest.mark.parametrize("body", [
    "[]", "private", '{"objectId":"a","getPreview":true}', '{"objectId":"b"}',
    '{"objectId":"b","getPreview":1}', '{"objectId":"b","getPreview":false}',
    '{"objectId":"b","getPreview":true,"fileId":null}',
    '{"objectId":"b","getPreview":true,"fileId":"f/3"}',
    '{"objectId":"b","getPreview":true,"objectId":"b"}',
    '{"objectId":"b","getPreview":true,"other":{"private":false}}',
])
def test_reject_misaligned_sparse_or_surplus_request_values(body: str) -> None:
    _reject(_capture(bodies=(_BODIES[0], body, _BODIES[2])), slot=1)


def test_reject_shifted_optional_across_matching_required_ids() -> None:
    _reject(_capture(bodies=(_BODIES[2], _BODIES[1], _BODIES[0])), slot=0)


def _token_capture(token: JSONValue) -> Capture:
    rows = [_ROWS[0], _ROWS[1], {"roomAoid": token, "photo": "f/3"}]
    body = json.dumps({"getPreview": True, "objectId": token, "fileId": "f/3"})
    return _capture(json.dumps({"content": rows}), (*_BODIES[:2], body))


@pytest.mark.parametrize("token", [
    None, "", 3, False, [], {}, "x" * 257, "é", "x y", "x\n", "a\\b", 'a"b', "a+b",
    "a%2Fb", "${private}", "a?b", "a:b",
])
def test_equal_values_still_require_a_json_slot_safe_id(token: JSONValue) -> None:
    _reject(_token_capture(token), slot=2)


def test_literal_slashes_and_unreserved_alphabet_at_id_bound() -> None:
    capture = _token_capture("aB0./_~-" * 32)
    check_evidence(expand([_COMPACT], capture), capture, {})


def test_post_json_only() -> None:
    _reject(_capture(method="PUT"), slot=0)
    _reject(_capture(media="text/plain"), slot=0)


def test_no_consumer_local_bindings_producers_or_code() -> None:
    capture = _capture()
    event: _Row = {"exchange_id": _ids(capture)[-1]}
    for key in ("bindings", "extractors"):
        _reject(capture, {"parameters": {key: [event]}}, slot=2)
    _reject(capture, {"target_extensions": {"blocks": [{"placement": event}]}}, slot=2)
    variable: _Row = {"name": "other", "initialize": event, "source": {"kind": "literal"}}
    _reject(capture, {"parameters": {"variables": [variable]}}, slot=2)
    event["exchange_id"] = _ids(capture)[0]
    check_evidence(expand([_COMPACT], capture), capture, {"parameters": {"extractors": [event]}})


@pytest.mark.parametrize("name", [
    "initialPhotos", "initialRoom", "initialFile_matchNr", "initialRoom_1", "initialFile_ALL",
    "initialFile_2_ALL",
])
def test_no_model_or_external_input_namespace_aliases(name: str) -> None:
    capture = _capture()
    variable: _Row = {"name": name, "initialize": {}, "source": {"kind": "literal"}}
    _reject(capture, {"parameters": {"variables": [variable]}})
    variable.update(name="other", source={"kind": "external", "key": name})
    _reject(capture, {"parameters": {"variables": [variable]}})
