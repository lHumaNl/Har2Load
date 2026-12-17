"""Names for editable JMeter fields. No generated scripts or derived variables."""

import re
from typing import cast

from har2load.domain import JSONValue
from har2load.extensions import LOCAL_GROOVY_ABI
from har2load.jmeter_runtime import RuntimeRejected, templates
from har2load.parameters import _IDENTIFIER
from har2load.runtime_types import RuntimePlan, RuntimeSlot

type _Row = dict[str, JSONValue]
ENCODING_UNSUPPORTED = "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED"
_COLLISION = "JMETER_ENVIRONMENT_NAME_COLLISION"


def path_token(value: str) -> bool:
    """URL encoding uses '+' for space, which is not a space in a path segment."""
    return bool(value) and value not in (".", "..") and value.isprintable() and " " not in value


def safe_name(name: str) -> bool:
    """Names used directly by the engine, native components or environment panels are off-limits."""
    return bool(_IDENTIFIER.fullmatch(name)
                and name not in {"encoding", "protocol", "START_HMS", "START_YMD", "START_MS",
                                 "TESTSTART.MS"}
                and not name.startswith(("__", "H2L_", "COOKIE_"))
                and not name.endswith(("Protocol", "Host", "Port", "PortSuffix"))
                and not re.fullmatch(r"userAgent[0-9]*", name))


def field_name(variable_name: str, encoding: str) -> str:
    if not _IDENTIFIER.fullmatch(variable_name):
        raise RuntimeRejected("JMETER_ENVIRONMENT_PLAN_INVALID")
    if not safe_name(variable_name):
        raise RuntimeRejected("JMETER_NATIVE_NAME_RESERVED")
    if encoding != "text":
        raise RuntimeRejected(ENCODING_UNSUPPORTED)
    return variable_name


def binding_names(plan: RuntimePlan, reserved_names: frozenset[str] = frozenset()
                  ) -> dict[str, str]:
    """External inputs reference their native key, never an uninitialized synthetic alias."""
    owners = {cast(str, var["name"]): cast(_Row, var["source"]) for var in plan.variables}
    if len(owners) != len(plan.variables):
        raise RuntimeRejected(_COLLISION)
    result = {}
    for var in plan.variables:
        source = cast(_Row, var["source"])
        name = field_name(cast(str, var["name"]), "text")
        key = field_name(cast(str, source["key"]), "text") if source["kind"] == "external" else name
        if key != name and (key in owners or key in reserved_names):
            owner = owners.get(key, {})
            if owner.get("kind") != "external" or owner.get("key") != key:
                raise RuntimeRejected(_COLLISION, entity_id=cast(str, var["id"]))
        result[cast(str, var["id"])] = key
    return result


def json_exports(plan: RuntimePlan) -> dict[str, str]:
    """Local source contracts are checked by attach_local before field rendering."""
    encoded = {key for b in plan.blocks if b.get("runtime_abi") == LOCAL_GROOVY_ABI
               for key in cast(list[str], b.get("json_string_outputs", []))}
    if encoded:
        for request in plan.requests:
            for field in templates(request):
                for part in field.parts:
                    if (isinstance(part, RuntimeSlot) and part.variable_id in encoded
                            and (field is not request.body or part.encoding != "json")):
                        raise RuntimeRejected(ENCODING_UNSUPPORTED, entity_id=part.binding_id)
    return {cast(str, v["id"]): cast(str, v["value_type"]) for v in plan.variables
            if (cast(_Row, v["source"])["kind"] == "extracted"
                and v.get("value_type") in ("string", "integer", "number", "boolean"))
            or (cast(_Row, v["source"])["kind"] == "agent_code"
                and v["id"] in encoded and v["value_type"] == "string")}
