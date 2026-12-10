"""Native scalar constants: ordinary Test Plan UDV, not an iteration initializer."""

import xml.etree.ElementTree as ET
from typing import cast

from har2load import jmeter
from har2load.domain import JSONValue
from har2load.jmeter_native_runtime import binding_names
from har2load.jmeter_runtime import RuntimeRejected
from har2load.runtime_sources import initial_values
from har2load.runtime_types import RuntimePlan
from har2load.serialization import canonical_bytes

type _Row = dict[str, JSONValue]


def attach_inputs(test_plan: ET.Element, plan: RuntimePlan, maps: list[_Row]) -> None:
    arguments = test_plan.find(".//collectionProp[@name='Arguments.arguments']")
    assert arguments is not None
    supplied = initial_values(plan)
    names = binding_names(plan)
    used: set[str] = set()
    for var in plan.variables:
        source = cast(_Row, var["source"])
        kind = source["kind"]
        if kind in ("extracted", "agent_code"):
            continue
        entity = cast(str, var["id"])
        name = names[entity]
        if kind not in ("literal", "external"):
            raise RuntimeRejected("JMETER_NATIVE_SOURCE_UNSUPPORTED", entity_id=entity)
        if cast(_Row, var["initialize"])["event"] not in (
            "session_start",
            "iteration_start",
        ) or var["reset"] not in ("iteration_start", "session_start"):
            raise RuntimeRejected("JMETER_UDV_LIFECYCLE_UNSUPPORTED", entity_id=entity)
        if kind == "literal":
            value = source["value"]
            text = value if isinstance(value, str) else canonical_bytes(value).decode("utf-8")
        else:
            key = cast(str, source["key"])
            if (
                key not in supplied
                or var["value_type"] != "string"
                or source.get("initial_value", supplied[key]) != supplied[key]
            ):
                raise RuntimeRejected("JMETER_NATIVE_INPUT_UNSUPPORTED", entity_id=entity)
            text = supplied[key]
            if not text and not source["allow_empty"]:
                raise RuntimeRejected("JMETER_NATIVE_INPUT_UNSUPPORTED", entity_id=entity)
        if "${" in text or "\\" in text or jmeter.XML_INVALID.search(text) or name.startswith("__"):
            raise RuntimeRejected("JMETER_UDV_LITERAL_UNSUPPORTED", entity_id=entity)
        if name not in used:
            entry = ET.SubElement(arguments, "elementProp", name=name, elementType="Argument")
            for k, v in [("name", name), ("value", text), ("metadata", "=")]:
                jmeter._property(entry, "Argument." + k, v)
            used.add(name)
        loc: _Row = {
            "element_type": "TestPlan",
            "component_path": [jmeter.PLAN_NAME],
            "argument_name": name,
        }
        for event in ("initialize", "variable"):
            maps.append(
                {
                    "target": "jmeter",
                    "kind": event,
                    "entity_id": entity,
                    "artifact": jmeter.ARTIFACT,
                    "locator": loc.copy(),
                }
            )
