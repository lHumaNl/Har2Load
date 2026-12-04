"""Place the fused runtime in declared business trees and historical JMeter trees."""

import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import cast

from har2load import jmeter
from har2load import jmeter_extensions as extensions
from har2load import jmeter_runtime as runtime
from har2load.domain import JSONValue
from har2load.extension_runtime import declarations
from har2load.generation_types import RequestPlan
from har2load.runtime_types import RUNTIME_PROFILE, RuntimePlan

type _Row = dict[str, JSONValue]
type _Key = tuple[str, str]
type _Names = dict[_Key, list[str]]
type _Configs = dict[_Key, str]

_ITERATION = ("iteration_start", "")
_ACTION = "Flow Control Action"
_PRE = "JSR223PreProcessor"
_POST = "JSR223PostProcessor"
_EVENTS = {
    "iteration_start": (_PRE, "Reset iteration state"),
    "before_request": (_PRE, "Prepare request"),
    "after_response": (_POST, "Process response"),
}
_TYPE_NAMES = {_PRE: "JSR223 PreProcessor", _POST: "JSR223 PostProcessor"}
_COLLISION = "JMETER_BUSINESS_RUNTIME_NAME_COLLISION"
_INVALID = "JMETER_RUNTIME_PLAN_INVALID"


def thread_group(parent: ET.Element, *, setup: bool = False) -> ET.Element:
    group, subtree = jmeter._component(parent, "SetupThreadGroup" if setup else "ThreadGroup",
                                       "SetupThreadGroupGui" if setup else "ThreadGroupGui",
                                       extensions.SETUP_GROUP if setup else "DebugTG")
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


def _jsr223(parent: ET.Element, kind: str, name: str, config: str,
            script: str = runtime.SCRIPT) -> ET.Element:
    node, _ = jmeter._component(parent, kind, "TestBeanGUI", name)
    for key, value in (("scriptLanguage", "groovy"), ("filename", ""),
                       ("cacheKey", RUNTIME_PROFILE), ("parameters", config), ("script", script)):
        jmeter._property(node, key, value)
    return node


def _extension_setup(root: ET.Element, plan: RuntimePlan, configs: _Configs,
                     locations: _Names) -> None:
    if not extensions.enabled(plan):
        return
    temporary = ET.Element("hashTree")
    branch = thread_group(temporary, setup=True)
    _jsr223(branch, "JSR223Sampler", extensions.SETUP_NAME, configs[extensions.SETUP_EVENT, ""],
            extensions.SETUP_SCRIPT)
    parent = root.find("./hashTree/hashTree")
    assert parent is not None
    parent[0:0] = list(temporary)
    locations[extensions.SETUP_EVENT, ""] = [
        jmeter.PLAN_NAME, extensions.SETUP_GROUP, extensions.SETUP_NAME]


def _legacy_processors(branch: ET.Element, request_id: str, path: list[str], configs: _Configs,
                       locations: _Names) -> None:
    for event, kind in (("before_request", _PRE), ("after_response", _POST)):
        node = _jsr223(branch, kind, "Runtime " + event, configs[event, request_id])
        locations[event, request_id] = [*path, node.attrib["testname"]]


def _legacy(root: ET.Element, plan: RuntimePlan, configs: _Configs, maps: list[_Row]) -> None:
    branches = {node: tree for branch in root.iter("hashTree")
                for node, tree in zip(branch[::2], branch[1::2], strict=True)}
    debug = branches[next(root.iter("ThreadGroup"))]
    temporary = ET.Element("hashTree")
    init = _jsr223(temporary, "JSR223Sampler", "Runtime iteration", configs[_ITERATION])
    debug[0:0] = list(temporary)
    locations = {_ITERATION: [jmeter.PLAN_NAME, "DebugTG", init.attrib["testname"]]}
    _extension_setup(root, plan, configs, locations)
    requests = {row["entity_id"]: cast(_Row, row["locator"]) for row in maps
                if row["kind"] == "request"}
    for sampler in root.iter("HTTPSamplerProxy"):
        identifier = sampler.findtext("stringProp[@name='TestPlan.comments']")
        assert identifier is not None
        path = cast(list[str], requests[identifier]["component_path"])
        _legacy_processors(branches[sampler], identifier, path, configs, locations)
    maps.extend(runtime.source_maps(plan, locations, jmeter.ARTIFACT))
    maps.extend(extensions.source_maps(plan, locations, jmeter.ARTIFACT))


def attach_plan(root: ET.Element, plan: RequestPlan, configs: _Configs, maps: list[_Row]) -> None:
    assert plan.runtime is not None
    if plan.jmeter_layout is None:
        _legacy(root, plan.runtime, configs, maps)
    else:
        attach(root, plan.runtime, configs, maps, variable_order=plan.jmeter_variable_order)


def _placement(record: JSONValue) -> _Key:
    placement = cast(_Row, record)
    event = cast(str, placement["event"])
    if event == "session_start":
        return _ITERATION  # Session initialization shares the guarded iteration script.
    return event, cast(str, placement.get("exchange_id", ""))


def _display_variables(plan: RuntimePlan, order: tuple[str, ...] | None) -> tuple[_Row, ...]:
    if order is None:
        return plan.variables
    by_id = {cast(str, var["id"]): var for var in plan.variables}
    if len(order) != len(by_id) or set(order) != by_id.keys():
        raise runtime.RuntimeRejected(_INVALID)
    return tuple(by_id[identifier] for identifier in order)


def _output_names(plan: RuntimePlan, *, variable_order: tuple[str, ...] | None = None) -> _Names:
    """Scalar initialization first, then each target block's declared outputs, in order."""
    outputs: _Names = defaultdict(list)
    by_id = {cast(str, v["id"]): cast(str, v["name"]) for v in plan.variables}
    if len(set(by_id.values())) != len(plan.variables):
        raise runtime.RuntimeRejected(_COLLISION)
    for var in _display_variables(plan, variable_order):
        if cast(_Row, var["source"])["kind"] != "agent_code":
            outputs[_placement(var["initialize"])].append(cast(str, var["name"]))
    for block in declarations(plan, jmeter.TARGET, "blocks"):
        ids = cast(list[str], block["outputs"])
        if any(identifier not in by_id for identifier in ids):
            raise runtime.RuntimeRejected(_INVALID)
        outputs[_placement(block["placement"])].extend(by_id[identifier] for identifier in ids)
    return outputs


def _check_name(branch: ET.Element, name: str) -> None:
    jmeter._literal(name)
    if any(node.get("testname") == name for node in branch[::2]):
        raise runtime.RuntimeRejected(_COLLISION)


def _processor(branch: ET.Element, key: _Key, configs: _Configs, outputs: _Names) -> str:
    kind, fallback = _EVENTS[key[0]]
    names = outputs.get(key, [])
    if len(names) != len(set(names)):
        raise runtime.RuntimeRejected(_COLLISION)
    label = f"{','.join(names)} <<< {_TYPE_NAMES[kind]}" if names else fallback
    _check_name(branch, label)
    _jsr223(branch, kind, label, configs[key])
    return label


def _iteration(debug: ET.Element, configs: _Configs, outputs: _Names) -> list[str]:
    _check_name(debug, _ACTION)
    temporary = ET.Element("hashTree")
    node, children = jmeter._component(temporary, "TestAction", "TestActionGui", _ACTION)
    # rel/v5.5 TestAction: THREAD=0, PAUSE=1; duration is a StringProperty in milliseconds.
    jmeter._property(node, "ActionProcessor.target", "0", "intProp")
    jmeter._property(node, "ActionProcessor.action", "1", "intProp")
    jmeter._property(node, "ActionProcessor.duration", "0")
    name = _processor(children, _ITERATION, configs, outputs)
    debug[0:0] = list(temporary)
    return [_ACTION, name]


def _requests(branches: dict[ET.Element, ET.Element], maps: list[_Row], configs: _Configs,
              outputs: _Names, locations: _Names) -> None:
    requests = {row["entity_id"]: cast(_Row, row["locator"]) for row in maps
                if row["kind"] == "request"}
    for node, branch in branches.items():
        if node.tag != "HTTPSamplerProxy":
            continue
        identifier = node.findtext("stringProp[@name='TestPlan.comments']")
        if not identifier or identifier not in requests:
            raise runtime.RuntimeRejected(_INVALID)
        path = cast(list[str], requests.pop(identifier)["component_path"])
        for event in ("before_request", "after_response"):
            key = event, identifier
            locations[key] = [*path, _processor(branch, key, configs, outputs)]
    if requests:
        raise runtime.RuntimeRejected(_INVALID)


def attach(root: ET.Element, plan: RuntimePlan, configs: _Configs, maps: list[_Row], *,
           variable_order: tuple[str, ...] | None = None) -> None:
    """Place iteration initialization before prerequisites, without changing its config."""
    branches = {node: tree for branch in root.iter("hashTree")
                for node, tree in zip(branch[::2], branch[1::2], strict=True)}
    group = next(root.iter("ThreadGroup"))
    outputs = _output_names(plan, variable_order=variable_order)
    path = _iteration(branches[group], configs, outputs)
    locations = {_ITERATION: [jmeter.PLAN_NAME, group.attrib["testname"], *path]}
    _extension_setup(root, plan, configs, locations)
    _requests(branches, maps, configs, outputs, locations)
    for row in runtime.source_maps(plan, locations, jmeter.ARTIFACT):
        locator = cast(_Row, row["locator"])
        if locator["component_path"] == locations[_ITERATION]:
            locator["element_type"] = _PRE
        maps.append(row)
    maps.extend(extensions.source_maps(plan, locations, jmeter.ARTIFACT))
