"""Explicit request JSON string bindings, using in-memory synthetic captures only."""

import json
from copy import deepcopy
from typing import Any

import pytest

from har2load import binding_audit, binding_locations
from har2load.application import Application
from har2load.binding_locations import BindingLocations, SourceViews
from har2load.bulk_scan import scan_exchange
from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.grouping import StepGrouper
from har2load.importer import HarImporter
from har2load.materialization import RequestMaterializer
from har2load.parameters import MAX_LOCATION_LENGTH, ParameterModel
from har2load.scenario import ScenarioEditor
from har2load.values import MAX_JSON_DEPTH, MAX_TEXT_BYTES
from tests.test_parameter_application import declarations

type _Row = dict[str, Any]
type _Case = tuple[Capture, Grouping, _Row]
_OUTER = {"area": "request_json", "pointer": "/value"}


def _case(text: str) -> _Case:
    request = {"method": "POST", "url": "https://example.invalid/"}
    entries = [
        {"request": {**request, "method": "GET"}, "response": {"status": 200, "content": {
            "mimeType": "application/json", "text": '{"id":7}'}}},
        {"request": {**request, "postData": {"mimeType": "application/json", "text": text}},
         "response": {"status": 200}},
    ]
    capture = HarImporter().parse(json.dumps({"log": {"entries": entries}}).encode())
    grouping = StepGrouper().group(capture)
    return capture, grouping, ScenarioEditor().initial(capture, grouping)


def _bind(case: _Case, location: _Row, value: JSONValue = 9, kind: str = "integer") -> None:
    source, _, model = case
    params = model["parameters"]
    binding, variable, _ = declarations(*(item.id for item in source.exchanges))
    suffix = str(len(params["bindings"]))
    variable["variable"].update(id="v" + suffix, name="value" + suffix, value_type=kind,
                                source={"kind": "literal", "value": value})
    binding["binding"].update(id="b" + suffix, variable_id="v" + suffix, location=location)
    for operation in (variable, binding):
        ParameterModel.apply_operation(params, operation, "synthetic")


@pytest.mark.parametrize("inner", [
    None, False, 1, [], "id", "/~2", "/" + "x" * MAX_LOCATION_LENGTH,
])
def test_inner_pointer_has_independent_schema_diagnostic(inner: JSONValue) -> None:
    op = declarations("a", "b")[0]
    op["binding"]["location"]["inner_pointer"] = inner
    with pytest.raises(Har2LoadError) as error:
        ParameterModel.validate_operation(op)
    assert error.value.location == "/binding/location/inner_pointer"


@pytest.mark.parametrize("location", [
    {"area": "request_json", "inner_pointer": "/id"},
    {"area": "request_query", "index": 0, "inner_pointer": "/id"},
    {**_OUTER, "inner_pointer": "/id", "decode_string": True},
])
def test_inner_pointer_needs_exact_json_location(location: _Row) -> None:
    op = declarations("a", "b")[0]
    op["binding"]["location"] = location
    with pytest.raises(Har2LoadError) as error:
        ParameterModel.validate_operation(op)
    assert error.value.code == "PARAMETER_INVALID"


@pytest.mark.parametrize(("outer", "inner", "code", "field"), [
    ({"id": 7}, "/id", "BINDING_TARGET_INVALID", "pointer"),
    ('{"id":7,"id":8}', "/id", "BINDING_TARGET_INVALID", "inner_pointer"),
    ('{"id":7,"other":NaN}', "/id", "BINDING_TARGET_INVALID", "inner_pointer"),
    ('{"id":7} extra', "/id", "BINDING_TARGET_INVALID", "inner_pointer"),
    ('{"id":7}', "/PRIVATE", "BINDING_TARGET_INVALID", "inner_pointer"),
    (json.dumps('{"id":7}'), "/id", "BINDING_TARGET_INVALID", "inner_pointer"),
    ('{"id":true}', "/id", "BINDING_TYPE_MISMATCH", "inner_pointer"),
    ('{"id":[]}', "/id", "BINDING_TYPE_MISMATCH", "inner_pointer"),
    ("[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1), "",
     "BINDING_VIEW_LIMIT", "inner_pointer"),
])
def test_invalid_recorded_target(outer: JSONValue, inner: str, code: str, field: str) -> None:
    case = _case(json.dumps({"value": outer}))
    _bind(case, {**_OUTER, "inner_pointer": inner})
    source, grouping, model = case
    with pytest.raises(Har2LoadError) as error:
        ScenarioEditor().validate(model, source, grouping)
    assert error.value.code == code
    assert error.value.location == "/parameters/bindings/0/location/" + field
    assert "PRIVATE" not in str(error.value)


@pytest.mark.parametrize("other", [_OUTER, {**_OUTER, "inner_pointer": "/0/id"},
                                    {**_OUTER, "inner_pointer": "/0"},
                                    {**_OUTER, "inner_pointer": ""}])
def test_overlap_at_either_level(other: _Row) -> None:
    case = _case(json.dumps({"value": '[{"id":7}]'}))
    _bind(case, {**_OUTER, "inner_pointer": "/0/id"})
    _bind(case, other, "whole", "string")
    source, _, model = case
    with pytest.raises(Har2LoadError) as error:
        BindingLocations().validate(model["parameters"], source, [])
    assert error.value.code == "BINDING_OVERLAP"


def test_mixed_siblings_change_only_addressed_escaped_tokens() -> None:
    text = (r' { "value":"[ { \"keep\":\"\ud83d\ude00\/\u0061\", \"id\":7, '
            r'\"a/b~\": \"old\", \"id2\":1.20e-3 } ]", "other":"7", "plain":7 } ')
    case = _case(text)
    _bind(case, {**_OUTER, "inner_pointer": "/0/a~1b~0"}, 'é"\\\n', "string")
    _bind(case, {**_OUTER, "inner_pointer": "/0/id"})
    _bind(case, {**_OUTER, "pointer": "/other", "inner_pointer": ""}, 8)
    _bind(case, {**_OUTER, "pointer": "/plain"}, 6)
    before = case[0].raw_bytes, deepcopy(case[2])
    plan = RequestMaterializer().build(*case)
    assert not plan.diagnostics
    expected = (r' { "value":"[ { \"keep\":\"\ud83d\ude00\/\u0061\", \"id\":9, '
                r'\"a/b~\": \"é\\\"\\\\\\n\", \"id2\":1.20e-3 } ]", "other":"8", "plain":6 } ')
    assert plan.requests[-1].body == expected.encode()
    assert (case[0].raw_bytes, case[2]) == before


def test_root_string_allows_distinct_siblings_with_common_key_prefix() -> None:
    case = _case(json.dumps('{"id":true,"id2":null,"noDecode":"invalid JSON"}'))
    _bind(case, {"area": "request_json", "pointer": "", "inner_pointer": "/id"}, False, "boolean")
    _bind(case, {"area": "request_json", "pointer": "", "inner_pointer": "/id2"}, None, "null")
    plan = RequestMaterializer().build(*case)
    assert not plan.diagnostics
    expected = json.dumps('{"id":false,"id2":null,"noDecode":"invalid JSON"}')
    assert plan.requests[-1].body == expected.encode()


def test_escaped_output_spends_outer_byte_budget() -> None:
    slots = 3
    case = _case(json.dumps([json.dumps([""] * slots)]))
    count = MAX_TEXT_BYTES // (slots * len(r"\\u0000")) + 1
    for index in range(slots):
        _bind(case, {**_OUTER, "pointer": "/0", "inner_pointer": f"/{index}"},
              "\x00" * count, "string")
    plan = RequestMaterializer().build(*case)
    assert [diagnostic.code for diagnostic in plan.diagnostics] == ["GENERATION_LIMIT"]


def test_recorded_audit_compares_inner_scalars_without_disclosing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inner = '{"PRIVATE":7.000,"different":7.0000000000000000001}'
    source, grouping, model = _case(json.dumps({"value": inner}))
    binding, variable, extractor = declarations(*(item.id for item in source.exchanges))
    variable["variable"]["value_type"] = "number"
    for operation in (variable, extractor):
        ParameterModel.apply_operation(model["parameters"], operation, "synthetic")
    for index, key in enumerate(("/PRIVATE", "/different")):
        binding["binding"].update(id=f"bind{index}", location={**_OUTER, "inner_pointer": key})
        ParameterModel.apply_operation(model["parameters"], binding, "synthetic")
    calls: list[str] = []
    parse = binding_locations.parse_json_text
    monkeypatch.setattr(binding_locations, "parse_json_text", lambda t: calls.append(t) or parse(t))
    ScenarioEditor().validate(model, source, grouping)
    rows = binding_audit._rows(Application(), model, source)
    assert [row["status"] for row in rows] == ["equal", "different"]
    assert "PRIVATE" not in json.dumps(rows)
    assert calls.count(inner) == 2  # Once per validation and once per audit, not per sibling.


def test_bulk_scan_does_not_discover_inner_locations() -> None:
    source, _, _ = _case(json.dumps({"value": '{"id":7}'}))
    rows = scan_exchange(SourceViews(source, []), source.exchanges[-1].id, "7", "integer")
    assert rows == [(_OUTER, "partial_value")]
