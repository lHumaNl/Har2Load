"""Compose trusted 0.11 generator artifacts offline; not an importer for arbitrary JMX.

Recover only the generator's data declarations and require a full structural round trip
before moving anything. This checks even configuration that would otherwise be discarded
(notably the listener and the debug module paths). Never execute scripts or resolve paths.
"""

import base64
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from decimal import Decimal, DecimalException
from typing import Any, Never
from xml.parsers import expat

from har2load import jmeter, jmeter_extensions, jmeter_runtime, parameters, values
from har2load import jmeter_hosts as hosts
from har2load.cookies import NativeCookie
from har2load.domain import Har2LoadError, JSONValue
from har2load.generation_types import MAX_GENERATED_BYTES, NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter_shared_steps import Caller, add_parameters, lower_shared_steps
from har2load.runtime_types import RuntimePlan, RuntimeRequest, RuntimeSlot, RuntimeTemplate
from har2load.shared_steps import TF_LABEL, SharedBlock

_INVALID = "COMPOSE_JMX_INVALID"
_LIMIT = "COMPOSE_LIMIT"
_AUTHORED = "COMPOSE_AUTHORED_UNSUPPORTED"
_MIN_UCS, _MAX_UCS = 2, 16
_DEPTH, _NODES = 48, 128_000  # Per document, before appending the offending element.
_REGISTRY = re.compile(re.escape(jmeter_extensions.REGISTRY_PREFIX) + "[a-f0-9]{64}")
_COMMENTS = "TestPlan.comments"
_SECONDARY = re.compile(r"\$\{(host(?:[2-9]|[1-9][0-9]+))\}")
_ESCAPES = re.compile(r"\\\\|\\(?=\$\{)")
_DATA_ERRORS = (expat.ExpatError, ET.ParseError, KeyError, ValueError, TypeError, AttributeError,
                IndexError, RecursionError, OverflowError, DecimalException)
type _Pair = tuple[ET.Element, ET.Element]


def _reject(code: str = _INVALID) -> Never:
    raise Har2LoadError(code, "JMeter composition is blocked.", 3)


def _require(valid: bool, code: str = _INVALID) -> None:
    if not valid:
        _reject(code)


def _forbidden(*_: object) -> Never:
    _reject()


def _xml_builder(parser: expat.XMLParserType) -> ET.TreeBuilder:
    builder = ET.TreeBuilder()
    depth = count = 0

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal count, depth
        count, depth = count + 1, depth + 1
        _require(depth <= _DEPTH and count <= _NODES, _LIMIT)
        builder.start(tag, attrs)

    def end(tag: str) -> None:
        nonlocal depth
        builder.end(tag)
        depth -= 1

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = builder.data
    return builder


def _parse(data: bytes) -> ET.Element:
    parser = expat.ParserCreate("UTF-8")
    builder = _xml_builder(parser)
    parser.StartDoctypeDeclHandler = parser.CommentHandler = parser.ProcessingInstructionHandler = (
        _forbidden)
    parser.buffer_text = True
    parser.Parse(data, True)
    return builder.close()


def _pairs(branch: ET.Element) -> list[_Pair]:
    _require(branch.tag == "hashTree" and len(branch) % 2 == 0)
    pairs = list(zip(branch[::2], branch[1::2], strict=True))
    _require(all(tree.tag == "hashTree" for _, tree in pairs))
    return pairs


def _prop(node: ET.Element, name: str) -> str:
    item = node.find(f"*[@name='{name}']")
    if item is None:
        _reject()
    return item.text or ""


def _same(actual: ET.Element, expected: ET.Element) -> bool:
    text = actual.text
    if len(actual) and not (text or "").strip():
        text = None  # Allow layout whitespace only between properties, never inside literals.
    return (actual.tag == expected.tag and actual.attrib == expected.attrib
            and text == expected.text and not (actual.tail or "").strip()
            and len(actual) == len(expected) and all(
                _same(a, b) for a, b in zip(actual, expected, strict=True)))


def _cookie(node: ET.Element) -> NativeCookie:
    def value(key: str) -> str:
        return _prop(node, "Cookie." + key)

    # These provenance-only fields and HttpOnly are not serialized by JMeter.
    return NativeCookie(node.attrib["testname"], value("value"), value("domain"), value("path"),
                        value("secure") == "true", False, None, value("domain_specified") == "true",
                        value("path_specified") == "true", "", "", 0)


def _static_aliases(root: ET.Element) -> dict[str, str]:
    entries = root.findall("./hashTree/TestPlan/elementProp/collectionProp/elementProp")
    _require(0 < len(entries) <= jmeter.MAX_REQUESTS)
    result: dict[str, str] = {}
    for entry in entries:
        name, value = _prop(entry, "Argument.name"), _prop(entry, "Argument.value")
        # Bound every host before copying into potentially many reconstructed request URLs.
        _require(name not in result and hosts.canonical_authority(value) == value)
        result[name] = value
    return result


def _static_domain(node: ET.Element, aliases: dict[str, str] | None) -> str:
    domain = _prop(node, hosts.DOMAIN)
    if aliases is None:
        return domain
    alias = hosts.MAIN
    if domain:
        match = _SECONDARY.fullmatch(domain)
        if match is None:
            _reject()
        alias = match[1]
    canonical = aliases[alias]  # Exact generator alias only; no expression evaluation.
    original = node.find(f"stringProp[@name='{hosts.ORIGINAL}']")
    if original is None:
        return canonical
    spelling = original.text or ""
    _require(spelling != canonical and hosts.canonical_authority(spelling) == canonical)
    return spelling


def _native_request(node: ET.Element, branch: ET.Element, group: str, runtime: bool,
                    aliases: dict[str, str] | None
                    ) -> NativeRequest:
    method = _prop(node, "HTTPSampler.method")
    identifier = _prop(node, _COMMENTS)
    if runtime:
        # Runtime emits a constant invalid URL and builds the real fields from cfg.request.
        return NativeRequest(identifier, group, method, "https://example.invalid/",
                             (("Content-Type", "text/plain"),))
    port = _prop(node, "HTTPSampler.port")
    address = (_prop(node, "HTTPSampler.protocol") + "://" + _static_domain(node, aliases)
               + (":" + port if port else "") + _prop(node, "HTTPSampler.path"))
    headers = tuple((_prop(h, "Header.name"), _prop(h, "Header.value"))
                    for h in branch.findall(".//elementProp[@elementType='Header']"))
    body = node.find(".//elementProp[@elementType='HTTPArgument']")
    return NativeRequest(identifier, group, method, address, headers,
                         None if body is None else _prop(body, "Argument.value").encode())


def _steps(root: ET.Element, runtime: bool, defaults: bool
           ) -> Iterator[tuple[NativeGroup, list[NativeRequest]]]:
    branch = root[0][1]
    aliases = _static_aliases(root) if defaults and not runtime else None
    for i, (step, subtree) in enumerate(_pairs(branch)[2 + int(defaults):-1], 1):
        _require(step.tag == "TestFragmentController")
        gid, label = _prop(step, _COMMENTS), step.attrib["testname"].removeprefix(f"TF_{i}_")
        [(_, samplers)] = _pairs(subtree)
        requests = [_native_request(node, children, gid, runtime, aliases)
                    for node, children in _pairs(samplers)]
        yield NativeGroup(gid, label, tuple(r.id for r in requests)), requests


def _initials(root: ET.Element) -> dict[str, str]:
    entries = root.findall("./hashTree/TestPlan/elementProp/collectionProp/elementProp")
    return {_prop(e, "Argument.name"): _ESCAPES.sub(lambda m: m[0][1:],
            _prop(e, "Argument.value")) for e in entries}


def _config(node: ET.Element, *, host_defaults: bool = False) -> dict[str, Any]:
    script = jmeter_runtime.HOST_DEFAULTS_SCRIPT if host_defaults else jmeter_runtime.SCRIPT
    _require(_prop(node, "script") == script)
    text = base64.b64decode(_prop(node, "parameters"), validate=True).decode("ascii")
    values._depth_check(text)
    config: dict[str, Any] = json.loads(text)
    ext = config["extensions"]
    _require(ext["blocks"] == [] and ext["helpers"] == [], _AUTHORED)
    _require(_REGISTRY.fullmatch(ext["registry_key"]) is not None)
    return config


def _variable(record: dict[str, Any], initials: dict[str, str]) -> dict[str, JSONValue]:
    source = record["source"]
    _require(source["kind"] != "agent_code", _AUTHORED)
    if source["kind"] == "external" and source["key"] in initials:
        source["initial_value"] = initials[source["key"]]
    if source.get("generator") == "integer":
        for key in ("minimum", "maximum"):
            source[key] = int(source[key])
    if source.pop("numeric", False):
        text = source["value"]
        number = Decimal(text)
        source["value"] = number if str(number) == text else float(text)
    return parameters._record("variable", record, stored="change_id" in record)


def _extractor(record: dict[str, Any]) -> dict[str, JSONValue]:
    occurrence = record.pop("occurrence")
    if record["cardinality"] == "occurrence":
        record["occurrence"] = int(occurrence)
    record["selector"].pop("tokens", None)
    return parameters._record("extractor", record, stored="change_id" in record)


def _template(data: dict[str, Any]) -> RuntimeTemplate:
    parts = data["parts"]
    _require(isinstance(parts, list) and
             all(isinstance(p, str) or isinstance(p, dict) and
                 all(isinstance(v, str) for v in p.values()) for p in parts))
    return RuntimeTemplate(tuple(part if isinstance(part, str) else RuntimeSlot(**part)
                                 for part in parts))


def _request(data: dict[str, Any]) -> RuntimeRequest:
    _require(isinstance(data["id"], str) and isinstance(data["headers"], list))
    _require(all(isinstance(name, str) for name, _ in data["headers"]))
    return RuntimeRequest(data["id"], _template(data["url"]),
                          tuple((key, _template(value)) for key, value in data["headers"]),
                          None if data["body"] is None else _template(data["body"]))


def _runtime(root: ET.Element, host_defaults: bool) -> RuntimePlan | None:
    _require(root.find(".//SetupThreadGroup") is None, _AUTHORED)
    init = root.find(".//JSR223Sampler")
    if init is None:
        return None
    cfg, initials = _config(init), _initials(root)
    _require(len(cfg["variables"]) <= parameters.MAX_VARIABLES and
             len(cfg["extractors"]) <= parameters.MAX_EXTRACTORS, _LIMIT)
    variables = tuple(_variable(v, initials) for v in cfg["variables"])
    extractors = tuple(_extractor(e) for e in cfg["extractors"])
    requests = tuple(_request(_config(n, host_defaults=host_defaults)["request"])
                     for n in root.iter("JSR223PreProcessor"))
    for n in root.iter("JSR223PostProcessor"):
        _config(n)  # Refuse authored declarations even if present only in a later event.
    key = cfg["extensions"]["registry_key"]
    return RuntimePlan(variables, extractors, requests,
                       extension_namespace=key.removeprefix(jmeter_extensions.REGISTRY_PREFIX))


def _verify(root: ET.Element, expected: bool | None,
            scalar: bool | None) -> tuple[ET.Element, RequestPlan]:
    defaults = root[0][1][0].tag == "ConfigTestElement"
    _require(expected is None or defaults is expected)
    runtime = _runtime(root, defaults)
    _require(scalar is None or (runtime is not None) is scalar)
    groups, lists = zip(*_steps(root, runtime is not None, defaults), strict=True)
    requests = tuple(r for step in lists for r in step)
    cookies = tuple(_cookie(c) for c in root.findall(".//elementProp[@elementType='Cookie']"))
    plan = RequestPlan(requests, groups, runtime=runtime, initial_cookies=cookies)
    result = jmeter.JMeterGenerator(host_defaults=defaults).generate(plan)
    _require(result.status == "generated" and
             _same(root, ET.fromstring(result.files[jmeter.ARTIFACT])))
    if defaults:
        # Move only plain, regenerated generator components after full input verification.
        legacy = jmeter.JMeterGenerator().generate(plan)
        _require(legacy.status == "generated")
        root = ET.fromstring(legacy.files[jmeter.ARTIFACT])
    return root, plan


def _input_name(label: str, key: str) -> str:
    # The checked original model keys/names have no dots. Every external read is remapped.
    return f"har2load.input.{label}.{key}"


def _relocate_keys(root: ET.Element, label: str) -> None:
    for node in root.iter():
        if not node.tag.startswith("JSR223"):
            continue
        cfg = _config(node)
        sources = [v["source"] for v in cfg["variables"] if v["source"]["kind"] == "external"]
        if sources:
            for source in sources:
                source["key"] = _input_name(label, source["key"])
            encoded = jmeter_runtime._encode_configuration(cfg, MAX_GENERATED_BYTES)
            for child in node:
                if child.get("name") == "parameters":
                    child.text = encoded


def _debug(debug: ET.Element, cookie: _Pair, plan: ET.Element, label: str) -> None:
    modules = _pairs(debug)
    debug[:] = list(cookie)
    if modules[0][0].tag == "JSR223Sampler":
        init = modules.pop(0)
        debug.extend(init)
        entries = plan.findall("elementProp/collectionProp/elementProp")
        add_parameters(init[1], [(_input_name(label, _prop(e, "Argument.name")),
                                  _prop(e, "Argument.value")) for e in entries])
    module, children = modules[0]
    module.set("testname", "MC_" + label)
    module[0][2].text = label
    debug.extend((module, children, *modules[-1]))


def _uc(root: ET.Element, label: str, output: ET.Element, plan: RequestPlan) -> Caller:
    _relocate_keys(root, label)
    cookie, (group, debug), *steps, _ = _pairs(root[0][1])
    group.set("testname", "DebugTG_" + label)
    output.extend((group, debug))
    _debug(debug, cookie, root[0][0], label)
    _, wrapped = jmeter._component(output, "TestFragmentController", "TestFragmentControllerGui",
                                   label)
    for fragment, contents in steps:
        fragment.tag = "GenericController"
        fragment.attrib.update(testclass=fragment.tag, guiclass="LogicControllerGui")
        wrapped.extend((fragment, contents))
    return Caller(plan, wrapped, debug)


def _append_input(ordinal: int, label: str, data: bytes, output: ET.Element,
                  expected: bool | None, scalar: bool | None) -> tuple[ET.Element, Caller]:
    try:
        root, plan = _verify(_parse(data), expected, scalar)
        return root, _uc(root, label, output, plan)
    except Har2LoadError as error:
        code = error.code if error.code.startswith("COMPOSE_") else _INVALID
    except (jmeter._Rejected, jmeter_runtime.RuntimeRejected):
        code = _LIMIT
    except _DATA_ERRORS:
        code = _INVALID
    raise Har2LoadError(code, f"JMeter composition is blocked for UC input #{ordinal}.", 3)


def _compose(inputs: list[tuple[str, bytes]], blocks: tuple[SharedBlock, ...],
             host_defaults: bool, source_layouts: tuple[bool, ...] | None,
             source_scalars: tuple[bool, ...] | None) -> bytes:
    _require(_MIN_UCS <= len(inputs) <= _MAX_UCS)
    _require(all(isinstance(data, bytes) for _, data in inputs))
    _require(sum(len(data) for _, data in inputs) <= MAX_GENERATED_BYTES, _LIMIT)
    _require(all(TF_LABEL.fullmatch(s) for s, _ in inputs) and
             len({s.lower() for s, _ in inputs}) == len(inputs))
    for claims in (source_layouts, source_scalars):
        _require(claims is None or (len(claims) == len(inputs) and all(type(v) is bool
                                                                      for v in claims)))
    output = ET.Element("hashTree")
    callers: dict[str, Caller] = {}
    for ordinal, (label, data) in enumerate(inputs, 1):
        expected = None if source_layouts is None else source_layouts[ordinal - 1]
        scalar = None if source_scalars is None else source_scalars[ordinal - 1]
        root, caller = _append_input(ordinal, label, data, output, expected, scalar)
        if blocks or host_defaults:
            callers[label] = caller
    return _finish(root, output, callers, blocks, host_defaults)


def _finish(root: ET.Element, output: ET.Element, callers: dict[str, Caller],
            blocks: tuple[SharedBlock, ...], host_defaults: bool) -> bytes:
    plan = root[0][0]
    del plan[2][0][:]  # Confirmed 0.11 TestPlan.user_defined_variables/Arguments.arguments.
    del plan[3:]  # 0.11 private UDV instructions refer to the old, global plan.
    if host_defaults:
        hosts.lower(plan, output, ((uc.wrapped, uc.plan) for uc in callers.values()))
    if blocks:
        lower_shared_steps(output, callers, blocks)
    output.extend(_pairs(root[0][1])[-1])
    root[0][1] = output
    try:
        return jmeter._serialize(root)
    except jmeter._Rejected:
        if count := len(blocks):
            raise Har2LoadError("COMPOSE_SHARED_LIMIT",
                                f"Composition exceeds the output limit after block #{count}.",
                                3) from None
        raise


def compose_jmx(inputs: list[tuple[str, bytes]], *, shared_steps: tuple[SharedBlock, ...] = (),
                host_defaults: bool = False, source_layouts: tuple[bool, ...] | None = None,
                source_scalars: tuple[bool, ...] | None = None) -> bytes:
    """Return a complete private JMX or a value-free exit-3 error; performs no I/O."""
    try:
        return _compose(inputs, shared_steps, host_defaults, source_layouts, source_scalars)
    except hosts.HostLayoutRejected as error:
        _reject(str(error).replace("JMETER_", "COMPOSE_", 1))
    except Har2LoadError as error:
        if error.code.startswith("COMPOSE_"):
            raise
    except (jmeter._Rejected, jmeter_runtime.RuntimeRejected):
        _reject(_LIMIT)
    except _DATA_ERRORS:
        pass
    _reject()
