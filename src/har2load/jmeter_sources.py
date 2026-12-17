"""Native scalar constants in visible, plan-scoped User Defined Variables panels."""

import xml.etree.ElementTree as ET
from typing import cast

from har2load import jmeter
from har2load import jmeter_udv_groups as udv
from har2load.domain import JSONValue
from har2load.jmeter_native_runtime import binding_names
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_sources import initial_values
from har2load.runtime_types import RuntimePlan
from har2load.serialization import canonical_bytes

type _Row = dict[str, JSONValue]
_STARTS = ("session_start", "iteration_start")
_INVALID_INPUT = "JMETER_NATIVE_INPUT_UNSUPPORTED"


def _external(var: _Row, source: _Row, supplied: dict[str, str]) -> str:
    key = cast(str, source["key"])
    if (key not in supplied or var["value_type"] != "string"
            or source.get("initial_value", supplied[key]) != supplied[key]
            or not supplied[key] and not source["allow_empty"]):
        raise RuntimeRejected(_INVALID_INPUT, entity_id=cast(str, var["id"]))
    return supplied[key]


def _text(var: _Row, source: _Row, supplied: dict[str, str]) -> str:
    entity = cast(str, var["id"])
    if source["kind"] not in ("literal", "external"):
        raise RuntimeRejected("JMETER_NATIVE_SOURCE_UNSUPPORTED", entity_id=entity)
    if cast(_Row, var["initialize"])["event"] not in _STARTS or var["reset"] not in _STARTS:
        raise RuntimeRejected("JMETER_UDV_LIFECYCLE_UNSUPPORTED", entity_id=entity)
    if source["kind"] == "literal":
        value = source["value"]
        text = value if isinstance(value, str) else canonical_bytes(value).decode("utf-8")
    else:
        text = _external(var, source, supplied)
    if "${" in text or "\\" in text or jmeter.XML_INVALID.search(text):
        raise RuntimeRejected("JMETER_UDV_LITERAL_UNSUPPORTED", entity_id=entity)
    return text


def _map(maps: list[_Row], entity: str, name: str, label: str) -> None:
    for event in ("initialize", "variable"):
        maps.append({
            "target": "jmeter", "kind": event, "entity_id": entity, "artifact": jmeter.ARTIFACT,
            "locator": {"element_type": "Arguments", "argument_name": name,
                        "component_path": [jmeter.PLAN_NAME, udv.panel_name(label)]},
        })


def attach_inputs(root: ET.Element, plan: RuntimePlan, maps: list[_Row]) -> None:
    supplied = initial_values(plan)
    names = binding_names(plan)
    # Classify shared keys before emitting any row or mapping, regardless of seed ownership.
    sensitive = {names[cast(str, v["id"])] for v in plan.variables if v.get("sensitive")}
    panels: dict[str, dict[str, str]] = {label: {} for label in udv.SOURCE_LABELS}
    for var in plan.variables:
        source = cast(_Row, var["source"])
        if source["kind"] in ("extracted", "agent_code"):
            continue
        entity = cast(str, var["id"])
        name = names[entity]
        label = udv.SECRETS if name in sensitive else udv.INPUTS
        panels[label][name] = _text(var, source, supplied)
        _map(maps, entity, name, label)
    udv.prepend(root[0][1], {label: rows for label, rows in panels.items() if rows})
