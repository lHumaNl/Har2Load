"""Compile explicit author-plan variables into private, ordinary parameter upserts.

The caller supplies the simulated representation choices and validates the final
merged scenario. In particular, a selector may refer to a pre-existing variable.
"""

from copy import deepcopy
from hashlib import sha256
from typing import cast

from har2load import jmeter_text_extractor
from har2load.binding_locations import BindingLocations, JsonTargets, SourceViews
from har2load.domain import Har2LoadError, JSONValue
from har2load.extraction import ALL_CONCAT, MAX_MATCHES
from har2load.parameters import (
    _IDENTIFIER,
    MAX_BINDINGS,
    MAX_VARIABLES,
    ParameterModel,
    _location,
    _native_inputs,
)
from har2load.serialization import canonical_bytes
from har2load.values import MAX_TEXT_BYTES

type _Row = dict[str, JSONValue]
_VARIABLE_FIELDS = {"name", "from", "to", "type", "purpose", "sensitive"}
_SELECTOR_FIELDS = {"exchange", "selector", "cardinality", "occurrence", "allow_empty"}
_DIGEST_LENGTH = 48


def _invalid(message: str) -> Har2LoadError:
    return Har2LoadError("AUTHOR_PLAN_INVALID", message, 3)


def _object(value: JSONValue) -> _Row:
    if not isinstance(value, dict):
        raise _invalid("Expected an object in the variable plan.")
    return value


def _array(value: JSONValue, limit: int) -> list[JSONValue]:
    if not isinstance(value, list) or len(value) > limit:
        raise _invalid("Expected an array within the variable or binding limit.")
    return value


def _exchange(index: JSONValue, views: SourceViews) -> str:
    entries = views.capture.exchanges
    if type(index) is not int or not 0 <= index < len(entries) or entries[index].index != index:
        raise _invalid("Expected an exact zero-based HAR exchange index.")
    return entries[index].id


def _upsert(kind: str, record: _Row) -> _Row:
    operation: _Row = {"op": "upsert_" + kind, kind: record}
    if not ParameterModel.validate_operation(operation):
        raise _invalid("Unsupported variable plan operation.")
    return operation


def _form_value(views: SourceViews, entity: str, index: JSONValue) -> str:
    # Use the same media, selected representation and single decoding as a binding.
    location: _Row = {"area": "request_form", "index": index}
    value = BindingLocations()._target(location, JsonTargets(views, entity))
    if not isinstance(value, str) or not value:
        raise _invalid("Expected a nonempty selected form input.")
    return value


def _external(origin: _Row, views: SourceViews) -> _Row:
    if origin.keys() == {"input", "copy_form"}:
        field = _object(origin["copy_form"])
        if field.keys() != {"exchange", "index"}:
            raise _invalid("Expected an exact form exchange and index.")
        initial = _form_value(views, _exchange(field["exchange"], views), field["index"])
    elif origin.keys() == {"input", "initial_value"} and isinstance(origin["initial_value"], str):
        initial = origin["initial_value"]
    else:
        raise _invalid("Specify exactly one explicit input string or form source.")
    return {"kind": "external", "key": origin["input"], "initial_value": initial,
            "allow_empty": initial == ""}


def _selector(origin: _Row) -> _Row:
    if origin.keys() == {"exchange", "json_path"}:
        return {"dialect": "json_path_subset_v1", "expression": origin["json_path"]}
    if origin.keys() == {"exchange", "header"}:
        return {"dialect": "name_v1", "name": origin["header"]}
    if origin.keys() == {"exchange", "boundary"}:
        bounds = _object(origin["boundary"])
        if bounds.keys() == {"left", "right"}:
            return {"dialect": "boundary_v1", **bounds}
    if {"exchange", "selector"} <= origin.keys() <= _SELECTOR_FIELDS:
        return _object(origin["selector"])
    raise _invalid("Expected a single response selector and its supported fields.")


def _extractor(name: str, origin: _Row, views: SourceViews) -> _Row:
    selector = _selector(origin)
    entity = _exchange(origin["exchange"], views)
    first = "header" in origin or "boundary" in origin
    cardinality = origin.get("cardinality", "occurrence" if first else "exactly_one")
    area = "response_headers" if selector.get("dialect") == "name_v1" else "response_body"
    record: _Row = {
        "id": "ext_" + name, "exchange_id": entity, "area": area, "selector": selector,
        "cardinality": cardinality, "allow_empty": origin.get("allow_empty", first),
        "on_failure": "native_concat" if cardinality == ALL_CONCAT else "mark_error_and_continue",
    }
    if first or "occurrence" in origin:
        number = origin.get("occurrence", 1)
        if type(number) is not int or not 1 <= number <= MAX_MATCHES:
            raise _invalid("Expected a bounded one-based occurrence.")
        record["occurrence"] = number
    return record


def _response(variable: _Row, origin: _Row, views: SourceViews) -> _Row:
    record = _extractor(cast(str, variable["name"]), origin, views)
    operation = _upsert("extractor", record)
    if "header" in origin or "boundary" in origin:
        if jmeter_text_extractor.lower(record, cast(str, variable["value_type"])) is None:
            raise _invalid("Expected a supported native first-occurrence string selector.")
    selector = _object(record["selector"])
    entity = cast(str, record["exchange_id"])
    if record["area"] == "response_body" and "variable_id" not in selector:
        views.body(entity, "response")  # Never choose between conflicting representations.
    record["selector"] = deepcopy(selector)
    variable["source"] = {"kind": "extracted", "extractor_id": record["id"]}
    variable["initialize"] = {"event": "after_response", "exchange_id": entity}
    return operation


def _name(spec: _Row, seen: set[str]) -> str:
    name = spec.get("name")
    if not spec.keys() <= _VARIABLE_FIELDS or not isinstance(name, str) or not (
            _IDENTIFIER.fullmatch(name) and _IDENTIFIER.fullmatch("var_" + name)):
        raise _invalid("Expected supported variable fields and a bounded identifier.")
    if name in seen:
        raise _invalid("Variable names must be unique.")
    seen.add(name)
    return name


def _declaration(spec: _Row, views: SourceViews, seen: set[str]) -> list[_Row]:
    name = _name(spec, seen)
    origin = _object(spec.get("from"))
    variable: _Row = {
        "id": "var_" + name, "name": name, "value_type": spec.get("type", "string"),
        "purpose": spec.get("purpose", name), "sensitive": spec.get("sensitive", True),
        "scope": "iteration", "reset": "iteration_start",
    }
    if "input" in origin:
        variable["source"] = _external(origin, views)
        variable["initialize"] = {"event": "iteration_start"}
        return [_upsert("variable", variable)]
    extractor = _response(variable, origin, views)
    return [_upsert("variable", variable), extractor]


def _destination(target: _Row) -> _Row:
    location = {key: value for key, value in target.items() if key not in (
        "exchange", "url_encoding")}
    if "pointer" in location:
        location.setdefault("area", "request_json")
    _location(location)
    if any(type(n) is int and n > MAX_TEXT_BYTES for n in location.values()):
        raise _invalid("Destination exceeds the selected view limit.")
    return location


def _binding(variable: _Row, entity: str, target: _Row, location: _Row) -> _Row:
    # Reordering, renaming or changing encoding must not create another owner.
    digest = sha256(canonical_bytes([entity, location])).hexdigest()
    binding: _Row = {"id": "bind_" + digest[:_DIGEST_LENGTH], "variable_id": variable["id"],
                     "exchange_id": entity, "location": location.copy()}
    if "url_encoding" in target:
        if variable["value_type"] != "string" or _object(variable["source"])["kind"] != "extracted":
            raise _invalid("Unreserved URL bindings require an extracted string.")
        binding["url_encoding"] = target["url_encoding"]
    return _upsert("binding", binding)


def _verify_consumer(views: SourceViews, spec: _Row, variable: _Row, entity: str,
                     location: _Row) -> None:
    origin = _object(spec["from"])
    if "exchange" in origin and views.exchange(entity).index <= cast(int, origin["exchange"]):
        raise _invalid("The response producer must precede the request consumer.")
    if "copy_form" in origin and location["area"] == "request_form":
        actual = _form_value(views, entity, location["index"])
        if actual != _object(variable["source"])["initial_value"]:
            raise _invalid("Selected form values differ; use distinct inputs.")


def _consumers(spec: _Row, variable: _Row, views: SourceViews, bindings: dict[str, _Row]) -> None:
    for item in _array(spec.get("to", []), MAX_BINDINGS - len(bindings)):
        target = _object(item)
        location = _destination(target)
        exchange = target.get("exchange")
        indices = exchange if isinstance(exchange, list) else [exchange]
        if not indices or len(indices) + len(bindings) > MAX_BINDINGS:
            raise _invalid("Expected a nonempty exchange selection within the binding limit.")
        for index in indices:
            entity = _exchange(index, views)
            operation = _binding(variable, entity, target, location)
            identifier = cast(str, _object(operation["binding"])["id"])
            if identifier in bindings:
                raise _invalid("Binding destinations must be unique.")
            _verify_consumer(views, spec, variable, entity, location)
            bindings[identifier] = operation


def _validate_targets(views: SourceViews, declarations: list[_Row], bindings: dict[str, _Row]
                      ) -> None:
    variables = [_object(op["variable"]) for op in declarations if "variable" in op]
    _native_inputs(variables, allowed=True)
    parameters: _Row = {
        "variables": cast(JSONValue, variables),
        "bindings": [op["binding"] for op in bindings.values()],
    }
    selections: list[JSONValue] = list(views.selections.values())
    BindingLocations().validate(parameters, views.capture, selections)


def compile_variables(value: JSONValue, views: SourceViews) -> list[dict[str, JSONValue]]:
    """Keep declarations in plan order, then expand only the named request slots."""
    declarations: list[_Row] = []
    bindings: dict[str, _Row] = {}
    names: set[str] = set()
    for index, item in enumerate(_array(value, MAX_VARIABLES)):
        try:
            spec = _object(item)
            operations = _declaration(spec, views, names)
            variable = _object(operations[0]["variable"])
            declarations.extend(operations)
            _consumers(spec, variable, views, bindings)
        except Har2LoadError as error:
            error.location = error.location or f"/variables/{index}"
            raise
    _validate_targets(views, declarations, bindings)
    return [*declarations, *bindings.values()]


def check_copied_forms(value: JSONValue, views: SourceViews, parameters: _Row) -> None:
    """A changed input can reach retained consumers via its ID or a shared UDV key."""
    seeds: dict[str, str] = {}
    for item in _array(value, MAX_VARIABLES):
        source = _object(_object(item)["from"])
        if "copy_form" in source:
            seeds[cast(str, source["input"])] = cast(str, _external(source, views)["initial_value"])
    if not seeds:
        return
    consumers: dict[str, str] = {}
    for var in cast(list[_Row], parameters["variables"]):
        source = _object(var["source"])
        if source["kind"] == "external" and (key := cast(str, source["key"])) in seeds:
            consumers[cast(str, var["id"])] = seeds[key]
    for binding in cast(list[_Row], parameters["bindings"]):
        location = _object(binding["location"])
        var_id = cast(str, binding["variable_id"])
        if var_id in consumers and location["area"] == "request_form":
            actual = _form_value(views, cast(str, binding["exchange_id"]), location["index"])
            if actual != consumers[var_id]:
                raise _invalid("Copied input differs from a retained or shared form consumer.")
