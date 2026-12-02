"""Rebuild only a closed grammar of JMeter properties. Never deserialize donor classes."""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from har2load.jmeter import MANAGED_HEADERS, METHODS, TOKEN

TF = "TestFragmentController"
HTTP = "HTTPSamplerProxy"
HEADERS = "HeaderManager"
GUI = {TF: "TestFragmentControllerGui", HTTP: "HttpTestSampleGui", HEADERS: "HeaderPanel",
       "TransactionController": "TransactionControllerGui",
       "GenericController": "LogicControllerGui",
       "TestPlan": "TestPlanGui", "Arguments": "ArgumentsPanel"}
CONTROLLERS = {TF, "TransactionController", "GenericController"}
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_SLOT = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_]{0,63})\}")
_DNS = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_MAX_FIELD = 8192
_MAX_TEXT = 1024 * 1024
_MAX_ROWS = 256
_MAX_VARIABLES = 128
_SPACE = " \t\r\n"
_BOOL = {"true", "false"}
_EMPTY = {"empty": {""}, "bool": _BOOL, "off": {"false"}, "equals": {"="},
          "protocol": {"http", "https"}, "method": METHODS, "client": {"", "HttpClient4"},
          "encoding": {"", "UTF-8", "utf-8"}}
_SLOTS = {"domain", "path", "argument_value", "header_value", "port"}
_PROBE = {"domain": "x", "path": "/x", "port": "1"}
_HTTP_FIELDS = {
    "domain": "domain", "port": "port", "protocol": "protocol", "method": "method",
    "path": "path", "implementation": "client", "contentEncoding": "encoding",
    "follow_redirects": "off", "auto_redirects": "off", "image_parser": "off",
    "DO_MULTIPART_POST": "off", "BROWSER_COMPATIBLE_MULTIPART": "off",
    "postBodyRaw": "bool", "use_keepalive": "bool", "connect_timeout": "timeout",
    "response_timeout": "timeout", "embedded_url_re": "empty", "proxyHost": "empty",
    "proxyPort": "empty", "proxyUser": "empty", "proxyPass": "empty",
}
_FIELDS = {
    HTTP: {"HTTPSampler." + key: rule for key, rule in _HTTP_FIELDS.items()},
    "TransactionController": {"TransactionController.parent": "bool",
                              "TransactionController.includeTimers": "bool"},
    "TestPlan": {"TestPlan.functional_mode": "off", "TestPlan.serialize_threadgroups": "bool",
                 "TestPlan.tearDown_on_shutdown": "bool",
                 "TestPlan.user_define_classpath": "empty"},
    "HTTPArgument": {"HTTPArgument.always_encode": "bool", "HTTPArgument.use_equals": "bool",
                     "Argument.name": "argument_name", "Argument.value": "argument_value",
                     "Argument.metadata": "equals"},
    "RawArgument": {"HTTPArgument.always_encode": "off", "HTTPArgument.use_equals": "off",
                    "Argument.name": "empty", "Argument.value": "literal",
                    "Argument.metadata": "equals"},
    "Argument": {"Argument.name": "variable", "Argument.value": "literal",
                 "Argument.metadata": "equals", "Argument.desc": "literal"},
    "Header": {"Header.name": "header_name", "Header.value": "header_value"},
}
_CONTAINERS = {
    (HTTP, "HTTPsampler.Arguments"): "HTTPArguments",
    ("TestPlan", "TestPlan.user_defined_variables"): "Arguments",
    ("Arguments", "Arguments.arguments"): "Argument",
    ("HTTPArguments", "Arguments.arguments"): "HTTPArgument",
    ("RawArguments", "Arguments.arguments"): "RawArgument",
    (HEADERS, "HeaderManager.headers"): "Header",
}
_REQUIRED = {
    HTTP: {"HTTPSampler." + key for key in ("domain", "protocol", "method", "path")},
    "HTTPArgument": {"Argument.name", "Argument.value"}, "Header": {"Header.name", "Header.value"},
    "Argument": {"Argument.name", "Argument.value"}, "HTTPArguments": {"Arguments.arguments"},
    "Arguments": {"Arguments.arguments"}, HEADERS: {"HeaderManager.headers"},
    "RawArguments": {"Arguments.arguments"},
    "RawArgument": {"Argument.value", "HTTPArgument.always_encode"},
}
_SHAPE = "JMX_PROPERTY_SHAPE"
_VALUE = "JMX_UNSUPPORTED_LITERAL"
LIMIT = "JMX_PORTABLE_LIMIT"


class Rejected(ValueError):
    """Fixed diagnostic codes only; private XML and literal bindings are never interpolated."""


def require(condition: bool, code: str = _SHAPE) -> None:
    if not condition:
        raise Rejected(code)


def _literal(value: str) -> None:
    require(len(value) <= _MAX_FIELD, LIMIT)
    require(all(" " <= c <= "~" for c in value) and "$" not in value and "\\" not in value,
            "JMX_UNSUPPORTED_EXPRESSION")


@dataclass
class State:
    literals: dict[str, str] | None = None
    variables: set[str] = field(default_factory=set)
    udvs: set[str] = field(default_factory=set)
    remaining: int = _MAX_TEXT

    def charge(self, length: int) -> None:
        self.remaining -= length
        require(self.remaining >= 0, LIMIT)

    def slot(self, name: str, kind: str) -> str:
        self.variables.add(name)
        require(len(self.variables) <= _MAX_VARIABLES, LIMIT)
        if self.literals is None:
            return _PROBE.get(kind, "x")
        require(name in self.literals, "JMX_BINDING_SET")
        value = self.literals[name]
        require(isinstance(value, str), _VALUE)
        _literal(value)
        return value

    def expand(self, text: str, kind: str) -> str:
        require(len(text) <= _MAX_FIELD, LIMIT)
        chunks: list[str] = []
        end = length = 0
        for match in _SLOT.finditer(text):
            prefix = text[end:match.start()]
            _literal(prefix)
            value = self.slot(match[1], "argument_value" if kind == "path" and match.start()
                              else kind)
            length += len(prefix) + len(value)
            require(length <= _MAX_FIELD, LIMIT)
            chunks.extend((prefix, value))
            end = match.end()
        _literal(text[end:])
        require(length + len(text) - end <= _MAX_FIELD, LIMIT)
        return "".join((*chunks, text[end:]))


def container(node: ET.Element) -> None:
    require(not (node.text or "").strip(_SPACE) and not (node.tail or "").strip(_SPACE))
    require(len(node) <= _MAX_ROWS, LIMIT)


def _base(node: ET.Element, tag: str, allowed: set[str]) -> ET.Element:
    require(node.tag == tag and node.attrib.keys() <= allowed, "JMX_UNSUPPORTED_ATTRIBUTE")
    for value in node.attrib.values():
        require(isinstance(value, str) and len(value) <= 256, LIMIT)
        _literal(value)
    return ET.Element(tag, dict(node.attrib))


def _class(node: ET.Element, kind: str, guis: set[str]) -> None:
    require(node.get("testclass", kind) == kind and node.get("guiclass") in guis | {None},
            "JMX_UNSUPPORTED_CLASS")
    require(node.get("enabled", "true") in _BOOL, "JMX_INVALID_ENABLED")


def _valid_value(value: str, kind: str) -> None:
    if kind in _EMPTY:
        require(value in _EMPTY[kind], _VALUE)
    elif kind == "domain":
        require(len(value) <= 253 and all(_DNS.fullmatch(p) for p in value.split(".")), _VALUE)
    elif kind == "path":
        require(value.startswith("/") and not value.startswith("//")
                and " " not in value and "#" not in value, _VALUE)
    elif kind in {"port", "timeout"}:
        maximum = 65535 if kind == "port" else 2**31 - 1
        require(not value or (len(value) <= 10 and value.isdigit()
                              and 0 < int(value) <= maximum), _VALUE)
    elif kind == "header_name":
        require(bool(TOKEN.fullmatch(value)) and value.lower() not in MANAGED_HEADERS, _VALUE)
    elif kind == "variable":
        require(bool(NAME.fullmatch(value)), _VALUE)
    elif kind == "argument_name":
        require(bool(value) and value == value.strip(), _VALUE)


def _scalar(node: ET.Element, kind: str, state: State) -> ET.Element:
    dest = _base(node, "boolProp" if kind in {"off", "bool"} else "stringProp", {"name"})
    require(not len(node) and not (node.tail or "").strip(_SPACE))
    text = node.text or ""
    if kind in _SLOTS:
        text = state.expand(text, kind)
    else:
        _literal(text)
    _valid_value(text, kind)
    state.charge(len(text))
    dest.text = text
    return dest


def _record_row(kind: str, row: ET.Element, names: set[str], state: State) -> None:
    if kind == "RawArgument":
        require(not row.get("name"), "JMX_RAW_POST_SHAPE")
        return
    field_name = "Header.name" if kind == "Header" else "Argument.name"
    name = row.findtext(f"stringProp[@name='{field_name}']")
    require(name is not None)
    key = str(name).lower() if kind == "Header" else str(name)
    require(row.get("name", "") in {"", str(name)})
    if kind != "HTTPArgument":
        require(key not in names, "JMX_SCOPE_CONFLICT")
        names.add(key)
    if kind == "Argument":
        require(key not in state.udvs, "JMX_SCOPE_CONFLICT")
        state.udvs.add(key)
        require(len(state.udvs) <= _MAX_VARIABLES, LIMIT)


def _collection(node: ET.Element, kind: str, state: State) -> ET.Element:
    container(node)
    if kind == "RawArgument":
        require(len(node) == 1, "JMX_RAW_POST_SHAPE")
    dest = _base(node, "collectionProp", {"name"})
    names: set[str] = set()
    for row in node:
        container(row)
        new_row = _base(row, "elementProp", {"name", "elementType"})
        require(row.get("elementType") == ("HTTPArgument" if kind == "RawArgument" else kind),
                "JMX_UNSUPPORTED_CLASS")
        _fields(row, new_row, kind, state)
        _record_row(kind, new_row, names, state)
        dest.append(new_row)
    return dest


def _arguments(node: ET.Element, kind: str, state: State) -> ET.Element:
    container(node)
    dest = _base(node, "elementProp", {"name", "elementType", "guiclass", "testclass",
                                       "testname", "enabled"})
    require(node.get("elementType") == "Arguments", "JMX_UNSUPPORTED_CLASS")
    guis = {"ArgumentsPanel"} if kind == "Arguments" else {"ArgumentsPanel", "HTTPArgumentsPanel"}
    _class(node, "Arguments", guis)
    require(node.get("enabled", "true") == "true", "JMX_INVALID_ENABLED")
    _fields(node, dest, kind, state)
    return dest


def _prop(prop: ET.Element, kind: str, key: str, state: State, raw: bool) -> ET.Element:
    child_kind = _CONTAINERS.get((kind, key))
    if child_kind in {"Arguments", "HTTPArguments"}:
        return _arguments(prop, "RawArguments" if raw else child_kind, state)
    if child_kind is not None:
        return _collection(prop, child_kind, state)
    rule = _FIELDS.get(kind, {}).get(key)
    if key == "TestPlan.comments" and kind in GUI:
        rule = "literal"
    if rule is None:
        raise Rejected("JMX_FILE_DEPENDENCY" if "file" in key.lower() else "JMX_UNKNOWN_PROPERTY")
    return _scalar(prop, rule, state)


def _fields(node: ET.Element, dest: ET.Element, kind: str, state: State) -> None:
    seen: set[str] = set()
    raw = kind == HTTP and raw_post(node)
    for prop in node:
        key = prop.get("name", "")
        require(key not in seen, "JMX_DUPLICATE_PROPERTY")
        seen.add(key)
        dest.append(_prop(prop, kind, key, state, raw))
    require(_REQUIRED.get(kind, set()) <= seen, "JMX_REQUIRED_PROPERTY")
    if raw:
        require("HTTPsampler.Arguments" in seen and
                dest.findtext("*[@name='HTTPSampler.method']") == "POST", "JMX_RAW_POST_SHAPE")


def raw_post(elem: ET.Element) -> bool:
    return elem.findtext("boolProp[@name='HTTPSampler.postBodyRaw']") == "true"


def _media_type(manager: ET.Element) -> str:
    headers = {row.findtext("*[@name='Header.name']", "").lower():
               row.findtext("*[@name='Header.value']", "") for row in manager.findall(
                   "./collectionProp/elementProp")}
    require(not {"content-encoding", "content-transfer-encoding"}.intersection(headers),
            "JMX_RAW_POST_HEADERS")
    media = re.fullmatch(r'(application/(?:json|x-www-form-urlencoded))'
                         r'(?: *; *charset *= *(?:utf-8|"utf-8"))?',
                         headers.get("content-type", "").lower())
    if media is None:
        raise Rejected("JMX_RAW_POST_HEADERS")
    return media[1]


def check_raw_post(node: ET.Element, manager: ET.Element) -> None:
    """Only decoded single-line ASCII text; never transcode or regenerate the body."""
    media = _media_type(manager)
    selector = "./elementProp/collectionProp/elementProp/stringProp[@name='Argument.value']"
    body = node.findtext(selector)
    require(bool(body), "JMX_RAW_POST_BODY")
    if media == "application/json":
        try:
            value = json.loads(str(body), parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            raise Rejected("JMX_RAW_POST_BODY") from None
        require(isinstance(value, (dict, list)), "JMX_RAW_POST_BODY")
    else:
        token = r"(?:[a-zA-Z0-9._*~+-]|%[a-fA-F0-9]{2})"
        form = re.compile(token + "+=" + token + "*")
        require(all(form.fullmatch(part) for part in str(body).split("&")), "JMX_RAW_POST_BODY")


def _reject_constant(_: str) -> None:
    raise ValueError


def component(node: ET.Element, state: State) -> ET.Element:
    """Reconstruct a single component, including only grammar-checked property children."""
    kind = node.tag
    container(node)
    require(kind in GUI, "JMX_UNSUPPORTED_CLASS")
    dest = _base(node, kind, {"guiclass", "testclass", "testname", "enabled"})
    _class(node, kind, {GUI[kind]})
    _fields(node, dest, kind, state)
    return dest


def _shell(node: ET.Element, tag: str, gui: str) -> None:
    container(node)
    _base(node, tag, {"guiclass", "testclass", "testname", "enabled"})
    _class(node, tag, {gui})


def _fixed_properties(node: ET.Element, spec: dict[str, tuple[set[str], set[str]]],
                      required: set[str], *, skip: str | None = None) -> None:
    seen: set[str] = set()
    for prop in node:
        key = prop.get("name", "")
        require(key not in seen and (key in spec or key == skip), "JMX_CONTEXT_PROPERTY")
        seen.add(key)
        if key != skip:
            tags, values = spec[key]
            require(prop.attrib == {"name": key} and prop.tag in tags and not len(prop)
                    and not (prop.tail or "").strip(_SPACE) and (prop.text or "") in values,
                    "JMX_CONTEXT_PROPERTY")
    require(required <= seen, "JMX_CONTEXT_PROPERTY")


def equivalent_cookie_manager(node: ET.Element) -> None:
    """Five explicit properties, no defaults assumed, no seed rows or extra state."""
    _shell(node, "CookieManager", "CookiePanel")
    # rel/v5.5 AbstractTestElement.isEnabled() returns true on NullProperty.
    require(node.get("enabled", "true") == "true", "JMX_COOKIE_MANAGER")
    spec = {
        "CookieManager.cookies": ({"collectionProp"}, {""}),
        "CookieManager.clearEachIteration": ({"boolProp"}, {"true"}),
        "CookieManager.controlledByThreadGroup": ({"boolProp"}, {"false"}),
        "CookieManager.policy": ({"stringProp"}, {"standard"}),
        "CookieManager.implementation": (
            {"stringProp"}, {"org.apache.jmeter.protocol.http.control.HC4CookieHandler"}),
    }
    _fixed_properties(node, spec, set(spec))


_MAIN = "ThreadGroup.main_controller"
_THREAD_SPEC = {
    "ThreadGroup.on_sample_error": ({"stringProp"}, {"continue"}),
    "ThreadGroup.num_threads": ({"stringProp", "intProp"}, {"1"}),
    "ThreadGroup.ramp_time": ({"stringProp", "intProp"}, {"0", "1"}),
    "ThreadGroup.scheduler": ({"boolProp"}, {"false"}),
    "ThreadGroup.duration": ({"stringProp"}, {""}), "ThreadGroup.delay": ({"stringProp"}, {""}),
    "ThreadGroup.same_user_on_next_iteration": ({"boolProp"}, {"true"}),
}


def caller_thread(node: ET.Element) -> None:
    _shell(node, "ThreadGroup", "ThreadGroupGui")
    _fixed_properties(node, _THREAD_SPEC, {_MAIN, "ThreadGroup.num_threads"}, skip=_MAIN)
    loop = node.find(f"elementProp[@name='{_MAIN}']")
    if loop is None:
        raise Rejected("JMX_CALLER_LOOP")
    container(loop)
    _base(loop, "elementProp", {"name", "elementType", "guiclass", "testclass", "testname",
                                "enabled"})
    require(loop.get("elementType") == "LoopController" and loop.get("enabled", "true") == "true",
            "JMX_CALLER_LOOP")
    _class(loop, "LoopController", {"LoopControlPanel"})
    _fixed_properties(loop, {"LoopController.loops": ({"stringProp", "intProp"}, {"1"}),
                             "LoopController.continue_forever": ({"boolProp"}, {"false"})},
                      {"LoopController.loops"})


def module_labels(node: ET.Element) -> list[str]:
    _shell(node, "ModuleController", "ModuleControllerGui")
    require(len(node) == 1, "JMX_MODULE_SHAPE")
    path = node[0]
    container(path)
    require(path.tag == "collectionProp" and path.attrib == {"name": "ModuleController.node_path"}
            and 3 <= len(path) <= 64, "JMX_MODULE_SHAPE")
    labels = []
    for prop in path:
        _base(prop, "stringProp", {"name"})
        label = prop.text or ""
        require(bool(re.fullmatch(r"-?[0-9]{1,10}", prop.get("name", ""))) and not len(prop)
                and not (prop.tail or "").strip(_SPACE) and 0 < len(label) <= 256,
                "JMX_MODULE_SHAPE")
        _literal(label)
        labels.append(label)
    return labels


def omitted_listener(node: ET.Element) -> None:
    """Skip a recognized, output-only native listener; never copy its save configuration."""
    _shell(node, "ResultCollector", "ViewResultsFullVisualizer")
    require(node.get("guiclass") == "ViewResultsFullVisualizer", "JMX_EXTERNAL_SCOPE")
