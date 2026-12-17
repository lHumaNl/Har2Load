"""Pure bounded edits, with no filesystem, network, code execution or HTTP reconstruction.

New scenarios default to schema 1.5. Upgrades are explicit and preserve source;
schema 1.6 adds an optional JMeter layout, not a new grouping or execution order.
Typed changes validate exchange-relative RFC 6901 evidence and copy on success.
Selections express author intent, not semantic equivalence or native readiness.
"""

import re
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from typing import NoReturn, Self, cast
from urllib.parse import urlsplit

from har2load import change_diagnostics, jmeter_layout
from har2load.binding_locations import BindingLocations
from har2load.change_diagnostics import lookup as _lookup
from har2load.domain import Capture, Exchange, Grouping, Har2LoadError, JSONValue
from har2load.extensions import TargetExtensions
from har2load.parameters import MAX_BINDINGS, ParameterModel
from har2load.serialization import canonical_bytes

_MAX_AUTHOR = 128
_MAX_RATIONALE = 4096
_MAX_NAME = 256
_MAX_POINTER = 256
_MAX_EVIDENCE = 32
_MAX_OPERATIONS = 100
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_CONFLICT = "HAR_REPRESENTATION_CONFLICT"
_QUERY = "/request/queryString"
_PARAMS = "/request/postData/params"
_CHOICES = {
    _QUERY: ("url", "queryString"),
    _PARAMS: ("text", "params"),
    "/request/postData/mimeType": ("mimeType", "header"),
    "/response/content/mimeType": ("mimeType", "header"),
}
_CHANGE_KEYS = {"schema_version", "change_id", "base_revision", "author", "rationale",
                "evidence", "operations"}
_BASE_PINS = {"base_model_sha256", "base_capture_sha256"}
_REFERENCE_KEYS = {"exchange_id", "location"}
_NATIVE_SCHEMAS = ("1.5", jmeter_layout.LAYOUT_SCHEMA)
_RUNTIME_SCHEMAS = ("1.4", *_NATIVE_SCHEMAS)
_EXTENSION_SCHEMAS = ("1.3", *_RUNTIME_SCHEMAS)
_PARAMETER_SCHEMAS = ("1.2", *_EXTENSION_SCHEMAS)
_UPGRADES = {"upgrade_parameters": ("1.1", "1.2"), "upgrade_extensions": ("1.2", "1.3"),
             "upgrade_extension_runtime": ("1.3", "1.4"), "upgrade_native_inputs": ("1.4", "1.5"),
             "upgrade_jmeter_layout": ("1.5", jmeter_layout.LAYOUT_SCHEMA)}


def _invalid() -> NoReturn:
    raise Har2LoadError("SCENARIO_INVALID", "Invalid scenario or unsupported change.", 3) from None


def _require(condition: bool) -> None:
    if not condition:
        _invalid()


def _object(value: JSONValue) -> dict[str, JSONValue]:
    if not isinstance(value, dict):
        _invalid()
    return value


def _array(value: JSONValue) -> list[JSONValue]:
    if not isinstance(value, list):
        _invalid()
    return value


def _text(value: JSONValue, maximum: int | None = None, *, blank: bool = False) -> str:
    if not isinstance(value, str):
        _invalid()
    _require((blank or bool(value.strip())) and (maximum is None or len(value) <= maximum))
    return value


def _identifier(value: JSONValue) -> str:
    result = _text(value)
    _require(_IDENTIFIER.fullmatch(result) is not None)
    return result


def _integer(value: JSONValue, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        _invalid()
    return value


def _reference(value: dict[str, JSONValue]) -> None:
    exchange, pointer = value.get("exchange_id"), value.get("location")
    if not isinstance(exchange, str) or not exchange.strip():
        raise Har2LoadError("SCENARIO_INVALID", "Expected an exchange ID.", 3,
                            location="/exchange_id")
    if (not isinstance(pointer, str) or len(pointer) > _MAX_POINTER
            or pointer and not pointer.startswith("/") or re.search(r"~(?![01])", pointer)):
        raise Har2LoadError("SCENARIO_INVALID", "Expected a bounded RFC 6901 JSON pointer.", 3,
                            location="/location")


def _choice(value: dict[str, JSONValue]) -> None:
    _reference(value)
    location = _text(value.get("location"))
    representation = _text(value.get("representation"))
    _require(location in _CHOICES and representation in _CHOICES[location])
    if representation == "header":
        _integer(value.get("header_index"), 0)
    else:
        _require("header_index" not in value)


def _operation(value: JSONValue) -> None:
    operation = _object(value)
    kind = operation.get("op")
    if kind == "rename_group":
        _require(operation.keys() == {"op", "group_id", "name"})
        _text(operation["group_id"])
        _text(operation["name"], _MAX_NAME)
    elif kind == "reset_group_name":
        _require(operation.keys() == {"op", "group_id"})
        _text(operation["group_id"])
    elif kind == "clear_resolution":
        _require(operation.keys() == {"op"} | _REFERENCE_KEYS)
        _reference(operation)
        _require(_text(operation["location"]) in _CHOICES)
    elif kind == "resolve_representation":
        keys = {"op", "representation"} | _REFERENCE_KEYS
        optional = {"header_index"} if "header_index" in operation else set()
        _require(operation.keys() == keys | optional)
        _choice(operation)
    elif kind in tuple(_UPGRADES):
        _require(operation.keys() == {"op"})
    elif kind == jmeter_layout.SET_LAYOUT:
        jmeter_layout.validate_layout_operation(operation)
    elif ParameterModel.validate_operation(operation):
        return
    elif TargetExtensions.validate_operation(operation):
        return
    else:
        _invalid()


def _change_document(value: JSONValue) -> dict[str, JSONValue]:
    document = _object(value)
    _require(document.keys() in (_CHANGE_KEYS, _CHANGE_KEYS | _BASE_PINS)
             and document["schema_version"] == "1.0")
    for key in _BASE_PINS & document.keys():
        pin = document[key]
        _require(isinstance(pin, str) and re.fullmatch(r"[a-f0-9]{64}", pin) is not None)
    _identifier(document["change_id"])
    _integer(document["base_revision"], 1)
    _text(document["author"], _MAX_AUTHOR)
    _text(document["rationale"], _MAX_RATIONALE)
    evidence, operations = _array(document["evidence"]), _array(document["operations"])
    binding_only = all(isinstance(op, dict) and op.get("op") == "upsert_binding"
                       for op in operations)
    for field, count, maximum in (
        ("evidence", len(evidence), _MAX_EVIDENCE),
        ("operations", len(operations), MAX_BINDINGS if binding_only else _MAX_OPERATIONS),
    ):
        if not 1 <= count <= maximum:
            raise Har2LoadError("CHANGE_INVALID", f"{field}: got {count}; expected 1..{maximum}.",
                                3, location="/" + field)
    for index, item in enumerate(evidence):
        with change_diagnostics.parsing(f"/evidence/{index}"):
            reference = _object(item)
            _require(reference.keys() == _REFERENCE_KEYS)
            _reference(reference)
    for index, operation in enumerate(operations):
        with change_diagnostics.parsing(f"/operations/{index}", index):
            _operation(operation)
    return document


@dataclass(frozen=True)
class ChangeSet:
    """Validated bounded change document, copied independently of caller-owned input."""

    document: dict[str, JSONValue]
    change_id: str
    base_revision: int

    @classmethod
    def parse(cls, value: JSONValue) -> Self:
        try:
            document = deepcopy(_change_document(value))
        except Har2LoadError as exc:
            if exc.code == "CHANGE_INVALID":
                raise
            raise Har2LoadError(
                "CHANGE_INVALID", "Invalid or unsupported change document.", 3,
            ) from None
        return cls(document, cast(str, document["change_id"]), cast(int, document["base_revision"]))


def _key(value: dict[str, JSONValue]) -> tuple[str, str]:
    return _text(value.get("exchange_id")), _text(value.get("location"), blank=True)


class _Source:
    def __init__(self, capture: Capture) -> None:
        self.capture = capture
        self.exchanges = {exchange.id: exchange for exchange in capture.exchanges}
        self.diagnostics = tuple(item for item in capture.diagnostics if item.code == _CONFLICT)
        self.keys = {(item.entity_id, item.location) for item in self.diagnostics}

    def exchange(self, entity_id: JSONValue) -> Exchange:
        exchange = self.exchanges.get(_text(entity_id))
        if exchange is None:
            raise Har2LoadError("SCENARIO_INVALID", "Unknown exchange reference.", 3,
                                location="/exchange_id")
        return exchange

    def conflict(self, value: dict[str, JSONValue]) -> Exchange:
        exchange = self.exchange(value.get("exchange_id"))
        if _key(value) not in self.keys:
            raise Har2LoadError("RESOLVE_WITHOUT_CONFLICT",
                                "Select an existing conflict from inspect --section conflicts.", 3,
                                entity_id=exchange.id, location=_text(value["location"]))
        return exchange

    def order(self, value: JSONValue) -> tuple[int, str]:
        item = _object(value)
        return self.exchange(item.get("exchange_id")).index, _text(item.get("location"))


def _url(value: JSONValue) -> None:
    text = _text(value)
    _require(not any(ord(char) <= 32 or ord(char) == 127 for char in text))
    _require("\\" not in text and re.search(r"%(?![0-9a-fA-F]{2})", text) is None)
    try:
        parsed = urlsplit(text)
        _require(parsed.scheme in {"http", "https"} and bool(parsed.hostname))
        _ = parsed.port
    except ValueError:
        _invalid()


def _pairs(value: JSONValue, *, form: bool) -> None:
    for item in _array(value):
        pair = _object(item)
        _text(pair.get("name"), blank=True)
        _text(pair.get("value"), blank=True)
        _require(not form or "fileName" not in pair)


def _header(raw: JSONValue, selection: dict[str, JSONValue]) -> None:
    side = _text(selection["location"]).split("/")[1]
    headers = _array(_lookup(raw, f"/{side}/headers"))
    index = _integer(selection.get("header_index"), 0)
    if index >= len(headers):
        raise Har2LoadError("SCENARIO_INVALID", "Selected header index is out of range.", 3,
                            location="/header_index")
    header = _object(headers[index])
    name = header.get("name")
    if not isinstance(name, str) or name.lower() != "content-type":
        raise Har2LoadError("SCENARIO_INVALID", "Selected header is not Content-Type.", 3,
                            location="/header_index")
    _text(header.get("value"))


def _body_choice(raw: JSONValue, location: str, representation: str) -> None:
    parent = location.rsplit("/", 1)[0]
    selected = _lookup(raw, parent + "/" + representation)
    if representation == "params":
        _pairs(selected, form=True)
        mime = _object(_lookup(raw, parent)).get("mimeType")
        _require(not isinstance(mime, str) or not mime.strip().lower().startswith("multipart/"))
    else:
        _text(selected, blank=representation == "text")


def _selected(selection: dict[str, JSONValue], source: _Source) -> None:
    _choice(selection)
    raw = source.conflict(selection).raw
    location, representation = _text(selection["location"]), _text(selection["representation"])
    if representation == "header":
        _header(raw, selection)
    elif location == _QUERY:
        value = _lookup(raw, "/request/" + representation)
        if representation == "url":
            _url(value)
        else:
            _pairs(value, form=False)
    else:
        _body_choice(raw, location, representation)


def _json_shape(value: JSONValue) -> None:
    # The JSON encoder accepts tuples, but the domain deliberately accepts only lists.
    if isinstance(value, dict):
        for key, item in value.items():
            _require(isinstance(key, str))
            _json_shape(item)
    elif isinstance(value, list):
        for item in value:
            _json_shape(item)
    else:
        _require(type(value) in (str, int, bool, float, Decimal, type(None)))


def _same(left: JSONValue, right: JSONValue) -> bool:
    try:
        _json_shape(left)
        return canonical_bytes(left) == canonical_bytes(right)
    except (ValueError, TypeError, RecursionError, OverflowError):
        _invalid()


def _groups(value: JSONValue, expected: JSONValue) -> None:
    groups, originals = _array(value), _array(expected)
    _require(len(groups) == len(originals))
    for item, original in zip(groups, originals, strict=True):
        group, baseline = _object(item), _object(original)
        if group.get("name") != baseline["name"]:
            _text(group.get("name"), _MAX_NAME)
        _require("name" in group and _same({**group, "name": baseline["name"]}, baseline))


def _selections(value: JSONValue, source: _Source) -> None:
    selections = _array(value)
    seen: set[tuple[str, str]] = set()
    for item in selections:
        selection = _object(item)
        keys = _REFERENCE_KEYS | {"representation", "change_id"}
        if "header_index" in selection:
            keys = keys | {"header_index"}
        _require(selection.keys() == keys)
        _identifier(selection["change_id"])
        _selected(selection, source)
        key = _key(selection)
        _require(key not in seen)
        seen.add(key)
    _require(selections == sorted(selections, key=source.order))


def _rename(scenario: dict[str, JSONValue], operation: dict[str, JSONValue]) -> None:
    for item in _array(scenario["groups"]):
        group = _object(item)
        if group["id"] == operation["group_id"]:
            group["name"] = operation["name"]
            return
    raise Har2LoadError("SCENARIO_INVALID", "Unknown group reference.", 3, location="/group_id")


def _edit(scenario: dict[str, JSONValue], operation: dict[str, JSONValue],
          source: _Source, change_id: str, grouping: Grouping) -> None:
    if operation["op"] in tuple(_UPGRADES):
        previous, upgraded = _UPGRADES[cast(str, operation["op"])]
        _require(scenario["schema_version"] == previous)
        scenario["schema_version"] = upgraded
        if upgraded == "1.2":
            scenario["parameters"] = ParameterModel.empty()
        elif upgraded == "1.3":
            scenario["target_extensions"] = TargetExtensions.empty()
        elif upgraded == jmeter_layout.LAYOUT_SCHEMA:
            scenario["jmeter_layout"] = None
        return
    if operation["op"] == jmeter_layout.SET_LAYOUT:
        jmeter_layout.set_layout(scenario, operation["layout"], source.capture, grouping)
        return
    if TargetExtensions.validate_operation(operation):
        if scenario["schema_version"] not in _EXTENSION_SCHEMAS:
            raise Har2LoadError(
                "SCENARIO_UPGRADE_REQUIRED", "Explicit upgrade_extensions operation required.", 3
            )
        TargetExtensions.apply_operation(
            _object(scenario["target_extensions"]), operation, change_id,
            allow_runtime_abi=scenario["schema_version"] in _RUNTIME_SCHEMAS,
        )
        return
    if ParameterModel.validate_operation(operation):
        if scenario["schema_version"] not in _PARAMETER_SCHEMAS:
            raise Har2LoadError(
                "SCENARIO_UPGRADE_REQUIRED", "Explicit upgrade_parameters operation required.", 3
            )
        if operation["op"] == "upsert_variable":
            variable_source = _object(_object(operation["variable"])["source"])
            if (variable_source["kind"] == "agent_code"
                    and scenario["schema_version"] not in _EXTENSION_SCHEMAS):
                raise Har2LoadError(
                    "SCENARIO_UPGRADE_REQUIRED",
                    "Explicit upgrade_extensions operation required.", 3,
                )
        ParameterModel.apply_operation(_object(scenario["parameters"]), operation, change_id,
                                       allow_native_inputs=scenario["schema_version"]
                                       in _NATIVE_SCHEMAS)
        return
    if operation["op"] == "rename_group":
        _rename(scenario, operation)
        return
    if operation["op"] == "reset_group_name":
        for group in grouping.groups:
            if group.id == operation["group_id"]:
                _rename(scenario, {"group_id": group.id, "name": group.name})
                return
        raise Har2LoadError("SCENARIO_INVALID", "Unknown group reference.", 3, location="/group_id")
    source.conflict(operation)
    selections = [item for item in _array(scenario["representation_selections"])
                  if _key(_object(item)) != _key(operation)]
    if operation["op"] == "resolve_representation":
        _selected(operation, source)
        selections.append({key: value for key, value in operation.items() if key != "op"})
        _object(selections[-1])["change_id"] = change_id
    scenario["representation_selections"] = sorted(selections, key=source.order)


class ScenarioEditor:
    """Copy-on-success author intent; immutable source grouping and execution states."""

    def initial(
        self, capture: Capture, grouping: Grouping, *, schema_version: str = "1.5",
    ) -> dict[str, JSONValue]:
        _require(schema_version in ("1.0", "1.1", *_PARAMETER_SCHEMAS))
        model: dict[str, JSONValue] = {
            "schema_version": schema_version, "revision": 1, "source_capture": capture.id,
            "step_gap_seconds": grouping.step_gap_seconds,
            "groups": [{
                "id": group.id, "exchange_ids": list(group.exchange_ids), "name": group.name,
                "origin": group.origin, "boundary_reason": group.boundary_reason,
            } for group in grouping.groups],
            "ordered_exchange_ids": list(grouping.ordered_exchange_ids), "status": "draft",
            "targets": {"jmeter": "not_generated", "loadrunner": "not_generated"},
            "native_validation": "not_run", "execution": "not_run",
            "representation_selections": [],
        }
        if schema_version == "1.0":
            del model["representation_selections"]
        elif schema_version in _PARAMETER_SCHEMAS:
            model["parameters"] = ParameterModel.empty()
        if schema_version in _EXTENSION_SCHEMAS:
            model["target_extensions"] = TargetExtensions.empty()
        if schema_version == jmeter_layout.LAYOUT_SCHEMA:
            model["jmeter_layout"] = None
        return model

    def validate(self, scenario: JSONValue, capture: Capture, grouping: Grouping) -> None:
        value = _object(scenario)
        version = _text(value.get("schema_version"))
        expected = self.initial(capture, grouping, schema_version=version)
        _integer(value.get("revision"), 1)
        if value.get("schema_version") == "1.0":
            _require(_same(value, expected))
            return
        _require(value.keys() == expected.keys())
        _groups(value["groups"], expected["groups"])
        _selections(value["representation_selections"], _Source(capture))
        if version in _PARAMETER_SCHEMAS:
            ParameterModel.validate(
                value["parameters"], capture, grouping,
                allow_agent_code=version in _EXTENSION_SCHEMAS,
                allow_native_inputs=version in _NATIVE_SCHEMAS,
            )
            BindingLocations().validate(
                _object(value["parameters"]), capture, _array(value["representation_selections"])
            )
        if version in _EXTENSION_SCHEMAS:
            TargetExtensions.validate(
                value["target_extensions"], _object(value["parameters"]), capture, grouping,
                allow_runtime_abi=version in _RUNTIME_SCHEMAS,
            )
        immutable = {**value, "groups": expected["groups"], "revision": 1,
                      "representation_selections": []}
        if version in _PARAMETER_SCHEMAS:
            immutable["parameters"] = ParameterModel.empty()
        if version in _EXTENSION_SCHEMAS:
            immutable["target_extensions"] = TargetExtensions.empty()
        if version == jmeter_layout.LAYOUT_SCHEMA:
            jmeter_layout.validate_captured_layout(value["jmeter_layout"], capture, grouping)
            layout = value["jmeter_layout"]
            if isinstance(layout, dict) and "row_loops" in layout:
                from har2load.row_loop_model import check_evidence

                check_evidence(layout["row_loops"], capture, value)
            if isinstance(layout, dict) and "polling_loops" in layout:
                from har2load import polling

                polling.checks(value, capture)
            immutable["jmeter_layout"] = None
        _require(_same(immutable, expected))

    def apply(self, scenario: dict[str, JSONValue], capture: Capture, grouping: Grouping,
              change: ChangeSet) -> dict[str, JSONValue]:
        self.validate(scenario, capture, grouping)
        _require(scenario["schema_version"] in ("1.1", *_PARAMETER_SCHEMAS))
        validated = ChangeSet.parse(change.document)
        _require(validated.change_id == change.change_id and type(change.base_revision) is int
                 and validated.base_revision == change.base_revision)
        if validated.base_revision != scenario["revision"]:
            raise Har2LoadError("CHANGE_STALE", "Change base revision is stale.", 4)
        if "base_capture_sha256" in validated.document and (
                validated.document["base_capture_sha256"] != capture.sha256
                or validated.document["base_model_sha256"] != sha256(
                    canonical_bytes(scenario)).hexdigest()):
            raise Har2LoadError("CHANGE_BASE_PIN_MISMATCH",
                                "Change does not match the pinned capture and model.", 4)
        source = _Source(capture)
        change_diagnostics.verify_evidence(_array(validated.document["evidence"]), source.exchanges)
        result = deepcopy(scenario)
        operations = _array(validated.document["operations"])
        for index, operation in enumerate(operations):
            record = _object(operation)
            with change_diagnostics.editing(index, record, source.exchanges):
                _edit(result, record, source, validated.change_id, grouping)
        result["revision"] = validated.base_revision + 1
        change_diagnostics.validate_final(lambda: self.validate(result, capture, grouping),
                                          result, operations)
        return result

    def conflicts(self, scenario: dict[str, JSONValue], capture: Capture) -> list[JSONValue]:
        source = _Source(capture)
        values = scenario.get("representation_selections", [])
        _selections(values, source)
        selections = {_key(_object(item)): item for item in _array(values)}
        records: list[JSONValue] = []
        for diagnostic in source.diagnostics:
            selection = selections.get((_text(diagnostic.entity_id), _text(diagnostic.location)))
            records.append({"exchange_id": diagnostic.entity_id, "location": diagnostic.location,
                            "code": diagnostic.code,
                            "status": "selected" if selection is not None else "unresolved",
                            "selection": deepcopy(selection)})
        return sorted(records, key=source.order)
