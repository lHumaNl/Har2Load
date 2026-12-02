"""Synthetic, revision-pinned UC layout model contracts. No native execution."""

from copy import deepcopy
from pathlib import Path

import pytest
from test_extensions import block
from test_native_input_schema import operation as native_input
from test_parameters import capture, grouping
from test_source_order_policy import source

from har2load.domain import Capture, GroupingPolicy, Har2LoadError, JSONValue
from har2load.grouping import StepGrouper
from har2load.jmeter_layout import MAX_EXCHANGES, MAX_NODES, validate_layout
from har2load.scenario import ChangeSet, ScenarioEditor
from har2load.workspace import WorkspaceSnapshot, WorkspaceStore

EDITOR = ScenarioEditor()
UPGRADE: dict[str, JSONValue] = {"op": "upgrade_jmeter_layout"}
IDS = ("ex_a", "ex_b", "ex_c")


def step(**updates: JSONValue) -> dict[str, JSONValue]:
    return {"id": "step1", "name": "FillData", "controller": "TC",
            "exchange_ids": list(IDS[1:]), "substeps": [], **updates}


def child(**updates: JSONValue) -> dict[str, JSONValue]:
    return {"id": "sub1", "name": "SelectRoom", "exchange_ids": list(IDS[1:]), **updates}


def layout(**updates: JSONValue) -> dict[str, JSONValue]:
    return {"uc_id": "UC1.3", "name": "CreateBooking", "prerequisites": [IDS[0]],
            "steps": [step(substeps=[child()])], **updates}


def assign(value: JSONValue) -> dict[str, JSONValue]:
    return {"op": "set_jmeter_layout", "layout": value}


def change(src: Capture, revision: int, *operations: JSONValue) -> ChangeSet:
    return ChangeSet.parse({
        "schema_version": "1.0", "change_id": f"change-{revision}", "base_revision": revision,
        "author": "author", "rationale": "Declare or clear UC boundaries explicitly.",
        "evidence": [{"exchange_id": src.exchanges[0].id, "location": ""}],
        "operations": list(operations),
    })


def test_checked_replacement_allows_empty_ui_actions_and_duplicate_display_names() -> None:
    empty = step(id="empty", exchange_ids=[], controller="SC")
    nested: list[JSONValue] = [child(id="emptyChild", exchange_ids=[]), child()]
    value = layout(steps=[empty, step(substeps=nested)])
    original = deepcopy(value)
    validate_layout(value, IDS)
    assert value == original
    validate_layout(layout(prerequisites=[], steps=[step(exchange_ids=list(IDS))]), IDS)


@pytest.mark.parametrize("value", [
    None, [], {}, layout(uc_id="1.3"), layout(uc_id="UC1."), layout(uc_id="UC1..3"),
    layout(uc_id="UC\u0661"), layout(uc_id="UC" + "0" * 31),
    layout(name="${private}"), layout(name="Two Words"), layout(name="N" * 65),
    layout(name="Caf\u00e9"), layout(extra=True), layout(steps=[]), layout(steps=None),
    layout(steps=[step(controller=[])]), layout(steps=[step(controller="tc")]),
    layout(steps=[step(extra="unsupported")]), layout(steps=[step(substeps=None)]),
    layout(steps=[step(substeps=[child(extra=True)])]), layout(steps=[step(id="")]),
    layout(steps=[step(substeps=[child(name="")])]),
    layout(prerequisites=[["ex_a"]]), layout(steps=[step(substeps=[child(exchange_ids=[True])])]),
    layout(steps=[step(id="UC1")], uc_id="UC1"),
    layout(steps=[step(id="s", substeps=[child(id="s")])]),
    layout(steps=[step(substeps=[child()]), step(id="sub1", exchange_ids=[])]),
    layout(steps=[step(substeps=[child(exchange_ids=[IDS[1]])])]),
    layout(steps=[step(substeps=[child(exchange_ids=list(reversed(IDS[1:])))])]),
    layout(prerequisites=list(IDS), steps=[step(exchange_ids=[])]),
    layout(prerequisites=[IDS[2]], steps=[step(exchange_ids=list(IDS[:2]))]),
    layout(prerequisites=["unknown"]), layout(prerequisites=[IDS[1]]),
    layout(steps=[step(exchange_ids=[IDS[1]])]),
    layout(steps=[step(exchange_ids=[IDS[2], IDS[1]])]),
])
def test_malformed_incomplete_duplicate_or_reordered_layout(value: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as error:
        validate_layout(value, IDS)
    assert error.value.code == "JMETER_LAYOUT_INVALID"
    assert "private" not in str(error.value)


@pytest.mark.parametrize("field", ["uc_id", "name", "prerequisites", "steps"])
def test_all_top_level_fields_required(field: str) -> None:
    value = layout()
    del value[field]
    with pytest.raises(Har2LoadError):
        validate_layout(value, IDS)


@pytest.mark.parametrize("nested,field", [
    (False, "id"), (False, "name"), (False, "controller"), (False, "exchange_ids"),
    (False, "substeps"), (True, "id"), (True, "name"), (True, "exchange_ids"),
])
def test_all_node_fields_required(nested: bool, field: str) -> None:
    node = child() if nested else step()
    del node[field]
    value = layout(steps=[step(substeps=[node]) if nested else node])
    with pytest.raises(Har2LoadError):
        validate_layout(value, IDS)


def test_bounded_aggregate_steps_substeps_and_exchanges() -> None:
    children: list[JSONValue] = [child(id=f"s{i}", exchange_ids=[]) for i in range(MAX_NODES - 2)]
    validate_layout(layout(steps=[step(substeps=[*children, child()])]), IDS)
    with pytest.raises(Har2LoadError):
        validate_layout(layout(steps=[step(substeps=[*children, child(), child(id="overflow")])]),
                        IDS)
    ids = [f"ex_{i}" for i in range(MAX_EXCHANGES)]
    validate_layout(layout(prerequisites=list(ids[:-1]), steps=[step(exchange_ids=[ids[-1]])]), ids)
    with pytest.raises(Har2LoadError):
        validate_layout(layout(prerequisites=list(ids), steps=[step(exchange_ids=["next"])]),
                        [*ids, "next"])


@pytest.mark.parametrize("operation", [
    {"op": "upgrade_jmeter_layout", "layout": None}, {"op": "set_jmeter_layout"},
    {"op": "set_jmeter_layout", "layout": None, "extra": True}, assign([]),
    assign(layout(steps=[step(substeps=[child(id="step1")])])),
])
def test_bad_changes_rejected_before_applying(operation: JSONValue) -> None:
    with pytest.raises(Har2LoadError) as error:
        change(capture(), 1, operation)
    assert error.value.code == "CHANGE_INVALID"


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.2", "1.3", "1.4", "1.6"])
def test_upgrade_only_from_exact_predecessor(version: str) -> None:
    src, groups = capture(), grouping()
    original = EDITOR.initial(src, groups, schema_version=version)
    with pytest.raises(Har2LoadError):
        EDITOR.apply(original, src, groups, change(src, 1, UPGRADE))


def test_upgrade_before_set_even_for_clear_and_validate_stored_layout() -> None:
    src, groups = capture(), grouping()
    original = EDITOR.initial(src, groups)
    assert original["schema_version"] == "1.5" and "jmeter_layout" not in original
    with pytest.raises(Har2LoadError, match="upgrade_jmeter_layout"):
        EDITOR.apply(original, src, groups, change(src, 1, assign(None), UPGRADE))
    upgraded = EDITOR.apply(original, src, groups, change(src, 1, UPGRADE))
    assert upgraded == {**original, "schema_version": "1.6", "revision": 2, "jmeter_layout": None}
    for bad in [{**original, "jmeter_layout": None}, {**upgraded, "jmeter_layout": layout()},
                {k: v for k, v in upgraded.items() if k != "jmeter_layout"}]:
        with pytest.raises(Har2LoadError):
            EDITOR.validate(bad, src, groups)


def test_upgrade_keeps_native_input_and_authored_runtime_abi() -> None:
    src, groups = capture(), grouping()
    model = EDITOR.initial(src, groups)
    runtime: JSONValue = {"op": "upsert_code_block", "block": block(runtime_abi="scalar_body_v1")}
    operations: list[JSONValue] = [native_input(initial_value="seed"), runtime]
    before = EDITOR.apply(model, src, groups, change(src, 1, *operations))
    after = EDITOR.apply(before, src, groups, change(src, 2, UPGRADE))
    assert after == {**before, "schema_version": "1.6", "jmeter_layout": None, "revision": 3}
    EDITOR.validate(EDITOR.apply(after, src, groups, change(src, 3, *operations)), src, groups)


@pytest.mark.parametrize("from_har", [False, True])
def test_conflicting_legacy_order_rejected_not_repaired(from_har: bool) -> None:
    src = source()
    groups = StepGrouper().group(src, policy=GroupingPolicy.LEGACY_TIMESTAMP)
    ids = tuple(ex.id for ex in src.exchanges)
    assert groups.ordered_exchange_ids != ids
    revised = EDITOR.initial(src, groups, schema_version="1.6")
    members = ids if from_har else groups.ordered_exchange_ids
    value = layout(prerequisites=[], steps=[step(exchange_ids=list(members))])
    with pytest.raises(Har2LoadError, match="conflicts with HAR order"):
        EDITOR.apply(revised, src, groups, change(src, 1, assign(value)))
    assert revised["ordered_exchange_ids"] == list(groups.ordered_exchange_ids)
    assert revised["revision"] == 1 and revised["jmeter_layout"] is None


def commit(store: WorkspaceStore, path: Path, src: Capture, edit: ChangeSet) -> None:
    def transform(snapshot: WorkspaceSnapshot) -> dict[str, JSONValue]:
        return EDITOR.apply(snapshot.scenario, src, StepGrouper().group(src), edit)

    store.transact(path, edit.document, transform)


def test_audited_set_replacement_and_clear_keep_pinned_revisions(tmp_path: Path) -> None:
    src, store, path = source(), WorkspaceStore(), tmp_path / "workspace"
    groups = StepGrouper().group(src)
    a, b, c = groups.ordered_exchange_ids
    old = layout(prerequisites=[a], steps=[step(exchange_ids=[b, c])])
    new = layout(prerequisites=[], steps=[step(exchange_ids=[a, b, c], controller="SC")])
    expected = [EDITOR.initial(src, groups)]
    store.create(path, src.raw_bytes, expected[0])
    for operations in [(UPGRADE, assign(old)), (assign(new),), (assign(None),)]:
        edit = change(src, len(expected), *operations)
        expected.append(EDITOR.apply(expected[-1], src, groups, edit))
        commit(store, path, src, edit)
    pinned = [store.load(path, revision=i).scenario for i in range(1, len(expected) + 1)]
    assert pinned == expected
    assert "jmeter_layout" not in pinned[0]
    assert [model["jmeter_layout"] for model in pinned[1:]] == [old, new, None]
    assert all(model["ordered_exchange_ids"] == list(groups.ordered_exchange_ids)
               for model in pinned)
