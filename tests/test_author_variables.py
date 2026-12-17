"""Synthetic, in-memory author-plan compilation and ordinary scenario acceptance."""

import json
from typing import cast

import pytest

from har2load import jmeter_text_extractor
from har2load.author_variables import compile_variables
from har2load.binding_locations import SourceViews
from har2load.domain import Har2LoadError, JSONValue
from har2load.grouping import StepGrouper
from har2load.importer import HarImporter
from har2load.parameters import MAX_BINDINGS, MAX_NATIVE_INPUT_BYTES, MAX_VARIABLES, ParameterModel
from har2load.scenario import ChangeSet, ScenarioEditor

type Row = dict[str, JSONValue]
_PATH: Row = {"exchange": 0, "json_path": "$.id"}
_COPY: Row = {"input": "LOGIN_ACCOUNT", "copy_form": {"exchange": 2, "index": 1}}
_FORM = "application/x-www-form-urlencoded"
_QUERY: Row = {"exchange": 1, "area": "request_query", "index": 0}


def _views(*, conflict: bool = False, choice: str | None = None) -> SourceViews:
    form: Row = {"mimeType": _FORM, "text": "a=unused&a=private%2Bfield+%2520"}
    if conflict:
        form["params"] = [{"name": "a", "value": "skip"}, {"name": "a", "value": "other%20+"}]
    posts: list[Row | None] = [None, {"mimeType": "application/json", "text": json.dumps(
        {"id": "abc", "nested": '[{"id":7}]'})}, form,
        {"mimeType": _FORM, "text": "a=different&a=private%2Bfield%20%2520"}]
    entries = [_entry(post) for post in posts]
    capture = HarImporter().parse(json.dumps({"log": {"entries": entries}}).encode())
    selections: list[JSONValue] = [] if not choice else [{
        "exchange_id": capture.exchanges[2].id, "location": "/request/postData/params",
        "representation": choice, "change_id": "selected",
    }]
    return SourceViews(capture, selections)


def _entry(post: Row | None) -> Row:
    request: Row = {"url": "https://example.invalid/items/abc?id=abc", "method": "POST",
                    "headers": [{"name": "X-Id", "value": "abc"}]}
    if post is not None:
        request["postData"] = post
    return {"request": request, "response": {
        "status": 200, "headers": [{"name": "Location", "value": "/a?token=abc"},
                                   {"name": "Location", "value": "/b?token=def"}],
        "content": {"mimeType": "application/json",
                    "text": '{"id":"abc","number":7,"text":"<i>abc</i><i>def</i>",'
                            '"items":[{"id":"abc"},{"id":"def"}]}'},
    }}


def _accepted(operations: list[Row], views: SourceViews) -> dict[str, Row]:
    capture = views.capture
    grouping = StepGrouper().group(capture)
    changes = ChangeSet.parse({
        "schema_version": "1.0", "change_id": "compile", "author": "synthetic",
        "rationale": "Check authored operations against the normal editor.",
        "base_revision": 1, "operations": cast(JSONValue, operations),
        "evidence": [{"exchange_id": capture.exchanges[0].id, "location": ""}],
    })
    editor = ScenarioEditor()
    result = editor.apply(editor.initial(capture, grouping), capture, grouping, changes)
    checks = ParameterModel.checks(cast(Row, result["parameters"]), capture)
    return {str(check["variable_id"]): check for check in checks if isinstance(check, dict)}


def test_order_defaults_and_exact_targets() -> None:
    views = _views()
    ops = compile_variables([
        {"name": "id", "from": _PATH, "to": [
            {"exchange": 1, "pointer": "/id"}, {**_QUERY, "url_encoding": "unreserved_v1"},
            {"exchange": [3, 1], "area": "request_header", "index": 0}]},
        {"name": "number", "type": "integer", "sensitive": False, "purpose": "Row ID",
         "from": {"exchange": 0, "json_path": "$.number"},
         "to": [{"exchange": 1, "pointer": "/nested", "inner_pointer": "/0/id"}]},
    ], views)
    assert [op["op"] for op in ops] == ["upsert_variable", "upsert_extractor"] * 2 + [
        "upsert_binding"] * 5
    _assert_defaults(ops, views)
    assert [cast(Row, op["binding"])["exchange_id"] for op in ops[4:]] == [
        views.capture.exchanges[i].id for i in [1, 1, 3, 1, 1]]
    assert cast(Row, ops[5]["binding"])["url_encoding"] == "unreserved_v1"
    assert _accepted(ops, views)["var_number"]["value"] == 7


def _assert_defaults(ops: list[Row], views: SourceViews) -> None:
    entity = views.capture.exchanges[0].id
    assert ops[0]["variable"] == {
        "id": "var_id", "name": "id", "purpose": "id", "sensitive": True,
        "value_type": "string", "scope": "iteration", "reset": "iteration_start",
        "initialize": {"event": "after_response", "exchange_id": entity},
        "source": {"kind": "extracted", "extractor_id": "ext_id"},
    }
    assert ops[1]["extractor"] == {
        "id": "ext_id", "exchange_id": entity, "area": "response_body",
        "selector": {"dialect": "json_path_subset_v1", "expression": "$.id"},
        "cardinality": "exactly_one", "allow_empty": False, "on_failure": "mark_error_and_continue",
    }
    number = cast(Row, ops[2]["variable"])
    assert number["purpose"] == "Row ID" and number["sensitive"] is False


def test_header_boundary_first_and_unmodified_chain() -> None:
    views = _views()
    selector: Row = {"dialect": "query_token_v1", "key": "token", "variable_id": "var_url"}
    ops = compile_variables([
        {"name": "url", "from": {"exchange": 0, "header": "Location"}},
        {"name": "part", "from": {"exchange": 0, "boundary": {"left": "<i>", "right": "</i>"}}},
        {"name": "token", "from": {"exchange": 0, "selector": selector}, "to": [_QUERY]},
    ], views)
    for index in (1, 3):
        lowered = jmeter_text_extractor.lower(cast(Row, ops[index]["extractor"]), "string")
        assert lowered and lowered.match_number == 1
    selector["variable_id"] = "mutated_after_compile"
    checks = _accepted(ops, views)
    assert checks["var_url"]["value"] == "/a?token=abc"
    assert checks["var_part"]["value"] == checks["var_token"]["value"] == "abc"


def test_full_selector_occurrence_and_random_pool() -> None:
    views = _views()
    ops = compile_variables([
        {"name": "second", "from": {"exchange": 0, "cardinality": "occurrence", "occurrence": 2,
         "allow_empty": True, "selector": {"dialect": "name_v1", "name": "Location"}}},
        {"name": "candidate", "from": {"exchange": 0, "cardinality": "random_one",
         "selector": {"dialect": "json_path_candidates_v1", "expression": "$.items[*].id"}}},
    ], views)
    assert cast(Row, ops[3]["extractor"])["cardinality"] == "random_one"
    checks = _accepted(ops, views)
    assert checks["var_second"]["value"] == "/b?token=def"
    assert checks["var_candidate"]["match_count"] == 2
    assert checks["var_candidate"]["value_selected"] is False


def test_explicit_all_concat_preserves_native_failure_contract() -> None:
    views = _views()
    ops = compile_variables([{"name": "ids_ALL", "from": {
        "exchange": 0, "cardinality": "all_concat",
        "selector": {"dialect": "json_path_candidates_v1", "expression": "$.items[*].id"},
    }}], views)
    assert cast(Row, ops[1]["extractor"])["on_failure"] == "native_concat"
    assert _accepted(ops, views)["var_ids_ALL"]["match_count"] == 2


def test_response_conflict_is_never_auto_selected() -> None:
    entry = _entry(None)
    cast(Row, entry["response"])["headers"] = [{"name": "Content-Type", "value": "image/png"}]
    capture = HarImporter().parse(json.dumps({"log": {"entries": [entry]}}).encode())
    plan: JSONValue = [{"name": "id", "from": _PATH}]
    with pytest.raises(Har2LoadError) as error:
        compile_variables(plan, SourceViews(capture, []))
    assert error.value.code == "BINDING_REPRESENTATION_CONFLICT"
    views = SourceViews(capture, [{"exchange_id": capture.exchanges[0].id,
                                   "location": "/response/content/mimeType",
                                   "representation": "mimeType", "change_id": "selected"}])
    assert len(compile_variables(plan, views)) == 2


def test_expanded_binding_limit_is_global() -> None:
    entries = [_entry(None)] * (MAX_BINDINGS + 1)
    views = SourceViews(HarImporter().parse(json.dumps({"log": {"entries": entries}}).encode()), [])
    indices: list[JSONValue] = list(range(1, MAX_BINDINGS + 1))
    spec: Row = {"name": "id", "from": _PATH, "to": [{**_QUERY, "exchange": indices}]}
    assert len(compile_variables([spec], views)) == MAX_BINDINGS + 2
    with pytest.raises(Har2LoadError):
        compile_variables([spec, {"name": "another", "from": _PATH, "to": [
            {"exchange": 1, "area": "request_header", "index": 0}]}], views)


def test_explicit_copy_only_and_repeated_values(capsys: pytest.CaptureFixture[str]) -> None:
    views = _views()
    ops = compile_variables([
        {"name": "account", "from": _COPY,
         "to": [{"exchange": [2, 3], "area": "request_form", "index": 1}]},
        {"name": "explicit", "from": {"input": "KEY", "initial_value": "  %20 +  "}},
    ], views)
    assert len(ops) == 4
    variable = cast(Row, ops[0]["variable"])
    assert variable["initialize"] == {"event": "iteration_start"}
    assert variable["source"] == {"kind": "external", "key": "LOGIN_ACCOUNT",
                                  "allow_empty": False, "initial_value": "private+field %20"}
    assert cast(Row, cast(Row, ops[1]["variable"])["source"])["initial_value"] == "  %20 +  "
    assert not _accepted(ops, views)
    assert capsys.readouterr() == ("", "")


def test_copy_honors_selected_form_representation_without_implicit_binding() -> None:
    plan: JSONValue = [{"name": "account", "from": _COPY}]
    with pytest.raises(Har2LoadError) as error:
        compile_variables(plan, _views(conflict=True))
    assert error.value.code == "BINDING_REPRESENTATION_CONFLICT"
    for choice, expected in (("params", "other%20+"), ("text", "private+field %20")):
        (operation,) = compile_variables(plan, _views(conflict=True, choice=choice))
        assert cast(Row, cast(Row, operation["variable"])["source"])["initial_value"] == expected


def test_copy_mismatch_is_value_free(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(Har2LoadError) as error:
        compile_variables([{"name": "account", "from": _COPY, "to": [
            {"exchange": 2, "area": "request_form", "index": 1},
            {"exchange": 3, "area": "request_form", "index": 0}]}], _views())
    assert "private" not in str(error.value) and "different" not in str(error.value)
    assert capsys.readouterr() == ("", "")


def test_binding_identity_is_only_the_destination() -> None:
    views = _views()
    targets: list[JSONValue] = [_QUERY, {"exchange": 1, "area": "request_path", "index": 1}]
    left = compile_variables([{"name": "one", "from": _PATH, "to": targets}], views)
    right = compile_variables([{"name": "two", "from": _PATH, "to": [
        targets[1], {**_QUERY, "url_encoding": "unreserved_v1"}]}], views)
    ids = [cast(Row, op["binding"])["id"] for op in left[2:]]
    assert ids[0] != ids[1]
    assert ids == [cast(Row, op["binding"])["id"] for op in reversed(right[2:])]


@pytest.mark.parametrize("plan", [
    None, {}, [None], [{}], [{"name": "missing"}], [{"from": _PATH}],
    [{"name": "a", "from": _PATH}] * (MAX_VARIABLES + 1),
    [{"name": "a", "from": _PATH}, {"name": "a", "from": _COPY}],
    [{"name": "a", "from": _COPY},
     {"name": "b", "from": {"input": "LOGIN_ACCOUNT", "initial_value": "other"}}],
    [{"name": "a", "from": _PATH, "to": [_QUERY]}, {"name": "b", "from": _PATH, "to": [_QUERY]}],
])
def test_invalid_or_duplicate_plans(plan: JSONValue) -> None:
    with pytest.raises(Har2LoadError):
        compile_variables(plan, _views())


@pytest.mark.parametrize("patch", [
    {"name": "bad-id"}, {"name": "n" * 61}, {"type": []}, {"sensitive": 1},
    {"scope": "iteration"}, {"purpose": " "}, {"to": None}, {"to": _QUERY},
])
def test_invalid_variable(patch: Row) -> None:
    with pytest.raises(Har2LoadError):
        compile_variables([{"name": "id", "from": _PATH, **patch}], _views())


@pytest.mark.parametrize("origin", [
    None, {}, {**_PATH, "header": "Location"}, {**_PATH, "allow_empty": True},
    {**_PATH, "exchange": False}, {**_PATH, "exchange": [0]}, {**_PATH, "exchange": 4},
    {**_PATH, "json_path": "$..invalid"}, {"exchange": 0, "header": "X\nInvalid"},
    {"exchange": 0, "boundary": {"left": "x", "right": "y", "dialect": "boundary_v1"}},
    {"exchange": 0, "selector": {"dialect": "unsupported"}},
    {"exchange": 0, "selector": {"dialect": "name_v1", "name": "Location"}, "occurrence": 2},
    {"input": "KEY"}, {"input": "KEY", "initial_value": None}, {**_COPY, "initial_value": "x"},
    {"input": "KEY", "initial_value": "é" * MAX_NATIVE_INPUT_BYTES},
    {"input": "KEY", "initial_value": "a\0b"}, {"input": "bad key", "initial_value": "x"},
    {**_COPY, "copy_form": {"exchange": 2, "index": True}},
    {**_COPY, "copy_form": {"exchange": 1, "index": 0}},
    {**_COPY, "copy_form": {"exchange": 2, "index": 2}},
    {"input": "KEY", "copy_form": {"exchange": 2, "index": 1, "name": "a"}},
])
def test_invalid_source(origin: JSONValue) -> None:
    with pytest.raises(Har2LoadError):
        compile_variables([{"name": "id", "from": origin}], _views())


@pytest.mark.parametrize("exchange", [
    None, 0, True, 1.0, -1, 4, "*", [], [1, 1], [1, False], [[1]], [1] * (MAX_BINDINGS + 1),
])
def test_invalid_consumer_selection(exchange: JSONValue) -> None:
    with pytest.raises(Har2LoadError):
        compile_variables([{"name": "id", "from": _PATH,
                            "to": [{**_QUERY, "exchange": exchange}]}], _views())


@pytest.mark.parametrize("target", [
    None, {}, {**_QUERY, "index": True}, {**_QUERY, "index": 1}, {**_QUERY, "extra": False},
    {**_QUERY, "url_encoding": "raw"}, {**_QUERY, "area": "request_header",
                                        "url_encoding": "unreserved_v1"},
    {"exchange": 1, "pointer": "/missing"}, {"exchange": 1, "pointer": "/bad~"},
    {"exchange": 1, "pointer": "/nested", "inner_pointer": "/0/id"},
])
def test_invalid_destination(target: JSONValue) -> None:
    with pytest.raises(Har2LoadError):
        compile_variables([{"name": "id", "from": _PATH, "to": [target]}], _views())
