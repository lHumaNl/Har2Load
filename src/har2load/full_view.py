"""One bounded private view of one immutable model, without paging or stdout payloads."""

from hashlib import sha256
from pathlib import Path

from har2load.domain import Har2LoadError, JSONValue
from har2load.presentation import envelope
from har2load.private_output import inside_input, publish_new
from har2load.reporting import _json_lines
from har2load.serialization import canonical_bytes
from har2load.workspace import WorkspaceSnapshot

type Row = dict[str, JSONValue]
MAX_VIEW_BYTES = 32 * 1024 * 1024


def publish_view(operation: str, workspace: Path, snapshot: WorkspaceSnapshot,
                 output: Path, data: Row, summary: Row, *, error: bool = False,
                 other_inputs: tuple[Path, ...] = ()) -> Row:
    if inside_input(output, (workspace, *other_inputs)):
        raise Har2LoadError("VIEW_OUTPUT_UNSAFE", "Choose a new file outside inputs.", 3)
    doc: Row = {**data, "schema_version": "1.0", "operation": operation,
                "workspace_id": snapshot.workspace_id,
                "scenario_revision": snapshot.scenario_revision,
                "model_sha256": sha256(canonical_bytes(snapshot.scenario)).hexdigest(),
                "capture_sha256": snapshot.capture_sha256, "contains_sensitive_data": True}
    buffer = bytearray()
    for line in _json_lines(doc):
        buffer.extend(line.encode("utf-8") + b"\n")
        if len(buffer) > MAX_VIEW_BYTES:
            raise Har2LoadError("VIEW_OUTPUT_LIMIT", "Private view exceeds 32 MiB; narrow it.", 3)
    raw = bytes(buffer)
    publish_new(output, raw, prefix="VIEW")
    return envelope(operation, {
        **summary, "write_performed": True, "contains_sensitive_data": True,
        "output_bytes": len(raw), "output_sha256": sha256(raw).hexdigest(),
        "capture_sha256": snapshot.capture_sha256, "model_sha256": doc["model_sha256"],
    }, workspace_id=snapshot.workspace_id, scenario_revision=snapshot.scenario_revision,
        error=error)


def check_file_args(output: Path | None, revision: int | None, offset: int) -> None:
    if output is not None and (type(revision) is not int or revision < 1 or offset):
        raise Har2LoadError("VIEW_ARGUMENT_CONFLICT",
                            "File export requires --revision and no paging options.")
