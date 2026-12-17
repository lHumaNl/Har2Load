"""Bounded dual-target artifact preparation and private manifest-last publication.

Rendering is not native validation or replay. A blocked target never leaves a
partial native file, but the other target and diagnostic reports can be published.
"""

import hashlib
import re
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import cast

from har2load import __version__
from har2load.cookies import COOKIE_POLICY, plan_initial_cookies
from har2load.domain import Capture, Diagnostic, Grouping, Har2LoadError, JSONValue
from har2load.extension_runtime import capability_diagnostics
from har2load.extensions import TargetExtensions
from har2load.generation_types import GENERATION_PROFILE, RequestPlan, TargetBuild
from har2load.jmeter import JMeterGenerator
from har2load.loadrunner import LoadRunnerGenerator
from har2load.presentation import record
from har2load.reporting import ReportArtifact, ReportBuilder, ReportPublisher
from har2load.response_headers import RESPONSE_HEADER_POLICY, header_diagnostics
from har2load.runtime_planning import GenerationPlanner
from har2load.runtime_sources import GENERATOR_POLICY, INPUT_POLICY, source_diagnostics
from har2load.runtime_types import (
    EXTENSION_RUNTIME_PROFILE,
    RUNTIME_PROFILE,
    RUNTIME_STATUS_POLICY,
    RuntimeSlot,
)
from har2load.serialization import canonical_bytes
from har2load.service_aliases import UdvConfig, load_config
from har2load.workspace import WorkspaceSnapshot

TARGETS = ("jmeter", "loadrunner")
_FILES = {"jmeter/scenario.jmx", "loadrunner/Action.c", "loadrunner/globals.h",
          "loadrunner/vuser_init.c", "loadrunner/vuser_end.c", "loadrunner/README.txt",
          "loadrunner/native_inputs.prm"}
_INPUT_TABLE = re.compile(r"loadrunner/data/input_[0-9a-f]{64}\.dat")
_PARAMETER_KINDS = {"variable", "initialize", "reset", "extractor", "binding"}
_RUNTIME_KINDS = _PARAMETER_KINDS | {
    "code_block", "reset_outputs", "helper_definition", "helper_call",
}


def _map_key(row: dict[str, JSONValue]) -> tuple[str, str, str, str]:
    return (cast(str, row["target"]), cast(str, row["kind"]), cast(str, row["entity_id"]),
            cast(str, row.get("helper_id", "")) if row["kind"] == "helper_call" else "")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _objects(value: JSONValue) -> list[dict[str, JSONValue]]:
    return cast(list[dict[str, JSONValue]], value)


def _host_decision(row: JSONValue) -> bool:
    return (isinstance(row, dict) and row.get("kind") == "managed_header_omitted"
            and cast(str, row["name"]).lower() == "host")


def _environment_plan(plan: RequestPlan, capture: Capture, scenario: dict[str, JSONValue]
                      ) -> RequestPlan:
    """Reintroduce only transport Host fields eligible for environment lowering."""
    hosts: dict[str, list[str]] = {}
    placement: dict[str, tuple[str, int]] = {}
    exchanges = {ex.id: ex for ex in capture.exchanges}
    for row in plan.decisions:
        if not isinstance(row, dict) or not _host_decision(row) or row.get("connection_nominated"):
            continue
        entity = cast(str, row["exchange_id"])
        request = cast(dict[str, JSONValue], cast(dict[str, JSONValue],
                                                  exchanges[entity].raw)["request"])
        header = _objects(request["headers"])[cast(int, row["index"])]
        hosts.setdefault(entity, []).append(cast(str, header["value"]))
        placement[entity] = cast(str, header["name"]), cast(int, row["retained_before"])
    parameters = cast(dict[str, JSONValue], scenario.get("parameters", {}))
    names = frozenset(cast(str, row["name"]) for row in _objects(parameters.get("variables", [])))
    return replace(plan, jmeter_captured_hosts={k: tuple(v) for k, v in hosts.items()},
                   jmeter_reserved_names=names, jmeter_host_placement=placement)


def _decisions(plan: RequestPlan, builds: tuple[TargetBuild, ...], environment: bool
               ) -> list[JSONValue]:
    result: list[JSONValue] = []
    for row in plan.decisions:
        if environment and isinstance(row, dict) and _host_decision(row):
            disposition: dict[str, JSONValue] = {
                b.target: ("not_generated" if not b.files else "connection_nominated_omitted"
                           if row.get("connection_nominated") else "environment_header"
                           if b.target == "jmeter" else "native_managed") for b in builds
            }
            row = {**row, "stage": "materialization", "target_disposition": disposition}
        result.append(row)
    return result


def _map_error() -> Har2LoadError:
    return Har2LoadError("GENERATION_MAP_INVALID", "Artifact mapping is inconsistent.", 3)


def _valid_locator(row: dict[str, JSONValue]) -> bool:
    locator = row.get("locator")
    if not isinstance(locator, dict):
        return False
    if row.get("target") == "jmeter":
        path, kind = locator.get("component_path"), locator.get("element_type")
        return (isinstance(path, list) and bool(path)
                and all(isinstance(item, str) and bool(item) for item in path)
                and isinstance(kind, str) and bool(kind))
    if row.get("target") == "loadrunner":
        return all(isinstance(locator.get(k), str) and bool(locator[k])
                   for k in ("marker", "function"))
    return False


def _validate_runtime_maps(
    baseline: list[dict[str, JSONValue]], mappings: list[JSONValue], statuses: dict[str, JSONValue],
) -> None:
    expected = {_map_key(r) for r in baseline
                if r["kind"] in _RUNTIME_KINDS and r["disposition"] != "removed"
                and statuses.get(cast(str, r["target"])) == "generated"}
    # Direct exports are born at their producer. No startup or reset component exists.
    expected = {key for key in expected if key[:2] != ("jmeter", "reset")}
    seen: set[tuple[str, str, str, str]] = set()
    for row in _objects(mappings):
        if row["kind"] not in _RUNTIME_KINDS:
            continue
        key = _map_key(row)
        if key not in expected or key in seen or not _valid_locator(row):
            raise _map_error()
        seen.add(key)
    if seen != expected:
        raise _map_error()


def _direct_exports(mappings: list[JSONValue]) -> set[str]:
    return {cast(str, row["entity_id"]) for row in _objects(mappings)
            if row.get("target") == "jmeter" and row.get("kind") == "variable"
            and isinstance(loc := row.get("locator"), dict)
            and loc.get("element_type") in ("JSONPostProcessor", "BoundaryExtractor",
                                             "RegexExtractor", "JMESPathExtractor")}


def _json_consumers(plan: RequestPlan) -> set[str]:
    return {p.variable_id for r in plan.runtime.requests if r.body for p in r.body.parts
            if isinstance(p, RuntimeSlot) and p.encoding in ("json", "inner_json")
            } if plan.runtime else set()


def _ineligible_exports(checks: JSONValue, plan: RequestPlan) -> frozenset[str]:
    # A recorded ID is evidence, not a guarantee about future responses. Do not select
    # the direct text profile when this very capture already needs conversion/validation.
    from har2load.jmeter_native_runtime import path_token
    from har2load.runtime_types import MAX_RUNTIME_VALUE_BYTES

    json_ids = _json_consumers(plan)
    path_ids = {p.variable_id for r in plan.runtime.requests for p in r.url.parts
                if isinstance(p, RuntimeSlot) and p.encoding == "path"} if plan.runtime else set()
    tokens = {p.variable_id for r in plan.runtime.requests for p in r.url.parts
              if isinstance(p, RuntimeSlot) and p.unreserved} if plan.runtime else set()
    single_ids = path_ids | tokens
    return frozenset(identifier for row in _objects(checks)
                     if isinstance(identifier := row.get("variable_id"), str)
                     and (row.get("status") not in ("matched", "partial") or
                          identifier in single_ids and row.get("selection_policy") is not None or
                          identifier in tokens and not re.fullmatch(
                              r"[A-Za-z0-9._~-]+", str(row.get("value") or "")) or
                          isinstance(value := row.get("value"), str) and (
                              len(value.encode("utf-8")) > MAX_RUNTIME_VALUE_BYTES or
                              identifier in path_ids and not path_token(value) or
                              identifier in json_ids and
                              any(ch in '"\\' or ord(ch) < 32 for ch in value))))


def _verified_pools(checks: JSONValue) -> dict[str, str]:
    return {identifier: str(policy) for row in _objects(checks)
            if isinstance(identifier := row.get("variable_id"), str)
            and (policy := row.get("selection_policy")) in ("random_one", "all_concat")
            and (row.get("status") == "matched" or
                 row.get("status") == "partial" and policy == "random_one")
            and row.get("value_selected") is False
            and row.get("value") is None and type(n := row.get("match_count")) is int and n > 0}


def _target(
    name: str, plan: RequestPlan, scenario: dict[str, JSONValue], host_layout: str | None,
    include_query: bool, argument_mode: str, har_order: bool,
    config: UdvConfig | None, json_extractor: str,
) -> TargetBuild:
    extensions = cast(
        dict[str, JSONValue], scenario.get("target_extensions", TargetExtensions.empty())
    )
    parameters = cast(dict[str, JSONValue], scenario.get("parameters", {
        "variables": [], "extractors": [], "bindings": [],
    }))
    diagnostics = [replace(d, target=name) for d in plan.diagnostics]
    diagnostics.extend(d for d in TargetExtensions.diagnostics(extensions, parameters)
                       if d.target == name and d.severity == "error")
    if plan.runtime is not None:
        diagnostics.extend(capability_diagnostics(plan.runtime, name))
        diagnostics.extend(source_diagnostics(plan.runtime, name))
        diagnostics.extend(header_diagnostics(plan.runtime, name))
    if name == "jmeter" and not har_order:
        diagnostics.append(Diagnostic("JMETER_HAR_ORDER_REQUIRED", "error",
            "Workspace order differs from HAR order. Import the original HAR into a fresh "
            "workspace and review changes before JMeter generation.", target=name))
    prepared = replace(plan, diagnostics=tuple(diagnostics))
    if name != "jmeter":
        return LoadRunnerGenerator().generate(prepared)
    prepared = replace(prepared, jmeter_layout=cast(dict[str, JSONValue] | None,
                                                     scenario.get("jmeter_layout")))
    if host_layout is None:
        built = JMeterGenerator(include_query=include_query, argument_mode=argument_mode,
                                environment_aliases=config.aliases if config else {},
                                udv_groups=config.groups if config else None,
                                json_extractor=json_extractor).generate(prepared)
        return replace(built, metadata={**built.metadata, "host_layout_requested": "grouped_udv",
            "host_layout_fallback": None, "udv_config_sha256": config.sha256 if config else None,
            "host_layout": "grouped_udv" if built.files else "not_generated"})
    enabled = host_layout != "literal"
    def render(defaults: bool) -> TargetBuild:
        return JMeterGenerator(host_defaults=defaults, include_query=include_query,
                               argument_mode=argument_mode).generate(prepared)

    built = render(enabled)
    refusal = next((d.code for d in built.diagnostics
                    if d.code.startswith("JMETER_HOST_DEFAULTS_")), None)
    if not built.files and host_layout == "auto" and refusal:
        enabled = False
        built = render(False)
    return replace(built, metadata={**built.metadata, "host_layout_requested": host_layout,
                                    "host_layout_fallback": refusal if not enabled else None,
                                    "host_layout": ("defaults" if enabled else "literal")
                                    if built.files else "not_generated"})


def _mappings(builds: tuple[TargetBuild, ...]) -> list[JSONValue]:
    rows: list[JSONValue] = []
    for build in builds:
        digests = {path: _hash(data) for path, data in build.files.items()}
        for source in build.source_map:
            path = cast(str, source["artifact"])
            if path not in build.files or not _valid_locator({**source, "target": build.target}):
                raise _map_error()
            rows.append({**source, "target": build.target, "status": "generated",
                         "artifact_sha256": digests[path]})
    return rows


def _parameter_map(
    baseline: list[dict[str, JSONValue]], mappings: list[JSONValue], scenario: dict[str, JSONValue],
    statuses: dict[str, JSONValue], runtime: bool = False,
) -> list[JSONValue]:
    result: list[JSONValue] = []
    parameters = cast(dict[str, JSONValue], scenario.get("parameters", {"bindings": []}))
    bindings = {item["id"]: item for item in _objects(parameters["bindings"])}
    if runtime:
        _validate_runtime_maps(baseline, mappings, statuses)
    requests = {(item["target"], item["entity_id"]): item for item in _objects(mappings)
                if item["kind"] == "request"}
    implementations = {_map_key(item): item
                       for item in _objects(mappings)}
    for row in baseline:
        target = cast(str, row["target"])
        if statuses.get(target) != "generated" or row["disposition"] == "removed":
            result.append(row if row["disposition"] == "removed" else {
                **row, "reason": "Target blocked" if statuses.get(target) == "blocked"
                else "Target not requested",
            })
            continue
        if runtime:
            if target == "jmeter" and row["kind"] == "reset":
                result.append({**row, "status": "not_emitted", "disposition": "no_explicit_reset",
                               "artifact": None, "locator": None,
                               "reason": "No generated reset in the native-only JMeter plan"})
                continue
            implementation = implementations.get(_map_key(row))
            if implementation is None:
                raise Har2LoadError("GENERATION_MAP_INVALID",
                                   "Runtime declaration has no artifact mapping.", 3)
            result.append({**row, **implementation, "disposition": "runtime_emitted",
                           "declaration_disposition": row["disposition"],
                           "reason": ("Declared helper access emitted; source calls unverified"
                                      if row["kind"] == "helper_call" else
                                      "Runtime action emitted; native behavior unverified")})
            continue
        if row["kind"] == "binding":
            binding = bindings[row["entity_id"]]
            request = requests[(target, binding["exchange_id"])]
            result.append({**row, "status": "generated", "disposition": "constant_materialized",
                "artifact": request["artifact"], "artifact_sha256": request["artifact_sha256"],
                "locator": request["locator"], "binding_location": binding["location"],
                "reason": "Literal value materialized in this request component"})
        else:
            result.append({**row, "status": "not_emitted", "artifact": None, "locator": None,
                "disposition": "unused" if row["disposition"] == "unused" else "constant_folded",
                "reason": "Immutable literal folded; no runtime variable/lifecycle action emitted"})
    return result


def _header_policies(document: dict[str, JSONValue]) -> dict[str, JSONValue]:
    policies: dict[str, JSONValue] = {}
    for name, value in cast(dict[str, JSONValue], document["targets"]).items():
        target = cast(dict[str, JSONValue], value)
        if target.get("status") == "generated" and (policy := target.get("response_header_policy")):
            policies[name] = policy
    return policies


def _runtime_report(document: dict[str, JSONValue], statuses: dict[str, JSONValue]) -> None:
    target_statuses = {target: statuses.get(target, "not_requested") for target in TARGETS}
    parameters = cast(dict[str, JSONValue], document["parameters"])
    extractors = {item["id"]: item for item in _objects(parameters["extractors"])}
    direct = _direct_exports(cast(list[JSONValue], document["source_map"]))
    input_definitions: dict[str, list[JSONValue]] = {}
    for variable in _objects(document["variables"]):
        declaration = cast(dict[str, JSONValue], variable["declaration"])
        source = cast(dict[str, JSONValue], declaration["source"])
        if source["kind"] == "external" and "initial_value" in source:
            input_definitions.setdefault(cast(str, source["key"]), []).append(variable["id"])
    for variable in _objects(document["variables"]):
        for key in ("lifecycle", "failure_policy"):
            section = cast(dict[str, JSONValue], variable[key])
            section["runtime_implementation"] = "target_specific"
            section["target_implementations"] = target_statuses.copy()
        failure = cast(dict[str, JSONValue], variable["failure_policy"])
        failure.update({"failure_wire_policy": "error_marker_json_string_v1",
                        "marker": "ERROR_" + cast(str, cast(dict[str, JSONValue],
                                                           variable["declaration"])["name"]),
                         "marker_is_typed_success": False, "stale_value_reuse": "forbidden",
                         "native_status_policy": RUNTIME_STATUS_POLICY})
        declaration = cast(dict[str, JSONValue], variable["declaration"])
        source = cast(dict[str, JSONValue], declaration["source"])
        formation = cast(dict[str, JSONValue], variable["formation"])
        if source["kind"] == "external":
            definitions = input_definitions.get(cast(str, source["key"]), [])
            formation["native_input"] = {
                "key": source["key"], "policy": INPUT_POLICY,
                "initial_value_present": bool(definitions),
                "initial_definition_variable_ids": list(definitions),
                "missing_input_policy": "target_specific", "resolution": "not_run",
                "custom_runtime_json_file": False,
            }
        elif source["kind"] == "generated":
            formation["native_generator"] = {
                "policy": GENERATOR_POLICY, "evaluation": "declared_initialization_event",
                "per_binding_regeneration": False, "runtime_value": "not_generated",
                "security_token_guarantee": False, "cross_target_identical_stream": False,
            }
        elif source["kind"] == "extracted":
            extractor = extractors[source["extractor_id"]]
            if extractor.get("cardinality") == "all_concat":
                failure.update(marker=None, failure_wire_policy="native_concat",
                               stale_value_reuse="possible_on_native_failure")
            if variable["id"] in direct:
                failure["stale_value_reuse"] = "target_specific"
                failure["jmeter"] = {"policy": "native_main_sample_default",
                                     "skipped_producer": "unchanged_or_absent",
                                     "source_type_checked": False}
                selector = cast(dict[str, JSONValue], extractor["selector"])
                if "variable_id" in selector:
                    cast(dict[str, JSONValue], failure["jmeter"]).update(
                        policy="native_variable_scope_default",
                        input_variable_id=selector["variable_id"])
                cast(dict[str, JSONValue], variable["lifecycle"])[
                    "jmeter_reset_implementation"] = "not_emitted"
                if extractor.get("cardinality") == "random_one":
                    formation["jmeter_selection"] = {
                        "policy": "random_one", "match_number": 0,
                        "draw_at": "producer_execution", "preparation_selected_value": False}
                elif extractor.get("cardinality") == "all_concat":
                    export = cast(str, declaration["name"])
                    formation["jmeter_selection"] = {
                        "policy": "all_concat", "match_number": -1, "compute_concat": True,
                        "reference_name": export.removesuffix("_ALL"), "export_name": export,
                        "format": "comma_joined_text", "preparation_selected_value": False}
                    failure["jmeter"] = {"policy": "native_concat", "no_matches": "empty_string",
                                         "empty_or_invalid_response": "unchanged_or_absent",
                                         "skipped_producer": "unchanged_or_absent"}
            if extractor["area"] == "response_headers":
                policies = _header_policies(document)
                formation["native_header"] = {
                    "policy": next(iter(policies.values())) if len(policies) == 1
                    else "target_specific", "target_policies": policies,
                    "producer_exchange_id": extractor["exchange_id"],
                    "refresh": "declared_producer_attempt", "har_parity": "unverified",
                    "cookie_jar_used": False, "automatic_refresh_inference": False,
                    "value_type": "string", "native_validation": "not_run",
                }
        if target_statuses["jmeter"] == "generated":
            lifecycle = cast(dict[str, JSONValue], variable["lifecycle"])
            lifecycle["jmeter_reset_implementation"] = "not_emitted"
            failure.update(stale_value_reuse="target_specific",
                           native_status_policy="target_specific",
                           failure_wire_policy="target_specific")
            if source["kind"] == "agent_code":
                failure.update(marker=None, jmeter={"policy": "author_managed"})
            elif source["kind"] in ("external", "literal"):
                failure.update(marker=None, jmeter={"policy": "native_udv"})
                lifecycle["jmeter_initialize"] = "test_plan_udv_at_startup"
    for item in _objects(document["external_inputs"]):
        source = cast(dict[str, JSONValue], item["declaration"])
        supplied = bool(input_definitions.get(cast(str, source["key"])))
        item["instructions"] = (
            ("Explicit initial configuration is supplied for this shared input key. "
             "For generated targets, edit UDV Secrets or UDV Inputs in JMeter or integrate "
             "native_inputs.prm/data files into a real VuGen project and edit its parameters. "
             if supplied else
             "No explicit initial configuration is supplied for this shared input key. "
             "JMeter generation requires an explicit supported seed. "
             "For VuGen, declare source.initial_value and regenerate before integrating "
             "native parameter files; undeclared native keys are not probed. ")
            + "Consult each target's generation status and encoding limitations; runtime "
            "resolution remains unverified. No custom runtime JSON file."
        )
    extensions = cast(dict[str, JSONValue], document["target_extensions"])
    extensions.update({"runtime_implementation": "target_specific",
                       "target_implementations": target_statuses.copy(),
                       "output_commit_policy": "target_specific",
                       "jmeter_script_policy": "native_or_explicit_local_v1",
                       "loadrunner_output_commit_policy": "per_output_validated_v1",
                       "helper_calls": "author_declared_not_observed"})
    document["limitations"] = [
        "Emitted wrappers do not prove authored code semantics, safety or target parity.",
        "Under the marker policy, validated outputs survive other failures.",
        "Local JMeter source owns its output writes, failure handling and side effects.",
        "Ordinary preparation never executes source or resolves runtime dependencies.",
        "Explicit native initial strings are preserved with redaction off, including secrets.",
        "Generated values are runtime-only; no global uniqueness or cryptographic promise.",
        "Native crashes, undefined behavior, infinite loops and side effects are not contained.",
        "Header extraction uses target-native text, not byte-identical HAR/wire data. "
        "JMeter uses a native extractor, without a generated response-size or structure check.",
        "Only declared producer attempts refresh extracted values; unrelated responses do not.",
    ]


@dataclass(frozen=True)
class GenerationArtifact:
    files: dict[str, bytes]
    report: ReportArtifact
    manifest: dict[str, JSONValue]
    diagnostics: tuple[Diagnostic, ...]
    blocked: bool


class GenerationBuilder:
    def build(
        self, snapshot: WorkspaceSnapshot, capture: Capture, grouping: Grouping,
        base_report: ReportArtifact, targets: tuple[str, ...],
        initial_cookies: tuple[str, ...] = (), *, host_layout: str | None = None,
        include_query: bool = False, argument_mode: str = "auto",
        udv_config: Path | None = None, json_extractor: str | None = None,
    ) -> GenerationArtifact:
        if (not targets or len(set(targets)) != len(targets)
                or any(t not in TARGETS for t in targets)):
            raise Har2LoadError("GENERATION_TARGET_INVALID", "Invalid target selection.", 2)
        selected = tuple(target for target in TARGETS if target in targets)
        grouped_jmeter = "jmeter" in selected and host_layout is None
        if json_extractor is not None and (json_extractor != "native" or not grouped_jmeter):
            raise Har2LoadError("JMETER_OPTIONS_INVALID",
                                "Native JSON extraction requires ordinary JMeter generation.", 2)
        json_extractor = "native"
        if (type(include_query) is not bool or argument_mode not in ("auto", "editable", "raw")
                or "jmeter" not in selected and (include_query or argument_mode != "auto")):
            raise Har2LoadError("JMETER_OPTIONS_INVALID", "Invalid JMeter generation options.", 2)
        if (host_layout not in (None, "auto", "defaults", "literal")
                or "jmeter" not in selected and host_layout not in (None, "auto")
                or udv_config is not None
                and ("jmeter" not in selected or host_layout is not None)):
            raise Har2LoadError("HOST_LAYOUT_INVALID", "UDV configuration requires normal JMeter "
                                "generation without a legacy layout override.")
        config = load_config(udv_config) if udv_config is not None else None
        plan = GenerationPlanner().build(capture, grouping, snapshot.scenario)
        grouped = host_layout is None and "jmeter" in selected
        if grouped and not any(
                d.severity == "error" for d in plan.diagnostics):
            checks = base_report.document.get("extraction_checks", [])
            plan = replace(_environment_plan(plan, capture, snapshot.scenario),
                           jmeter_ineligible_exports=_ineligible_exports(checks, plan),
                           jmeter_verified_pools=_verified_pools(checks))
        plan = replace(plan, initial_cookies=plan_initial_cookies(capture, initial_cookies))
        runtime = plan.runtime is not None
        authored = bool(plan.runtime and (plan.runtime.blocks or plan.runtime.helpers))
        profile = (EXTENSION_RUNTIME_PROFILE if authored else RUNTIME_PROFILE if runtime
                   else GENERATION_PROFILE)
        har_order = grouping.ordered_exchange_ids == tuple(ex.id for ex in capture.exchanges)
        builds = tuple(_target(target, plan, snapshot.scenario, host_layout, include_query,
                               argument_mode, har_order, config, json_extractor)
                       for target in selected)
        files = {path: data for build in builds for path, data in build.files.items()}
        if any(not path.startswith(build.target + "/")
               or (path not in _FILES and _INPUT_TABLE.fullmatch(path) is None)
               for build in builds for path in build.files):
            raise Har2LoadError("GENERATION_PATH_INVALID", "Invalid generated artifact path.", 3)
        statuses: dict[str, JSONValue] = {build.target: build.status for build in builds}
        target_metadata: dict[str, JSONValue] = {
            build.target: {**build.metadata, "status": build.status,
                           "files": cast(JSONValue, sorted(build.files))} for build in builds
        }
        diagnostics = tuple(d for build in builds for d in build.diagnostics)
        if any(c.get("status") == "partial"
               for c in _objects(base_report.document["extraction_checks"])):
            diagnostics += (Diagnostic("CAPTURED_CHAIN_PARTIAL", "warning",
                "A later response confirms only part of an earlier candidate pool."),)
        document = deepcopy(base_report.document)
        document["report_schema_version"] = "1.7" if runtime else "1.3"
        document["targets"] = {target: target_metadata.get(target, {"status": "not_requested"})
                               for target in TARGETS}
        jmeter_generated = statuses.get("jmeter") == "generated"
        document["debug_profile"] = {
            "status": "target_specific", "runtime_results_may_contain_secrets": True,
            "listeners": ([{"target": "jmeter", "name": "View Results Tree", "enabled": True}]
                          if jmeter_generated else []),
            "targets": {
                "jmeter": {"status": statuses.get("jmeter", "not_requested"),
                           "thread_group": "DebugTG" if jmeter_generated else None,
                           "threads": 1 if jmeter_generated else None,
                           "iterations": 1 if jmeter_generated else None,
                           "debug_sampler": jmeter_generated,
                           "display_runtime_variables": jmeter_generated,
                           "display_system_properties": False, "display_jmeter_properties": False},
                "loadrunner": {"status": statuses.get("loadrunner", "not_requested"),
                               "runtime_settings": "template_pending_unverified",
                               "continue_on_error_emitted": (
                                   statuses.get("loadrunner") == "generated")},
            },
        }
        maps = _mappings(builds)
        document["source_map"] = _parameter_map(
            _objects(document["source_map"]), maps, snapshot.scenario, statuses, runtime
        ) + [row for row in maps if not runtime or cast(dict[str, JSONValue], row)["kind"]
              not in _RUNTIME_KINDS]
        if runtime:
            _runtime_report(document, statuses)
        document["generation"] = {
            "profile": profile, "profile_version": "4" if authored else "5" if runtime else "1",
            "producer_version": __version__,
            "cookie_policy": COOKIE_POLICY,
            "initial_cookies": [cast(JSONValue, asdict(cookie)) for cookie in plan.initial_cookies],
            "cookie_initialization": "iteration_start_after_clear",
            "cookie_authentication": "unverified",
            "requested_targets": list(selected),
            "decisions": _decisions(plan, builds, grouped),
            "diagnostics": [record(d) for d in diagnostics],
            "native_artifact_digests": {path: _hash(data) for path, data in sorted(files.items())},
            "native_validation": "not_run", "execution": "not_run", "wire_parity": "unverified",
            "publication": "prepared_artifacts", "contains_sensitive_data": True,
            "limitations": [
                ("Scalar runtime artifacts; not the complete dual-target product." if runtime else
                 "Static requests and literal folding only; not the complete dual-target product."),
                "LoadRunner output is C source scaffold, not a verified runnable VuGen project.",
                "No target process, captured endpoint or native loader was invoked.",
                "Captured cookies are not replayed as fixed headers; native session is unverified.",
                "Without explicit seeds, normal scenario authentication must establish cookies.",
                "Recorded Authorization headers remain unsupported; no automatic auth inference.",
            ],
        }
        if runtime:
            generation = cast(dict[str, JSONValue], document["generation"])
            json_ids = _json_consumers(plan)
            policies = _header_policies(document)
            generation.update({"failure_wire_policy": "error_marker_json_string_v1",
                                "response_header_policy": RESPONSE_HEADER_POLICY,
                                "native_input_policy": INPUT_POLICY,
                                "generator_policy": GENERATOR_POLICY,
                                "missing_input_policy": "marker_and_continue",
                                "native_status_policy": RUNTIME_STATUS_POLICY,
                                "output_commit_policy": "per_output_validated_v1",
                               "runtime_validation": "not_run",
                               "failure_changes_json_type": bool(files and plan.runtime and any(
                                   v["value_type"] != "string" and v["id"] in json_ids
                                   for v in plan.runtime.variables)),
                               "success_preserves_declared_type": True})
            if jmeter_generated:
                generation.update(failure_wire_policy="per_variable",
                                  missing_input_policy="target_specific",
                                  native_input_policy="target_specific",
                                  native_status_policy="target_specific",
                                  generator_policy="target_specific",
                                  output_commit_policy="target_specific",
                                  response_header_policy=(next(iter(policies.values()))
                                      if len(policies) == 1 else "target_specific"
                                      if policies else "not_applicable"),
                                  success_preserves_declared_type=False)
            if _direct_exports(maps):
                scoped = plan.runtime and any(
                    "variable_id" in cast(dict[str, JSONValue], e["selector"])
                    for e in plan.runtime.extractors)
                generation.update({"success_preserves_declared_type": False,
                                   "jmeter_direct_export_semantics": (
                                       "native_main_sample_or_variable_text" if scoped
                                       else "native_main_sample_text")})
                if any(b.metadata.get("all_concat_extractor_count")
                       for b in builds if b.target == "jmeter"):
                    generation["failure_wire_policy"] = "per_variable"
        report = ReportBuilder().render(document)
        files.update({"report.json": report.json_bytes, "report.md": report.markdown_bytes})
        blocked = any(build.status == "blocked" for build in builds)
        manifest: dict[str, JSONValue] = {
            "schema_version": "1.0", "kind": (
                "generated_runtime_artifacts" if runtime else "generated_static_artifacts"),
            "status": "complete",
            "workspace_id": snapshot.workspace_id, "scenario_revision": snapshot.scenario_revision,
            "capture_sha256": capture.sha256, "model_sha256": document["model_sha256"],
            "report_sha256": report.digest, "profile": profile,
            "targets": target_metadata, "generation_status": (
                "partial" if blocked and any(build.files for build in builds)
                else "blocked" if blocked else "generated"
            ), "files": {path: _hash(data) for path, data in sorted(files.items())},
            "redaction": "off", "contains_sensitive_data": True,
            "cookie_policy": COOKIE_POLICY, "initial_cookie_count": len(plan.initial_cookies),
            "native_validation": "not_run", "execution": "not_run",
        }
        return GenerationArtifact(files, report, manifest, diagnostics, blocked)


class GenerationPublisher:
    """Never overwrite: reserve private directory, publish completion manifest last."""

    def publish(self, artifact: GenerationArtifact, destination: Path) -> None:
        self.publish_files(artifact.files, artifact.manifest, destination)

    @staticmethod
    def publish_files(files: dict[str, bytes], manifest: dict[str, JSONValue],
                      destination: Path) -> None:
        """Publish internal, generator-owned paths; never use caller-supplied filenames."""
        try:
            destination.mkdir(mode=0o700)
        except FileExistsError:
            raise Har2LoadError("GENERATION_DESTINATION_EXISTS",
                               "Generation destination must not exist.", 3) from None
        except OSError:
            raise Har2LoadError(
                "GENERATION_WRITE_FAILED", "Cannot create output directory.", 5
            ) from None
        try:
            for name, data in sorted(files.items()):
                path = destination.joinpath(*PurePosixPath(name).parts)
                if path.parent != destination:
                    path.parent.mkdir(mode=0o700, exist_ok=True)
                ReportPublisher.write_file(path, data)
            ReportPublisher.write_file(
                destination / "manifest.json", canonical_bytes(manifest)
            )
        except OSError:
            raise Har2LoadError("GENERATION_WRITE_FAILED",
                "Preserve partial output, verify any manifest, and retry with a new directory.",
                5) from None
