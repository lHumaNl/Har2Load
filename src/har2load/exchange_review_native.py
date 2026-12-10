"""Reproduce the ordinary native-only target from pinned inputs, entirely in memory."""

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, replace
from hashlib import sha256
from typing import cast
from urllib.parse import urlsplit

from har2load import generation
from har2load.cookies import plan_initial_cookies
from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.exchange_review_scripts import verify_scripts
from har2load.exchange_review_xml import _obj, _objects, _prop, _require, _text
from har2load.generation_types import GENERATION_PROFILE, RequestPlan, TargetBuild
from har2load.jmeter import ARTIFACT
from har2load.jmeter_environment_services import Origin
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.runtime_planning import GenerationPlanner
from har2load.runtime_types import EXTENSION_RUNTIME_PROFILE, RUNTIME_PROFILE
from har2load.serialization import canonical_bytes
from har2load.service_aliases import UdvConfig
from har2load.workspace import WorkspaceSnapshot

type _Row = dict[str, JSONValue]
NATIVE_PRODUCERS = ("0.22.0a1", "0.22.0a2", "0.23.0a1", "0.23.0a2")
_DOMAIN = "HTTPSampler.domain"
_HOST_REF = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_]{0,63})Host\}")


def _aliases(root: ET.Element, plan: RequestPlan) -> dict[str, str]:
    requests = {r.id: r for r in plan.requests}
    defaults = root.findall("./hashTree/hashTree/ConfigTestElement[@guiclass='HttpDefaultsGui']")
    _require(len(defaults) == 1)
    inherited = _prop(defaults[0], _DOMAIN)
    aliases: dict[str, str] = {}
    for node in root.iter("HTTPSamplerProxy"):
        url = urlsplit(requests[_prop(node, EXCHANGE_PROPERTY)].url)
        origin = Origin.parse(url.scheme, url.netloc)
        key = f"{origin.scheme}://{origin.host}:{origin.port}"
        match = _HOST_REF.fullmatch(_prop(node, _DOMAIN) or inherited)
        if match is None:
            raise ValueError
        _require(aliases.setdefault(key, match[1]) == match[1])
    return aliases


def _config(target: _Row, root: ET.Element, plan: RequestPlan) -> UdvConfig | None:
    # Configs specify only alias names and panel membership. Never open a path
    # from a private report or accept its UDV values as model inputs.
    digest = target.get("udv_config_sha256")
    if digest is None:
        return None
    _require(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) is not None)
    groups: dict[str, list[str]] = {}
    for panel in root.findall("./hashTree/hashTree/Arguments"):
        name = panel.get("testname", "")
        if name.startswith("UDV "):
            label = name.removeprefix("UDV ")
            _require(label not in groups)
            groups[label] = [_prop(n, "Argument.name") for n in
                             panel.findall("collectionProp[@name='Arguments.arguments']/elementProp")]
    return UdvConfig(_aliases(root, plan), groups, _text(digest))


def _plan(snapshot: WorkspaceSnapshot, capture: Capture, grouping: Grouping,
          report: _Row) -> RequestPlan:
    scenario = snapshot.scenario
    plan = GenerationPlanner().build(capture, grouping, scenario)
    cookies = list(_objects(_obj(report["generation"])["initial_cookies"]))
    selectors = tuple(f"{c['source_exchange_id']}:/{c['source_area']}/cookies/{c['source_index']}"
                      for c in cookies)
    checks = report["extraction_checks"]  # Already rechecked against the capture.
    seeds = plan_initial_cookies(capture, selectors)
    _require(canonical_bytes(cast(JSONValue, cookies)) ==
             canonical_bytes([asdict(c) for c in seeds]))
    return replace(generation._environment_plan(plan, capture, scenario),
                   initial_cookies=seeds,
                   jmeter_ineligible_exports=generation._ineligible_exports(checks, plan),
                   jmeter_verified_pools=generation._verified_pools(checks))


def _render(plan: RequestPlan, scenario: _Row, target: _Row, root: ET.Element) -> TargetBuild:
    _require(target["sampler_label_policy"] in ("endpoint_v1", "endpoint_query_v1"))
    _require(target["json_extractor_requested"] == "native")
    _require(target["jmeter_argument_mode"] in ("raw", "editable", "auto"))
    return generation._target("jmeter", plan, scenario, None,
                              target["sampler_label_policy"] == "endpoint_query_v1",
                              _text(target["jmeter_argument_mode"]), True,
                              _config(target, root, plan), "native")


def _maps(base: _Row, built: TargetBuild, scenario: _Row, runtime: bool) -> list[JSONValue]:
    mappings = generation._mappings((built,))
    declared = [r for r in _objects(base["source_map"]) if r["target"] == "jmeter"]
    result = generation._parameter_map(declared, mappings, scenario,
                                       {"jmeter": "generated"}, runtime)
    return result + [m for m in mappings if not runtime or _obj(m)["kind"]
                     not in generation._RUNTIME_KINDS]


def verify_native(snapshot: WorkspaceSnapshot, capture: Capture, grouping: Grouping,
                  base: _Row, report: _Row, root: ET.Element) -> None:
    verify_scripts(snapshot.scenario, root)
    target = _obj(_obj(report["targets"])["jmeter"])
    plan = _plan(snapshot, capture, grouping, report)
    model = plan.runtime
    profile = (GENERATION_PROFILE if model is None else EXTENSION_RUNTIME_PROFILE
               if model.blocks or model.helpers else RUNTIME_PROFILE)
    _require(_obj(report["generation"])["profile"] == profile)
    built = _render(plan, snapshot.scenario, target, root)
    _require(built.status == "generated" and ARTIFACT in built.files)
    expected = {**built.metadata, "status": built.status, "files": [ARTIFACT]}
    _require(canonical_bytes(cast(JSONValue, expected)) == canonical_bytes(target))
    digest = _obj(_obj(report["generation"])["native_artifact_digests"])[ARTIFACT]
    if digest != sha256(built.files[ARTIFACT]).hexdigest():
        raise Har2LoadError("REVIEW_BOUND_FIELD_MISMATCH",
                            "Native artifact differs from the pinned model and options.", 3)
    actual: list[JSONValue] = [r for r in _objects(report["source_map"]) if r["target"] == "jmeter"]
    _require(canonical_bytes(actual) == canonical_bytes(
        _maps(base, built, snapshot.scenario, plan.runtime is not None)))
