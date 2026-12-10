"""Explicit offline derivation from a revision and a byte-pinned local donor."""

import hashlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

from har2load import __version__
from har2load.application import Application
from har2load.domain import Diagnostic, Har2LoadError, JSONValue
from har2load.generation import GenerationPublisher
from har2load.jmeter import ARTIFACT
from har2load.jmx_donor import Donor, read_donor, tree_page
from har2load.presentation import envelope, validate_range
from har2load.private_output import inside_input
from har2load.serialization import canonical_bytes, metadata_object
from har2load.workspace import read_limited

_KEYS = {"schema_version", "revision", "capture_sha256", "model_sha256", "donor_sha256",
         "fragment_id", "mode", "exchange_ids", "before_exchange_id", "literals"}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_LITERAL_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}")
_FRAGMENT = re.compile(r"0(?:\.(?:0|[1-9][0-9]{0,4})){1,48}")


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _bad() -> Har2LoadError:
    return Har2LoadError("JMX_TRANSFER_PLAN_INVALID", "Invalid pinned TF transfer declaration.", 3)


def _read_plan(path: Path) -> tuple[dict[str, JSONValue], str]:
    raw = read_limited(path, 256 * 1024, private=True)
    try:
        plan = metadata_object(raw)
    except Har2LoadError:
        raise _bad() from None
    revision = plan.get("revision")
    if (plan.keys() not in (_KEYS, _KEYS | {"target_cookie_manager"})
            or plan["schema_version"] != "1.0"
            or type(revision) is not int or not 1 <= revision <= 1000):
        raise _bad()
    jar = plan.get("target_cookie_manager")
    if jar is not None and (not isinstance(jar, str) or not _FRAGMENT.fullmatch(jar)):
        raise _bad()
    for key in ("capture_sha256", "model_sha256", "donor_sha256"):
        pin = plan[key]
        if not isinstance(pin, str) or not _DIGEST.fullmatch(pin):
            raise _bad()
    fragment, ids, before = plan["fragment_id"], plan["exchange_ids"], plan["before_exchange_id"]
    if (not isinstance(fragment, str) or not _FRAGMENT.fullmatch(fragment)
            or not isinstance(ids, list) or len(ids) > 1000
            or not all(isinstance(s, str) and _ID.fullmatch(s) for s in ids)
            or len(set(ids)) != len(ids)
            or before is not None and (not isinstance(before, str) or not _ID.fullmatch(before))
            or plan["mode"] not in ("add", "replace")
            or (bool(ids) != (plan["mode"] == "replace")) or ids and before is not None):
        raise _bad()
    literals = plan["literals"]
    if not isinstance(literals, dict) or len(literals) > 128 or not all(
        _LITERAL_NAME.fullmatch(k) and isinstance(v, str) and len(v) <= 4096 and
        v.isascii() and all(32 <= ord(ch) < 127 for ch in v) and "${" not in v and "\\" not in v
        for k, v in literals.items()
    ):
        raise _bad()
    return plan, _hash(raw)


def _pinned(path: Path, expected: str | None) -> Donor:
    donor = read_donor(path)
    if expected is not None and donor.sha256 != expected:
        raise Har2LoadError("JMX_DONOR_PIN_MISMATCH", "Donor bytes changed. Review the tree again.",
                            3)
    return donor


def tree_view(path: Path, pin: str | None, offset: int, limit: int) -> dict[str, JSONValue]:
    if offset and not pin:
        raise Har2LoadError("JMX_DONOR_PIN_REQUIRED", "Pin donor bytes when continuing inspection.")
    donor = _pinned(path, pin)
    data = tree_page(donor, offset, limit)
    next_offset = data.get("next_offset")
    return envelope("jmx.tree", {**data, "donor_sha256": donor.sha256,
                                "contains_sensitive_data": True}, continuation=(
        {"offset": next_offset, "limit": limit, "donor_sha256": donor.sha256}
        if next_offset is not None else None))


def node_view(path: Path, pin: str, node_id: str, offset: int, limit: int) -> dict[str, JSONValue]:
    validate_range(offset, limit, 4096)
    donor = _pinned(path, pin)
    node = donor.nodes.get(node_id)
    if node is None:
        raise Har2LoadError("JMX_NODE_UNKNOWN", "Select an indexed component from jmx tree.", 3)
    # Render only the selected component and its properties, not its sibling
    # hashTree. The source remains opaque/inert and the donor digest pins raw bytes.
    parts: list[str] = []
    length = 0

    class Window:
        def write(self, text: str) -> None:
            nonlocal length
            start = max(0, offset - length)
            end = min(len(text), offset + limit - length)
            if start < end:
                parts.append(text[start:end])
            length += len(text)

    ET.ElementTree(node.element).write(Window(), encoding="unicode")
    return envelope("jmx.inspect", {
        "format": "normalized-xml-text", "content": "".join(parts), "total_characters": length,
        "contains_sensitive_data": True, "redaction": "off", "node_id": node_id,
        "donor_sha256": donor.sha256, "offset": offset,
    }, continuation={"offset": offset + limit, "limit": limit, "donor_sha256": donor.sha256,
                     "node_id": node_id} if offset + limit < length else None)


def dependencies(path: Path, pin: str, fragment: str, offset: int | None) -> dict[str, JSONValue]:
    from har2load.jmx_dependencies import analyze

    donor = _pinned(path, pin)
    data = {**analyze(donor, fragment), "donor_sha256": pin, "fragment_id": fragment,
            "contains_sensitive_data": True}
    encoded = canonical_bytes(data).decode("ascii")
    if offset is None and len(encoded) < 60_000:
        return envelope("jmx.dependencies", data)
    start = offset or 0
    if not 0 <= start <= len(encoded):
        raise Har2LoadError("VIEW_RANGE_INVALID", "Invalid dependency fragment offset.")
    end = start + 4096
    return envelope("jmx.dependencies", {"format": "json-text", "content": encoded[start:end],
        "offset": start, "total_characters": len(encoded), "contains_sensitive_data": True},
        continuation={"offset": end, "donor_sha256": pin, "fragment_id": fragment}
        if end < len(encoded) else None)


def _schedule(scenario: dict[str, JSONValue], replaced: list[str], anchor: JSONValue,
              fragment_id: str) -> list[JSONValue]:
    layout = cast(dict[str, JSONValue], scenario["jmeter_layout"])
    prerequisites = cast(list[str], layout["prerequisites"])
    start = prerequisites.index(cast(str, anchor)) if anchor is not None else len(prerequisites)
    remaining: list[JSONValue] = [{"exchange_id": eid} for eid in prerequisites]
    return [*remaining[:start], {"donor_fragment_id": fragment_id},
            *remaining[start + len(replaced):]]


def transfer_fragment(app: Application, workspace: Path, source: Path, declaration: Path,
                      output: Path | None) -> dict[str, JSONValue]:
    from har2load.jmx_dependencies import analyze, portable_pair
    from har2load.jmx_placement import ModelDependencyError, place

    plan, plan_digest = _read_plan(declaration)
    donor = _pinned(source, cast(str, plan["donor_sha256"]))
    revision = cast(int, plan["revision"])
    snapshot, capture, grouping = app._load(workspace, revision)
    if (snapshot.capture_sha256 != plan["capture_sha256"]
            or _hash(canonical_bytes(snapshot.scenario)) != plan["model_sha256"]):
        raise Har2LoadError("JMX_TARGET_PIN_MISMATCH", "Target revision differs from the plan.", 3)
    if snapshot.scenario.get("jmeter_layout") is None:
        raise Har2LoadError("JMX_TRANSFER_LAYOUT_REQUIRED",
                            "Declare the business boundary and prerequisites before transfer.", 3)
    if "fragments" in cast(dict[str, JSONValue], snapshot.scenario["jmeter_layout"]):
        raise Har2LoadError("JMX_TRANSFER_NAMED_LAYOUT_UNSUPPORTED",
                            "Donor transfer cannot substitute a named fragment route.", 3)
    if output is not None:
        try:
            if inside_input(output, (workspace,)):
                raise Har2LoadError("JMX_TRANSFER_OUTPUT_IN_WORKSPACE",
                                    "Choose an output directory outside the workspace.", 3)
        except (OSError, RuntimeError):
            raise Har2LoadError("JMX_TRANSFER_OUTPUT_INVALID",
                                "Cannot verify the output directory location.", 3) from None
    fid = cast(str, plan["fragment_id"])
    evidence = analyze(donor, fid)
    literals = cast(dict[str, str], plan["literals"])
    required = cast(list[str], evidence["required_variables"])
    blockers = cast(list[dict[str, JSONValue]], evidence["blockers"])
    jar = cast(str | None, plan.get("target_cookie_manager"))
    required_jar = evidence.get("required_target_cookie_manager")
    if blockers or set(required) != set(literals) or jar != required_jar:
        examples: list[JSONValue] = [{"code": row.get("code"), "node_id": row.get("node_id")}
                                     for row in blockers[:12]]
        missing = sorted(set(required) - literals.keys())
        unused = sorted(literals.keys() - set(required))
        return envelope("jmx.transfer", {"write_performed": False, "donor_sha256": donor.sha256,
            "fragment_id": fid, "blocker_count": len(blockers), "blocker_examples": examples,
            "missing_variable_examples": cast(JSONValue, missing[:16]),
            "unused_variable_examples": cast(JSONValue, unused[:16]),
            "required_target_cookie_manager": required_jar},
            workspace_id=snapshot.workspace_id, scenario_revision=revision, error=True,
            diagnostics=(Diagnostic("JMX_FRAGMENT_BLOCKED", "error",
                         "Review jmx dependencies and explicitly resolve its requirements."),))
    pair = portable_pair(donor, fid, literals, target_cookie_manager=jar)
    # Regenerate from audited state. Never trust a caller-supplied target XML or
    # report. Literal hosts avoid inheriting HTTP defaults from the receiving plan.
    base = app._generation_artifact(workspace, snapshot, capture, grouping, ("jmeter",),
                                    host_layout="literal")
    if base.blocked or ARTIFACT not in base.files:
        raise Har2LoadError("JMX_TRANSFER_TARGET_BLOCKED",
                            "Check JMeter generation for this revision with --host-layout literal.",
                            3)
    ids = cast(list[str], plan["exchange_ids"])
    try:
        derived = place(base.files[ARTIFACT], pair, snapshot.scenario, mode=cast(str, plan["mode"]),
                        exchange_ids=ids, before_exchange_id=cast(str | None,
                                                                   plan["before_exchange_id"]))
    except ModelDependencyError as error:
        return envelope("jmx.transfer", {"write_performed": False, "contains_sensitive_data": True,
            "blocked_declaration_id": error.entity_id}, error=True,
            workspace_id=snapshot.workspace_id, scenario_revision=revision,
            diagnostics=(Diagnostic(error.code, "error", str(error)),))
    copied = cast(list[str], evidence["copied_node_ids"])
    anchor = ids[0] if ids else plan["before_exchange_id"]
    preview: dict[str, JSONValue] = {
        "fragment_id": fid, "fragment_name": pair[0].get("testname"), "mode": plan["mode"],
        "before_exchange_id": anchor, "outside_business_transaction": True,
        "replaced_count": len(ids), "replaced_examples": cast(JSONValue, ids[:16]),
        "copied_count": len(copied), "copied_examples": cast(JSONValue, copied[:16]),
        "bound_variable_names": evidence["required_variables"], "cookie_policy": "share_target_jar",
        "mapped_donor_cookie_manager": jar,
        "base_host_layout": "literal", "donor_threads_copied": False, "native_execution": "not_run",
    }
    report: dict[str, JSONValue] = {
        "schema_version": "1.0", "kind": "jmeter_tf_transfer", "producer_version": __version__,
        "workspace_id": snapshot.workspace_id, "scenario_revision": revision,
        "declaration": plan, "declaration_sha256": plan_digest, "dependencies": evidence,
        "base_jmx_sha256": _hash(base.files[ARTIFACT]), "derived_jmx_sha256": _hash(derived),
        "base_report_sha256": base.report.digest, "preview": preview,
        "effective_prerequisites": _schedule(snapshot.scenario, ids, anchor, fid),
        "contains_sensitive_data": True, "redaction": "off",
    }
    files = {ARTIFACT: derived, "transfer.json": canonical_bytes(report)}
    manifest: dict[str, JSONValue] = {
        "schema_version": "1.0", "kind": "jmeter_tf_transfer", "status": "complete",
        "producer_version": __version__, "files": {p: _hash(data) for p, data in files.items()},
        "donor_sha256": donor.sha256, "model_sha256": plan["model_sha256"],
        "capture_sha256": snapshot.capture_sha256, "declaration_sha256": plan_digest,
        "contains_sensitive_data": True, "redaction": "off",
    }
    if output is not None:
        GenerationPublisher.publish_files(files, manifest, output)
    return envelope("jmx.transfer", {**manifest, "preview": preview,
                                     "write_performed": output is not None},
                    workspace_id=snapshot.workspace_id, scenario_revision=revision)
