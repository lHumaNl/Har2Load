"""Compose trusted, manifest-published Har2Load UC outputs without touching workspaces."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from har2load import __version__, parameters
from har2load.domain import Har2LoadError, JSONValue
from har2load.generation_types import GENERATION_PROFILE, MAX_GENERATED_BYTES
from har2load.jmeter import ARTIFACT
from har2load.jmeter_composition import PathBindings, SamplerPolicy, compose_jmx
from har2load.jmeter_layout import LAYOUT_SCHEMA, validate_layout
from har2load.presentation import envelope
from har2load.private_output import inside_input
from har2load.reporting import ReportPublisher
from har2load.serialization import canonical_bytes, metadata_object
from har2load.shared_steps import TF_LABEL, read_shared_plan
from har2load.workspace import read_limited

_MAX_UCS = 16
_MAX_INPUT_BYTES = 128 * 1024 * 1024
_SHA = re.compile(r"[a-f0-9]{64}")
_KNOWN = frozenset({ARTIFACT, "report.md", "report.json", "loadrunner/Action.c",
                    "loadrunner/globals.h", "loadrunner/vuser_init.c", "loadrunner/vuser_end.c",
                    "loadrunner/README.txt", "loadrunner/native_inputs.prm"})
_INPUT_TABLE = re.compile(r"loadrunner/data/input_[0-9a-f]{64}\.dat")
_POLICY = "independent_debug_thread_groups_v1"
_LITERAL_ONLY_PRODUCERS = ("0.11.0a1", "0.12.0a1", "0.13.0a1")
_LEGACY_LABEL_PRODUCERS = (*_LITERAL_ONLY_PRODUCERS, "0.14.0a1", "0.15.0a1")
_PRE_ARGUMENT_PRODUCER = "0.16.0a1"  # Published legacy labels or local endpoint_v1, both raw.
_BUSINESS_PRODUCERS = ("0.18.0a1", "0.19.0a1", "0.20.0a1", "0.20.0a2",
                       "0.20.0a3", "0.20.0a4", "0.20.0a5", "0.20.0a6", "0.21.0a1", "0.21.0a2",
                       "0.21.0a3", "0.21.0a4", "0.22.0a1", "0.22.0a2", "0.23.0a1", "0.23.0a2",
                       "0.24.0a1", "0.24.0a2", "0.25.0a1", "0.26.0a1", "0.26.0a2", "0.27.0a1",
                       "0.28.0a1", "0.29.0a1", "0.30.0a1", "0.30.0a2", "0.30.0a3", "0.30.0a4")
_ARGUMENT_PRODUCERS = ("0.17.0a1", *_BUSINESS_PRODUCERS)
_BUSINESS_POLICY = "business_layout_policy"


def _bad() -> Har2LoadError:
    return Har2LoadError("COMPOSE_BUNDLE_INVALID",
                         "Expected a complete, consistent Har2Load JMeter generation bundle.", 3)


def _obj(value: JSONValue) -> dict[str, JSONValue]:
    if not isinstance(value, dict):
        raise _bad()
    return value


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(value: JSONValue) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise _bad()
    return value


@dataclass
class _Budget:
    remaining: int = _MAX_INPUT_BYTES
    jmx_remaining: int = MAX_GENERATED_BYTES

    def read(self, root: Path, name: str, bound: int) -> bytes:
        # Only allowlisted generation-relative paths reach this point. Reject links
        # in every component below root. Trusted local dirs, no hostile concurrent writers.
        path = root
        for part in name.split("/"):
            path = path / part
            if path.is_symlink() or path.is_junction():
                raise _bad()
        if name == ARTIFACT:
            bound = min(bound, self.jmx_remaining)
        try:
            data = read_limited(path, min(self.remaining, bound), private=True)
        except Har2LoadError as error:
            if error.code == "INPUT_TOO_LARGE":
                raise Har2LoadError(
                    "COMPOSE_LIMIT", "Composition input exceeds budget.", 3
                ) from None
            raise _bad() from None
        self.remaining -= len(data)
        if name == ARTIFACT:
            self.jmx_remaining -= len(data)
        return data


@dataclass(frozen=True)
class _Source:
    jmx: bytes
    provenance: dict[str, JSONValue]
    policy: SamplerPolicy
    path_bindings: PathBindings | None
    query_bindings: PathBindings | None


def _report_bindings(report: dict[str, JSONValue], area: str) -> PathBindings:
    """Derive static display declarations independently of the bundled JMX."""
    model = _obj(report.get("parameters"))
    rows: dict[str, list[tuple[int, str]]] = {}
    try:
        variables = parameters._records(model, "variables")
        names = {cast(str, v["id"]): cast(str, v["name"]) for v in variables}
        if len(variables) != len(names) or len(variables) != len(set(names.values())):
            raise _bad()
        for binding in parameters._records(model, "bindings"):
            loc = _obj(binding["location"])
            if loc["area"] == area:
                name = names[cast(str, binding["variable_id"])]
                rows.setdefault(cast(str, binding["exchange_id"]), []).append(
                    (cast(int, loc["index"]), name))
    except (Har2LoadError, KeyError, TypeError, ValueError):
        raise _bad() from None
    return {exchange: tuple(sorted(pairs)) for exchange, pairs in rows.items()}


def _metadata(data: bytes) -> dict[str, JSONValue]:
    try:
        return metadata_object(data)
    except Har2LoadError:
        raise _bad() from None


def _sampler_policy(target: dict[str, JSONValue], producer: JSONValue) -> SamplerPolicy:
    legacy = "sampler_label_policy" not in target
    labels = target.get("sampler_label_policy")
    if not legacy and labels not in ("endpoint_v1", "endpoint_query_v1"):
        raise _bad()
    modern = producer in _ARGUMENT_PRODUCERS
    if (("jmeter_argument_mode" in target) != modern or modern and legacy
            or not legacy and producer in _LEGACY_LABEL_PRODUCERS
            or not modern and labels == "endpoint_query_v1"):
        raise _bad()
    mode = target.get("jmeter_argument_mode", "raw")
    if mode not in ("auto", "editable", "raw"):
        raise _bad()
    return SamplerPolicy(legacy, labels == "endpoint_query_v1", cast(str, mode),
                         visible_hosts=producer in ("0.25.0a1", "0.26.0a1", "0.26.0a2",
                                                    "0.27.0a1", "0.28.0a1", "0.29.0a1",
                                                    "0.30.0a1", "0.30.0a2", "0.30.0a3",
                                                    "0.30.0a4"))


def _verify_targets(manifest: dict[str, JSONValue], report: dict[str, JSONValue],
                    requested: JSONValue, native: dict[str, JSONValue]) -> None:
    targets = _obj(manifest.get("targets"))
    recorded = _obj(report.get("targets"))
    if (requested not in (["jmeter"], ["jmeter", "loadrunner"])
            or not isinstance(requested, list) or sorted(targets) != requested
            or set(recorded) != {"jmeter", "loadrunner"}):
        raise _bad()
    partial = False
    for name in recorded:
        if name not in targets:
            if recorded[name] != {"status": "not_requested"} or any(
                p.startswith(name + "/") for p in native
            ):
                raise _bad()
            continue
        target = _obj(targets[name])
        if "jmeter_layout" in target or (name != "jmeter" and _BUSINESS_POLICY in target):
            raise _bad()
        paths = sorted(p for p in native if p.startswith(name + "/"))
        if (target != recorded[name] or target.get("status") not in ("generated", "blocked")
                or target.get("files") != paths
                or bool(paths) != (target["status"] == "generated")):
            raise _bad()
        partial |= target["status"] == "blocked"
    if manifest["generation_status"] != ("partial" if partial else "generated"):
        raise _bad()


def _check_layout_locations(manifest: dict[str, JSONValue], report: dict[str, JSONValue]) -> None:
    # Check metadata envelopes, not arbitrary private data.
    forbidden = ("jmeter_layout", _BUSINESS_POLICY)
    if _BUSINESS_POLICY in report or any(
        isinstance(section, dict) and any(key in section for key in forbidden)
        for section in (manifest, report.get("generation"), report.get("scenario"))
    ):
        raise _bad()


def _validate_layout_history(report: dict[str, JSONValue], history: dict[str, JSONValue]) -> None:
    if history.keys() != {"before", "after", "changed"}:
        raise _bad()
    before, after = history["before"], history["after"]
    if (history["changed"] is not (before != after)
            or ("jmeter_layout" in report) != (after is not None)
            or report.get("jmeter_layout") != after):
        raise _bad()
    ids = _obj(report.get("scenario")).get("ordered_exchange_ids")
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        raise _bad()
    try:
        # All revisions use the same immutable exchanges, including the cleared before-image.
        for declaration in (before, after):
            if declaration is not None:
                validate_layout(declaration, cast(list[str], ids))
    except Har2LoadError:
        raise _bad() from None


def _require_ordinary_layout(target: dict[str, JSONValue], report: dict[str, JSONValue]) -> None:
    diff = report.get("diff")
    marked = _BUSINESS_POLICY in target
    has_history = isinstance(diff, dict) and "jmeter_layout" in diff
    if report.get("scenario_schema_version") != LAYOUT_SCHEMA:
        if marked or has_history or "jmeter_layout" in report:
            raise _bad()
        return  # Historical schemas never published a layout diff.
    if report["producer_version"] not in _BUSINESS_PRODUCERS or not has_history:
        raise _bad()
    _validate_layout_history(report, _obj(_obj(diff)["jmeter_layout"]))
    if marked != ("jmeter_layout" in report):
        raise _bad()
    if not marked:
        return
    if target[_BUSINESS_POLICY] != "declared_uc_v1":
        raise _bad()
    raise Har2LoadError("COMPOSE_BUSINESS_LAYOUT_UNSUPPORTED",
                        "Cannot compose declared UC layouts. Use the source bundle.", 3)


def _source(label: str, root: Path, budget: _Budget, *, sharing: bool) -> _Source:
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise _bad()
    raw_manifest = budget.read(root, "manifest.json", 1024 * 1024)
    manifest = _metadata(raw_manifest)
    profile = manifest.get("profile")
    if profile != GENERATION_PROFILE:
        raise Har2LoadError("COMPOSE_PROFILE_UNSUPPORTED",
                            "Only generated static_literals_v1 JMeter bundles can be composed.", 3)
    kind, version, schema = "generated_static_artifacts", "1", "1.3"
    files = _obj(manifest.get("files"))
    capture = _digest(manifest.get("capture_sha256"))
    revision = manifest.get("scenario_revision")
    target = _obj(_obj(manifest.get("targets")).get("jmeter"))
    if (manifest.get("schema_version") != "1.0" or manifest.get("kind") != kind
            or manifest.get("status") != "complete"
            or manifest.get("generation_status") not in ("generated", "partial")
            or manifest.get("workspace_id") != f"ws_{capture}"
            or type(revision) is not int or revision < 1
            or target.get("status") != "generated" or target.get("profile") != profile
            or target.get("profile_version") != version or target.get("files") != [ARTIFACT]
            or not {ARTIFACT, "report.json", "report.md"} <= files.keys() or len(files) > 265):
        raise _bad()
    model = _digest(manifest.get("model_sha256"))
    retained = {}
    for name, expected_digest in files.items():
        if name not in _KNOWN and not _INPUT_TABLE.fullmatch(name):
            raise _bad()
        data = budget.read(root, name, MAX_GENERATED_BYTES)
        if _hash(data) != _digest(expected_digest):
            raise Har2LoadError("COMPOSE_INTEGRITY_FAILED", "Source artifact digest mismatch.", 3)
        if name in ("report.json", ARTIFACT):
            retained[name] = data

    report = _metadata(retained["report.json"])
    generation = _obj(report.get("generation"))
    native = {k: v for k, v in files.items() if k not in ("report.json", "report.md")}
    _verify_targets(manifest, report, generation.get("requested_targets"), native)
    _check_layout_locations(manifest, report)
    if (files["report.json"] != manifest.get("report_sha256")
            or report.get("report_schema_version") != schema
            or report.get("producer_version") not in (
                *_LEGACY_LABEL_PRODUCERS, _PRE_ARGUMENT_PRODUCER, *_ARGUMENT_PRODUCERS)
            or report["producer_version"] != generation.get("producer_version")
            or generation.get("profile") != profile or generation.get("profile_version") != version
            or generation.get("native_artifact_digests") != native
            or type(report.get("scenario_revision")) is not int
            or any(manifest[k] != report.get(k) for k in (
                "workspace_id", "scenario_revision", "model_sha256", "capture_sha256"))):
        raise _bad()
    _require_ordinary_layout(target, report)
    if report["producer_version"] not in ("0.26.0a1", "0.26.0a2", "0.27.0a1", "0.28.0a1",
                                           "0.29.0a1", "0.30.0a1", "0.30.0a2", "0.30.0a3",
                                           "0.30.0a4"):
        prior = _obj(report.get("parameters", {})).get("bindings", [])
        if not isinstance(prior, list) or any(
                "inner_pointer" in _obj(_obj(b).get("location")) for b in prior):
            raise _bad()
    policy = _sampler_policy(target, report["producer_version"])
    modern = report["producer_version"] not in _LITERAL_ONLY_PRODUCERS
    if target.get("host_layout") in ("environment", "grouped_udv"):
        raise Har2LoadError(
            "COMPOSE_ENVIRONMENT_UNSUPPORTED",
            "Grouped host variables are not supported by composition. Regenerate the source UC "
            "with --host-layout defaults or --host-layout literal in a new directory.", 3)
    if (modern and target.get("host_layout") not in ("defaults", "literal")
            or not modern and "host_layout" in target):
        raise _bad()
    bindings = (_report_bindings(report, "request_path")
                if sharing or not policy.legacy else None)
    query = _report_bindings(report, "request_query") if policy.include_query else None
    return _Source(retained[ARTIFACT], {
        "label": label, "workspace_id": manifest["workspace_id"], "scenario_revision": revision,
        "model_sha256": model, "capture_sha256": capture, "report_sha256": files["report.json"],
        "manifest_sha256": _hash(raw_manifest), "jmx_sha256": files[ARTIFACT],
        "producer_version": report["producer_version"], "profile": profile,
        "profile_version": version, "source_generation_status": manifest["generation_status"],
        "source_jmeter_status": target["status"],
        "source_host_layout": target.get("host_layout", "literal"),
        "recorded_extraction_status": _obj(report.get("statuses")).get("captured_extraction"),
    }, policy, bindings, query)


def _publish(destination: Path, files: dict[str, bytes], manifest: bytes) -> None:
    try:
        destination.mkdir(mode=0o700)
    except FileExistsError:
        raise Har2LoadError("COMPOSE_DESTINATION_EXISTS",
                            "Output must be a new directory.", 3) from None
    except OSError:
        raise Har2LoadError("COMPOSE_WRITE_FAILED",
                            "Cannot create composition directory.", 5) from None
    try:
        (destination / "jmeter").mkdir(mode=0o700)
        for name, data in files.items():
            ReportPublisher.write_file(destination / name, data)
        ReportPublisher.write_file(destination / "manifest.json", manifest)
    except OSError:
        raise Har2LoadError("COMPOSE_WRITE_FAILED",
                            "Preserve partial output and select a new destination.", 5) from None


def compose_jmeter(sources: list[tuple[str, Path]], output: Path | None, *,
                   shared_steps: Path | None = None, host_layout: str = "auto",
                   ) -> dict[str, JSONValue]:
    """One UC per independent debug group; check performs all work except publication."""
    if not 2 <= len(sources) <= _MAX_UCS:
        raise Har2LoadError("COMPOSE_COUNT_INVALID", "Specify between 2 and 16 UCs.", 2)
    if host_layout not in ("auto", "defaults", "literal"):
        raise Har2LoadError("HOST_LAYOUT_INVALID", "Unknown host layout.")
    labels = [label for label, _ in sources]
    unique = {s.lower() for s in labels}
    if any(not TF_LABEL.fullmatch(s) for s in labels) or len(unique) != len(labels):
        raise Har2LoadError("COMPOSE_LABEL_INVALID", "Expected distinct safe TF_ labels.", 2)
    if output is not None:
        try:
            if inside_input(output, (path for _, path in sources)):
                raise Har2LoadError("COMPOSE_OUTPUT_IN_SOURCE",
                                    "Output must be outside all inputs.", 3)
        except (OSError, RuntimeError):
            raise _bad() from None
    budget = _Budget()
    verified = []
    for index, (label, path) in enumerate(sources, 1):
        try:
            verified.append(_source(label, path, budget, sharing=shared_steps is not None))
        except Har2LoadError as error:
            raise Har2LoadError(error.code, f"UC input #{index}: {error}", 3) from None
    inputs = [(label, uc.jmx) for label, uc in zip(labels, verified, strict=True)]
    sharing = None
    if shared_steps is not None:
        pins = {label: _digest(uc.provenance["manifest_sha256"])
                for label, uc in zip(labels, verified, strict=True)}
        sharing = read_shared_plan(shared_steps, pins)
    enabled = host_layout != "literal"
    fallback = None
    layouts = tuple(u.provenance["source_host_layout"] == "defaults" for u in verified)
    policies = tuple(u.policy for u in verified)
    bindings = tuple(u.path_bindings for u in verified)
    query = tuple(u.query_bindings for u in verified)
    blocks = sharing.blocks if sharing else ()

    def render(defaults: bool) -> bytes:
        return compose_jmx(inputs, shared_steps=blocks, host_defaults=defaults,
                           source_layouts=layouts,
                           source_policies=policies, source_path_bindings=bindings,
                           source_query_bindings=query)

    try:
        jmx = render(enabled)
    except Har2LoadError as error:
        if host_layout != "auto" or not error.code.startswith("COMPOSE_HOST_DEFAULTS_"):
            raise
        enabled, fallback = False, error.code
        jmx = render(False)
    report: dict[str, JSONValue] = {
        "schema_version": "1.0", "producer_version": __version__, "policy": _POLICY,
        "sources": [uc.provenance for uc in verified], "jmx_sha256": _hash(jmx),
        "source_maps": "source_artifacts_only", "native_validation": "not_run",
        "execution": "not_run", "redaction": "off", "contains_sensitive_data": True,
        "host_layout_requested": host_layout, "host_layout": "defaults" if enabled else "literal",
        "host_layout_fallback": fallback,
    }
    if sharing:
        # Private report only. These decisions are supplied, not conclusions of the CLI.
        report.update(schema_version="1.1", shared_steps=sharing.document,
                      shared_steps_sha256=sharing.digest, shared_steps_policy="explicit_groups_v1")
    payloads = {ARTIFACT: jmx, "composition.json": canonical_bytes(report)}
    manifest: dict[str, JSONValue] = {
        "kind": "composed_jmeter_artifacts", "schema_version": "1.0", "status": "complete",
        "policy": _POLICY, "uc_count": len(sources), "producer_version": __version__,
        "execution": "not_run", "native_validation": "not_run", "redaction": "off",
        "contains_sensitive_data": True, "files": {k: _hash(v) for k, v in payloads.items()},
        "host_layout": report["host_layout"],
        "host_layout_fallback": fallback,
    }
    if sharing:
        manifest["shared_block_count"] = len(sharing.blocks)
    if output is not None:
        _publish(output, payloads, canonical_bytes(manifest))
    return envelope("compose.jmeter", {**manifest, "write_performed": output is not None})
