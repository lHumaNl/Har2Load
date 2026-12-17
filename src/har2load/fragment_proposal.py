"""Join recorder intent to immutable workspace exchanges. Propose, never apply."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from typing import cast
from unicodedata import category

from har2load.application import Application
from har2load.domain import Har2LoadError, JSONValue
from har2load.har_selection import verified_indices
from har2load.http1_convert import verify_http1_derivation
from har2load.http1_render import check_json_budget
from har2load.jmeter_layout import MAX_FRAGMENTS, valid_fragment_name, validate_layout
from har2load.presentation import envelope
from har2load.private_output import inside_input, publish_new
from har2load.scenario import ChangeSet
from har2load.serialization import canonical_bytes, metadata_object
from har2load.workspace import MAX_CAPTURE_BYTES, read_limited

type _Row = dict[str, JSONValue]
_SHA = re.compile("[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_MAP_LIMIT = 8 * 1024 * 1024
_CHANGE_LIMIT = 1024 * 1024


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise Har2LoadError("TF_PROPOSAL_INVALID", message, 3)


@dataclass(frozen=True)
class _Step:
    number: int
    label: str
    tf: str


def _assignments(doc: _Row) -> dict[int, _Step]:
    count = doc.get("entry_count")
    _require(set(doc) == {"schema_version", "capture_sha256", "annotated_sha256",
                          "entry_count", "steps"} and doc["schema_version"] == "1.0"
             and type(count) is int and 0 < count <= 65536, "Invalid recorder map header.")
    for key in ("capture_sha256", "annotated_sha256"):
        pin = doc[key]
        _require(key == "annotated_sha256" and pin is None
                 or isinstance(pin, str) and _SHA.fullmatch(pin) is not None, "Invalid HAR digest.")
    steps = doc["steps"]
    _require(isinstance(steps, list) and 0 < len(steps) <= 4096, "Invalid recorder step count.")
    result: dict[int, _Step] = {}
    seen: set[str] = set()
    labels: set[str] = set()
    previous_tf = ""
    for number, item in enumerate(cast(list[_Row], steps), 1):
        _require(isinstance(item, dict) and set(item) == {"number", "label", "tf", "entries"}
                 and type(item["number"]) is int and item["number"] == number, "Invalid step row.")
        tf, label, entries = item["tf"], item["label"], item["entries"]
        _require(valid_fragment_name(tf), "Invalid TF name.")
        _require(isinstance(label, str) and 0 < len(label) <= 256 and bool(label.strip())
                 and label not in labels and not any(category(ch) in {"Cc", "Cs", "Zl", "Zp"}
                                                     for ch in label), "Invalid step label.")
        step = _Step(number, cast(str, label), cast(str, tf))
        labels.add(step.label)
        if step.tf != previous_tf:
            _require(step.tf.lower() not in seen and len(seen) < MAX_FRAGMENTS,
                     "Each named TF must be one contiguous run (maximum 64 fragments).")
            seen.add(step.tf.lower())
            previous_tf = step.tf
        _require(isinstance(entries, list), "Expected zero-based HAR entry indices.")
        prev = -1
        for i in cast(list[int], entries):
            _require(type(i) is int and prev < i < cast(int, count) and i not in result,
                     "Duplicate, out-of-order or invalid HAR index in TF map.")
            result[i] = step
            prev = i
    return result


def _recorded_layout(tagged: list[tuple[str, _Step]], business: str, uc_id: str | None,
                     name: str | None) -> _Row:
    _require(uc_id is not None and name is not None,
             "--business-from also requires --uc-id and --name.")
    start = next((i for i, (_, s) in enumerate(tagged) if s.tf == business), None)
    _require(start is not None, "The first business TF must contain a retained exchange.")
    steps: list[JSONValue] = []
    for step, group in groupby(tagged[start:], key=lambda row: row[1]):
        identifier = f"step{step.number}"
        steps.append({"id": identifier, "name": step.label if _IDENTIFIER.fullmatch(step.label)
                      else identifier, "controller": "SC", "exchange_ids": [e for e, _ in group],
                      "substeps": []})
    return {"uc_id": uc_id, "name": name, "prerequisites": [e for e, _ in tagged[:start]],
            "steps": steps}


def _groups(layout: _Row, owners: dict[str, _Step], *, recorded: bool) -> Iterator[_Row]:
    for tf, ids in groupby(cast(list[str], layout["prerequisites"]), key=lambda e: owners[e].tf):
        members = list(ids)
        fragment: _Row = {"name": tf, "prerequisites": cast(JSONValue, members)}
        if recorded:
            steps: list[JSONValue] = []
            for marker, group in groupby(members, key=owners.__getitem__):
                identifier = f"step{marker.number}"
                steps.append({"id": identifier, "exchange_ids": list(group),
                              "name": marker.label if _IDENTIFIER.fullmatch(marker.label)
                              else identifier})
            fragment["prerequisite_steps"] = steps
        yield fragment
    by_step: list[tuple[str, str]] = []
    for step in cast(list[_Row], layout["steps"]):
        names = {owners[e].tf for e in cast(list[str], step["exchange_ids"])}
        _require(len(names) == 1, "Business step crosses a TF boundary or has no traffic. "
                 "Assign the layout explicitly; no step was split or guessed.")
        by_step.append((names.pop(), cast(str, step["id"])))
    for tf, related in groupby(by_step, key=lambda p: p[0]):
        yield {"name": tf, "steps": [s for _, s in related]}


def propose(app: Application, workspace: Path, revision: int, map_file: Path, map_sha256: str, *,
            layout_file: Path | None, business_from: str | None, uc_id: str | None,
            name: str | None, source: Path | None, selection: Path | None,
            before_http1: Path | None, output: Path | None
            ) -> _Row:
    _require((source is None) == (selection is None), "Use --source and --selection together.")
    _require(business_from is not None or uc_id is None and name is None,
             "--uc-id and --name apply only to --business-from.")
    raw = read_limited(map_file, _MAP_LIMIT, private=True)
    _require(sha256(raw).hexdigest() == map_sha256, "Map digest differs from the supplied pin.")
    check_json_budget(raw)
    doc = metadata_object(raw)
    assignments = _assignments(doc)
    snap, capture, grouping = app._load(workspace, revision)
    before = snap.raw_bytes
    if before_http1 is not None:
        before = read_limited(before_http1, MAX_CAPTURE_BYTES, private=True)
        verify_http1_derivation(before, snap.raw_bytes)
    pin = sha256(before).hexdigest()
    count = cast(int, doc["entry_count"])
    indices = list(range(len(capture.exchanges)))
    selection_pin = None
    if source is not None and selection is not None:
        indices, pin, selection_pin = verified_indices(source, selection, before,
                                                       source_count=count)
    else:
        _require(len(indices) == count, "TF map count differs from the imported HAR.")
    _require(pin in (doc["capture_sha256"], doc["annotated_sha256"]),
             "TF map does not pin these HAR bytes. Do not match by position or URL.")
    _require(all(i in assignments for i in indices), "Retained exchange has no confirmed TF.")
    tagged = [(e.id, assignments[i]) for e, i in zip(capture.exchanges, indices, strict=True)]
    _require(all(a[1].number <= b[1].number for a, b in zip(tagged, tagged[1:], strict=False)),
             "Recorder step order conflicts with HAR order. Review an explicit layout.")
    existing = snap.scenario.get("jmeter_layout")
    if layout_file:
        layout = metadata_object(read_limited(layout_file, _CHANGE_LIMIT, private=True))
    elif business_from is not None:
        _require(existing is None, "An approved layout exists. Omit --business-from to reuse it.")
        layout = _recorded_layout(tagged, business_from, uc_id, name)
    else:
        _require(isinstance(existing, dict), "Supply --layout or --business-from with UC details.")
        layout = dict(cast(_Row, existing))
    if existing is not None:
        _require(existing == layout, "Base layout differs from the pinned revision.")
    validate_layout(layout, grouping.ordered_exchange_ids)
    fragments = list(_groups(layout, dict(tagged), recorded=business_from is not None))
    if "fragments" in layout:
        declared = cast(list[_Row], layout["fragments"])
        _require([{k: v for k, v in f.items() if k != "prerequisite_steps"}
                  for f in declared] == fragments,
                 "Existing named fragments differ. Review an explicit layout change.")
        fragments = declared
    layout = {**layout, "fragments": cast(JSONValue, fragments)}
    ops: list[JSONValue] = []
    if snap.scenario["schema_version"] == "1.5":
        ops.append({"op": "upgrade_jmeter_layout"})
    ops.append({"op": "set_jmeter_layout", "layout": layout})
    seed = canonical_bytes([snap.workspace_id, revision, map_sha256, selection_pin, layout])
    change: _Row = {"schema_version": "1.0", "change_id": "tf-" + sha256(seed).hexdigest()[:40],
                    "base_revision": revision, "author": "har2load-layout-proposal",
                    "rationale": f"Proposed fragment grouping; map SHA-256 {map_sha256}; "
                                 f"mapped source {pin}; workspace capture {capture.sha256}; "
                                 f"selection receipt {selection_pin or 'none'}",
                    "evidence": [{"exchange_id": tagged[0][0], "location": "/request"}],
                    "operations": ops}
    app.editor.apply(snap.scenario, capture, grouping, ChangeSet.parse(change))  # dry run
    data = canonical_bytes(change)
    _require(len(data) <= _CHANGE_LIMIT, "Proposed changeset exceeds the apply size limit.")
    if output is not None:
        inputs = (workspace, map_file, layout_file, source, selection, before_http1)
        _require(not inside_input(output, (p for p in inputs if p is not None)),
                 "Choose a new file outside inputs and workspace.")
        publish_new(output, data, prefix="TF_PROPOSAL")
    summary: list[JSONValue] = [{"name": f["name"], "role": "prerequisite" if "prerequisites" in f
                                else "business", "exchange_count": sum(
                                    s.tf == f["name"] for _, s in tagged)} for f in fragments]
    return envelope("layout.fragments", {
        "change_sha256": sha256(data).hexdigest(), "map_sha256": map_sha256,
        "capture_sha256": capture.sha256, "selection_sha256": selection_pin,
        "write_performed": output is not None, "workspace_changed": False, "fragments": summary,
    }, workspace_id=snap.workspace_id, scenario_revision=revision)
