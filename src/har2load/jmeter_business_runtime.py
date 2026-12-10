"""Native debug thread group and sibling label checks."""

import xml.etree.ElementTree as ET

from har2load import jmeter
from har2load.jmeter_runtime import RuntimeRejected


def thread_group(parent: ET.Element) -> ET.Element:
    group, subtree = jmeter._component(parent, "ThreadGroup",
                                       "ThreadGroupGui",
                                       "DebugTG")
    jmeter._property(group, "ThreadGroup.on_sample_error", "continue")
    jmeter._property(group, "ThreadGroup.num_threads", "1")
    jmeter._property(group, "ThreadGroup.ramp_time", "0")
    jmeter._property(group, "ThreadGroup.scheduler", False)
    loop = ET.SubElement(group, "elementProp", name="ThreadGroup.main_controller",
                         elementType="LoopController", guiclass="LoopControlPanel",
                         testclass="LoopController", testname="LC_Debug", enabled="true")
    jmeter._property(loop, "LoopController.continue_forever", False)
    jmeter._property(loop, "LoopController.loops", "1", "intProp")
    return subtree


def _check_name(branch: ET.Element, name: str) -> None:
    jmeter._literal(name)
    if any(node.get("testname") == name for node in branch[::2]):
        raise RuntimeRejected("JMETER_BUSINESS_RUNTIME_NAME_COLLISION")
