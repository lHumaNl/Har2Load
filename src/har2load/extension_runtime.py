"""Target-neutral ABI capability checks; source remains opaque, never executed."""

from collections.abc import Iterator
from typing import cast

from har2load.domain import Diagnostic, JSONValue
from har2load.extensions import LOCAL_GROOVY_ABI
from har2load.runtime_types import EXTENSION_ABI, RuntimePlan


def declarations(plan: RuntimePlan, target: str, kind: str) -> tuple[dict[str, JSONValue], ...]:
    records = plan.blocks if kind == "blocks" else plan.helpers
    return tuple(record for record in records if record["target"] == target)


def _abi_supported(record: dict[str, JSONValue], target: str) -> bool:
    abi = LOCAL_GROOVY_ABI if target == "jmeter" else EXTENSION_ABI
    return record.get("runtime_abi") == abi


def _record_errors(record: dict[str, JSONValue], target: str, kind: str) -> Iterator[Diagnostic]:
    def error(code: str, message: str) -> Diagnostic:
        return Diagnostic(code, "error", message, entity_id=cast(str, record["id"]), target=target)

    if target == "jmeter" and kind == "helpers":
        yield error("JMETER_LOCAL_GROOVY_HELPER_UNSUPPORTED",
                    "Local JMeter processors do not resolve helper declarations.")
    elif not _abi_supported(record, target):
        yield error("GENERATION_EXTENSION_ABI_REQUIRED",
                    "Authored runtime generation requires an explicitly supported ABI.")
    if record["dependencies"]:
        yield error("GENERATION_EXTENSION_DEPENDENCY_UNSUPPORTED",
                    "Declared runtime dependencies are not bundled or resolved by this profile.")


def capability_diagnostics(plan: RuntimePlan, target: str) -> list[Diagnostic]:
    """Check explicit opt-in and producer coverage, without guessing source semantics."""
    diagnostics = [error for kind in ("blocks", "helpers")
                   for record in declarations(plan, target, kind)
                   for error in _record_errors(record, target, kind)]
    producers = {(b["behavior_id"], output) for b in declarations(plan, target, "blocks")
                 if _abi_supported(b, target) for output in cast(list[str], b["outputs"])}
    for variable in plan.variables:
        source = cast(dict[str, JSONValue], variable["source"])
        if (source["kind"] == "agent_code" and
                (source.get("behavior_id"), variable["id"]) not in producers):
            diagnostics.append(Diagnostic("GENERATION_EXTENSION_PRODUCER_UNSUPPORTED", "error",
                "Agent-code variable lacks an opted-in producer for this target.",
                entity_id=cast(str, variable["id"]), target=target))
    return diagnostics
