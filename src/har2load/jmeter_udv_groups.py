"""Plan-scoped UDV panels, with configurable environment and reserved source groups."""

import re
import xml.etree.ElementTree as ET

from har2load import jmeter
from har2load.jmeter_environment_services import EnvironmentRejected

TARGET = "Target"
BASE = "Base"
SECRETS = "Secrets"
INPUTS = "Inputs"
SOURCE_LABELS = (SECRETS, INPUTS)
_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,63}")
_INVALID = "JMETER_UDV_GROUP_INVALID"


def _valid_group(label: str, members: list[str]) -> bool:
    return bool(isinstance(label, str) and _LABEL.fullmatch(label) and not label.endswith(" ")
                and label not in SOURCE_LABELS and isinstance(members, list)
                and (members or label in {TARGET, BASE}))


def _assignments(groups: dict[str, list[str]], names: set[str]) -> dict[str, str]:
    if not isinstance(groups, dict):
        raise EnvironmentRejected(_INVALID)
    assigned: dict[str, str] = {}
    for label, members in groups.items():
        if not _valid_group(label, members):
            raise EnvironmentRejected(_INVALID)
        for name in members:
            if not isinstance(name, str) or name not in names or name in assigned:
                raise EnvironmentRejected(_INVALID)
            assigned[name] = label
    return assigned


def panel_name(label: str) -> str:
    return "UDV " + label


def _panel(branch: ET.Element, label: str, values: dict[str, str]) -> None:
    panel, _ = jmeter._component(branch, "Arguments", "ArgumentsPanel", panel_name(label))
    collection = ET.SubElement(panel, "collectionProp", name="Arguments.arguments")
    _append(collection, values)


def add_inputs(branch: ET.Element, values: dict[str, str]) -> None:
    collection = branch.find("Arguments[@testname='UDV Inputs']/collectionProp")
    if collection is None:
        prepend(branch, {INPUTS: values})
    else:
        _append(collection, values)


def _append(collection: ET.Element, values: dict[str, str]) -> None:
    for name, value in values.items():
        entry = ET.SubElement(collection, "elementProp", name=name, elementType="Argument")
        for key, text in (("name", name), ("value", value), ("metadata", "=")):
            jmeter._property(entry, "Argument." + key, text)


def prepend(branch: ET.Element, panels: dict[str, dict[str, str]]) -> None:
    prefix = ET.Element("hashTree")
    for label, values in panels.items():
        _panel(prefix, label, values)
    branch[0:0] = list(prefix)


def attach(branch: ET.Element, target: dict[str, str], base: dict[str, str],
           groups: dict[str, list[str]] | None) -> None:
    groups = {} if groups is None else groups
    assigned = _assignments(groups, target.keys() | base.keys())
    panels: dict[str, dict[str, str]] = {label: {} for label in (TARGET, BASE, *groups)}
    for default, values in ((TARGET, target), (BASE, base)):
        for name, value in values.items():
            panels[assigned.get(name, default)][name] = value
    prepend(branch, panels)
