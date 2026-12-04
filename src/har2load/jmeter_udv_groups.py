"""Place generated settings in plan-scoped UDV panels without touching external inputs."""

import re
import xml.etree.ElementTree as ET

from har2load import jmeter
from har2load.jmeter_environment_services import EnvironmentRejected

TARGET = "Target"
BASE = "Base"
_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,63}")
_INVALID = "JMETER_UDV_GROUP_INVALID"


def _assignments(groups: dict[str, list[str]], names: set[str]) -> dict[str, str]:
    if not isinstance(groups, dict):
        raise EnvironmentRejected(_INVALID)
    assigned: dict[str, str] = {}
    for label, members in groups.items():
        if (not isinstance(label, str) or not _LABEL.fullmatch(label) or label.endswith(" ")
                or not isinstance(members, list) or not members and label not in {TARGET, BASE}):
            raise EnvironmentRejected(_INVALID)
        for name in members:
            if not isinstance(name, str) or name not in names or name in assigned:
                raise EnvironmentRejected(_INVALID)
            assigned[name] = label
    return assigned


def _panel(branch: ET.Element, label: str, values: dict[str, str]) -> None:
    panel, _ = jmeter._component(branch, "Arguments", "ArgumentsPanel", "UDV — " + label)
    collection = ET.SubElement(panel, "collectionProp", name="Arguments.arguments")
    for name, value in values.items():
        entry = ET.SubElement(collection, "elementProp", name=name, elementType="Argument")
        for key, text in (("name", name), ("value", value), ("metadata", "=")):
            jmeter._property(entry, "Argument." + key, text)


def attach(branch: ET.Element, target: dict[str, str], base: dict[str, str],
           groups: dict[str, list[str]] | None) -> None:
    groups = {} if groups is None else groups
    assigned = _assignments(groups, target.keys() | base.keys())
    panels: dict[str, dict[str, str]] = {label: {} for label in (TARGET, BASE, *groups)}
    for default, values in ((TARGET, target), (BASE, base)):
        for name, value in values.items():
            panels[assigned.get(name, default)][name] = value
    # Place UDV panels before dependent defaults and thread groups in native tree order.
    prefix = ET.Element("hashTree")
    for label, values in panels.items():
        _panel(prefix, label, values)
    branch[0:0] = list(prefix)
