"""Synthetic structural checks; no JMeter, live requests or authored source execution."""

import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load import jmeter_environment as environment
from har2load import jmeter_json_extractor as native
from har2load import jmeter_native_fields as fields
from har2load import jmeter_native_runtime as exports
from har2load.domain import JSONValue
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_types import (
    MAX_RUNTIME_FIELD_BYTES,
    MAX_RUNTIME_VALUE_BYTES,
    RuntimePlan,
    RuntimeRequest,
    RuntimeSlot,
    RuntimeTemplate,
)

_HEADER = {"dialect": "name_v1", "name": "X-Id"}
_BOUNDARY = {"dialect": "boundary_v1", "left": "<id>", "right": "</id>"}
_ORIGIN = "https://example.invalid"
_FORM = (("Content-Type", "application/x-www-form-urlencoded"),)


def variable(source: dict[str, JSONValue]) -> dict[str, JSONValue]:
    return {"id": "v1", "name": "token", "value_type": "string", "scope": "iteration",
            "reset": "iteration_start", "initialize": {"event": "iteration_start"},
            "source": source}


def _plan() -> RequestPlan:
    headers = (("Content-Type", "application/json"),)
    first = NativeRequest("r1", "g1", "GET", _ORIGIN + "/first")
    second = NativeRequest("r2", "g1", "POST", _ORIGIN + "/use", headers, b'{"id":"sample"}')
    return RequestPlan((first, second), (NativeGroup("g1", "Example", ("r1", "r2")),))


def _runtime() -> RuntimePlan:
    first, second = _plan().requests
    head = tuple((k, RuntimeTemplate((v,))) for k, v in second.headers)
    requests = (RuntimeRequest(first.id, RuntimeTemplate((first.url,)), (), None),
                RuntimeRequest(second.id, RuntimeTemplate((second.url,)), head, RuntimeTemplate(
                    ('{"id":', RuntimeSlot("b1", "v1", "json"), "}"))))
    var = variable({"kind": "extracted", "extractor_id": "e1"})
    var["initialize"] = {"event": "after_response", "exchange_id": first.id}
    row: dict[str, JSONValue] = {"id": "e1", "exchange_id": first.id,
                                "on_failure": "mark_error_and_continue"}
    return RuntimePlan((var,), (row,), requests)


def _tree(plan: RequestPlan) -> tuple[ET.Element, list[dict[str, JSONValue]]]:
    return jmeter._document(plan, legacy_sampler_labels=False, include_query=False,
                            argument_mode="raw")


def prop(node: ET.Element, name: str) -> str:
    value = node.findtext(f"stringProp[@name='{name}']")
    assert value is not None
    return value


def _text_model(selector: dict[str, str], occurrence: int = 1, /, **overrides: JSONValue
                ) -> RuntimePlan:
    model = _runtime()
    area = "response_headers" if selector == _HEADER else "response_body"
    row: dict[str, JSONValue] = {**model.extractors[0], "selector": dict(selector), "area": area,
                                "cardinality": "occurrence", "occurrence": occurrence,
                                "allow_empty": True, **overrides}
    return replace(model, extractors=(row,))


def _attached(model: RuntimePlan) -> tuple[ET.Element, native.Candidate]:
    root, maps = _tree(replace(_plan(), runtime=model))
    selected = native.select(model)
    chosen, = selected
    native.attach(root, model, selected, maps)
    locators = [r["locator"] for r in maps if r["kind"] == "extractor"]
    assert locators[0]["extraction_policy"] == chosen.extraction_policy
    return root, chosen


def test_body_boundary_and_opaque_declaration_can_coexist_without_generated_logic() -> None:
    model = replace(_text_model(_BOUNDARY), blocks=({"target": "jmeter"},))
    tree, chosen = _attached(model)
    assert chosen.component_type == "BoundaryExtractor"
    node, = tree.iter(chosen.component_type)
    assert [prop(node, "BoundaryExtractor." + key) for key in
            ("useHeaders", "lboundary", "rboundary", "refname", "match_number", "default")] == [
                "false", "<id>", "</id>", "token", "1", "ERROR_token"]
    assert node.find("*[@name='Sample.scope']") is None
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())


def test_header_uses_physical_line_names_and_counts_empty_duplicates() -> None:
    tree, chosen = _attached(_text_model(_HEADER, 2))
    assert chosen.component_type == "RegexExtractor"
    node, = tree.iter(chosen.component_type)
    assert [prop(node, "RegexExtractor." + key) for key in
            ("useHeaders", "template", "refname", "match_number", "default")] == [
                "true", "$1$", "token", "2", "ERROR_token"]
    # Check the emitted expression structurally against LF/CRLF and a final unterminated line.
    block = "HTTP/1.1 200 OK\r\nX-Id: \t\r\nOther: X-Id: not a field\nx-iD:  a,\tb \t"
    pattern = prop(node, "RegexExtractor.regex")
    assert pattern.startswith("(?im)^X-Id:")
    assert re.findall(pattern, block) == ["", "a,\tb"]


def test_body_boundary_preserves_printable_unicode_in_xml() -> None:
    selector = {**_BOUNDARY, "left": "<café>「", "right": "」</café>"}
    tree, chosen = _attached(_text_model(selector))
    node, = ET.fromstring(ET.tostring(tree)).iter(chosen.component_type)
    assert prop(node, "BoundaryExtractor.lboundary") == selector["left"]
    assert prop(node, "BoundaryExtractor.rboundary") == selector["right"]


@pytest.mark.parametrize("selector", [_HEADER, _BOUNDARY])
def test_native_text_extractor_export_reaches_visible_json_token(selector: dict[str, str]) -> None:
    model = _text_model(selector)
    tree, maps = _tree(replace(_plan(), runtime=model))
    selection = native.select(model, excluded_ids=frozenset())
    native.attach(tree, model, selection, maps)
    environment.lower(tree, replace(_plan(), runtime=model), {}, None, "auto", maps)
    assert '{"id":"${token}"}' in [n.text for n in tree.iter("stringProp")]
    assert not any(n.tag.startswith("JSR223") for n in tree.iter())
    assert native.select(model, excluded_ids=frozenset({"v1"})) == ()


def test_numeric_json_failure_marker_never_leaks_into_a_raw_consumer() -> None:
    model = _runtime()
    first, second = model.requests
    both = RuntimeTemplate((RuntimeSlot("json", "v1", "json"), RuntimeSlot("raw", "v1", "text")))
    row: dict[str, JSONValue] = {**model.extractors[0], "area": "response_body",
                                "selector": {"dialect": "json_path_subset_v1", "expression": "$.x"},
                                "cardinality": "exactly_one", "allow_empty": False}
    model = replace(model, requests=(first, replace(second, body=both)), extractors=(row,),
                    variables=({**model.variables[0], "value_type": "integer"},))
    assert native.select(model) == ()


@pytest.mark.parametrize("kind", ["string", "number", "integer"])
def test_direct_json_substitution_budget_counts_only_native_text_and_quotes(kind: str) -> None:
    model = _text_model(_BOUNDARY)
    model = replace(model, variables=({**model.variables[0], "value_type": kind},))
    slot = RuntimeSlot("b", "v1", "json")
    bounds = fields.FieldBounds(model)
    assert bounds.size(slot) == MAX_RUNTIME_VALUE_BYTES + len('""')
    names, direct = {"v1": "token"}, exports.json_exports(model)
    visible = '"${token}"' if kind == "string" else "${token}"
    three = RuntimeTemplate(("[", slot, ",", slot, ",", slot, "]"))
    assert fields.template(three, names, bounds=bounds, direct_json=direct) == (
        "[" + ",".join([visible] * 3) + "]")
    padding = " " * (MAX_RUNTIME_FIELD_BYTES - bounds.size(slot))
    assert fields.template(RuntimeTemplate((slot, padding)), names, bounds=bounds,
                           direct_json=direct) == visible + padding
    with pytest.raises(environment.EnvironmentRejected, match="JMETER_RUNTIME_VALUE_LIMIT"):
        fields.template(RuntimeTemplate((slot, padding + " ")), names, bounds=bounds,
                        direct_json=direct)


@pytest.mark.parametrize(("selector", "changes"), [
    (_BOUNDARY, {"occurrence": 2}), (_BOUNDARY, {"allow_empty": False}),
    (_BOUNDARY, {"cardinality": "exactly_one"}), (_HEADER, {"allow_empty": False}),
    (_HEADER, {"cardinality": "exactly_one"}), (_HEADER, {"occurrence": 1001}),
    (_HEADER, {"selector": {"dialect": "name_v1", "name": "X.*"}}),
    (_BOUNDARY, {"selector": {**_BOUNDARY, "left": "${input}"}}),
    (_BOUNDARY, {"selector": {**_BOUNDARY, "right": "\x00"}}),
    (_BOUNDARY, {"selector": {**_BOUNDARY, "right": "「${input}」"}}),
    (_BOUNDARY, {"selector": {**_BOUNDARY, "left": "café\\n"}}),
    (_BOUNDARY, {"selector": {**_BOUNDARY, "left": "café\u202e"}}),
])
def test_unsupported_text_declarations_never_substitute_first_or_skip_empty(
    selector: dict[str, str], changes: dict[str, JSONValue],
) -> None:
    model = _text_model(selector, **changes)
    assert native.select(model) == ()


@pytest.mark.parametrize("key", ["token_g", "token_g0", "token_g1", "token_matchNr", "token_2"])
def test_header_native_family_cannot_overwrite_external_or_authored_names(key: str) -> None:
    model = _text_model(_HEADER)
    for source, name in (({"kind": "external", "key": key}, "another"),
                         ({"kind": "agent_code", "behavior_id": "code"}, key)):
        other = {**variable(source), "id": "v2", "name": name}
        full = replace(model, variables=(*model.variables, other))
        assert native.select(full) == ()


@pytest.mark.parametrize(("source", "expected"), [
    ({"kind": "external", "key": "publicKey", "initial_value": "example",
      "allow_empty": True}, "${publicKey}"),
    ({"kind": "agent_code", "behavior_id": "code"}, "${token}"),
])
def test_raw_body_uses_only_visible_native_name(source: dict[str, JSONValue],
                                               expected: str) -> None:
    model = _runtime()
    producer, consumer = model.requests
    slot = RuntimeSlot("b1", "v1", "text")
    model = replace(model, variables=(variable(source),), extractors=(),
                    requests=(producer, replace(consumer, body=RuntimeTemplate(("id:", slot)))))
    plan = replace(_plan(), runtime=model)
    tree, maps = _tree(plan)
    environment.lower(tree, plan, {}, None, "auto", maps)
    assert "id:" + expected in [n.text for n in tree.iter("stringProp")]
    assert b"H2L_field_" not in ET.tostring(tree)
    assert not exports.json_exports(model)


def test_external_read_key_cannot_reference_an_authored_output_or_reserved_key() -> None:
    model = _runtime()
    authored = variable({"kind": "agent_code", "behavior_id": "code"})
    external = {**variable({"kind": "external", "key": "token"}), "id": "v2", "name": "another"}
    with pytest.raises(RuntimeRejected, match="JMETER_ENVIRONMENT_NAME_COLLISION"):
        exports.binding_names(replace(model, variables=(authored, external)))
    with pytest.raises(RuntimeRejected, match="JMETER_NATIVE_NAME_RESERVED"):
        exports.binding_names(replace(model, variables=({**authored, "name": "__time"},)))


def test_alias_and_eponymous_external_input_can_read_the_same_udv() -> None:
    first = variable({"kind": "external", "key": "token"})
    alias = {**first, "id": "v2", "name": "another"}
    model = replace(_runtime(), variables=(first, alias))
    assert exports.binding_names(model, frozenset({"token", "another"})) == {
        "v1": "token", "v2": "token"}


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_form_references_require_an_actual_native_parameters_row(method: str) -> None:
    value = RuntimeSlot("b", "v1", "form")
    get = method == "GET"
    req = replace(_plan().requests[0], method=method, url=_ORIGIN + ("/?id=old" if get else "/"),
                  headers=_FORM, body=None if get else b"id=old")
    url = RuntimeTemplate(("/?id=", value)) if get else RuntimeTemplate(("/",))
    body = None if get else RuntimeTemplate(("id=", value))
    relative = RuntimeRequest(req.id, url, (), body)
    node, names = ET.Element("HTTPSamplerProxy"), {"v1": "Token"}
    assert fields.render(node, req, relative, names, "auto") == "editable"
    assert node.findtext(".//stringProp[@name='Argument.value']") == "${Token}"
    assert node.findtext(".//boolProp[@name='HTTPArgument.always_encode']") == "true"
    with pytest.raises(environment.EnvironmentRejected, match=exports.ENCODING_UNSUPPORTED):
        fields.render(node, req, relative, names, "raw")


@pytest.mark.parametrize("encoding", ["json", "form", "header", "path"])
def test_no_fictional_encoder_or_derived_variable(encoding: str) -> None:
    slot = RuntimeSlot("b", "v1", encoding)
    with pytest.raises(environment.EnvironmentRejected, match=exports.ENCODING_UNSUPPORTED):
        fields.template(RuntimeTemplate((slot,)), {"v1": "token"})
