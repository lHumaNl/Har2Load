"""Synthetic structural tests; no native execution or input manifests."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load.domain import Har2LoadError
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter_composition import compose_jmx
from har2load.shared_steps import SharedBlock, StepUse
from tests.test_jmeter import prop
from tests.test_jmeter_composition import FIRST, SECOND, generated

NAME = "TF_Shared_Catalog"
PIN = "a" * 64


def block(left: tuple[str, ...], right: tuple[str, ...], name: str = NAME) -> SharedBlock:
    return SharedBlock(name, (StepUse(FIRST, PIN, left), StepUse(SECOND, PIN, right)))


def static(*paths: str, prefix: str = "") -> RequestPlan:
    groups = tuple(NativeGroup(f"{prefix}g{i}", path, (f"{prefix}r{i}",))
                   for i, path in enumerate(paths, 1))
    requests = tuple(NativeRequest(g.exchange_ids[0], g.id, "GET", "https://example.invalid/" + p)
                     for g, p in zip(groups, paths, strict=True))
    return RequestPlan(requests, groups)


def compose(one: RequestPlan, two: RequestPlan, *blocks: SharedBlock) -> ET.Element:
    return ET.fromstring(compose_jmx([(FIRST, generated(one)), (SECOND, generated(two))],
                                     shared_steps=blocks))


def branch(tree: ET.Element, name: str) -> ET.Element:
    top = tree[0][1]
    return next(children for node, children in zip(top[::2], top[1::2], strict=True)
                if node.get("testname") == name)


def contents(tree: ET.Element) -> list[str]:
    return [node[0][-1].text if node.tag == "ModuleController" else prop(node, "TestPlan.comments")
            for node in tree[::2]]


def test_middle_and_end_ranges_keep_complete_steps_and_independent_debug_groups() -> None:
    one = static("a", "b", "c", "d")
    two = static("x", "y", "b", "c", prefix="z")
    tree = compose(one, two, block(("g2", "g3"), ("zg3", "zg4")))
    assert contents(branch(tree, FIRST)) == ["g1", NAME, "g4"]
    assert contents(branch(tree, SECOND)) == ["zg1", "zg2", NAME]
    assert contents(branch(tree, NAME)) == ["g2", "g3"]
    assert len(list(tree.iter("TransactionController"))) == 6
    for index, label in enumerate((FIRST, SECOND), 1):
        call = branch(tree, label)[index * 2]
        assert [n.text for n in call[0]] == ["Test Plan", "Har2Load", NAME]
        assert branch(tree, "DebugTG_" + label).find("CookieManager") is not None
    assert not list(branch(tree, NAME).iter("UserParameters"))


def blocked(one: RequestPlan, two: RequestPlan, *blocks: SharedBlock) -> Har2LoadError:
    with pytest.raises(Har2LoadError) as exc:
        compose(one, two, *blocks)
    assert exc.value.code.startswith("COMPOSE_SHARED_") and exc.value.exit_code == 3
    assert "PRIVATE" not in str(exc.value) and "#" in str(exc.value)
    return exc.value


@pytest.mark.parametrize("left,right", [
    (("g1", "g3"), ("g1", "g2")), (("g2", "g1"), ("g1", "g2")),
    (("g1", "g1"), ("g1", "g2")), (("PRIVATE",), ("g1",)),
    (("g1",), ("g1", "g2")), ((), ()),
])
def test_selection_is_complete_ordered_and_contiguous(left: tuple, right: tuple) -> None:
    one = static("a", "a", "a")
    blocked(one, one, block(left, right))


def test_overlap_and_case_insensitive_fragment_name_collisions() -> None:
    one = static("a", "a", "a")
    first = block(("g1", "g2"), ("g1", "g2"))
    blocked(one, one, first, block(("g2",), ("g3",), "TF_Shared_Other"))
    collision = block(("g1",), ("g1",), "TF_uc1.1")
    assert blocked(one, one, collision).code == "COMPOSE_SHARED_NAME"


def test_two_disjoint_blocks_declared_in_reverse_order() -> None:
    one = static("a", "b", "c")
    tree = compose(one, one, block(("g3",), ("g3",)),
                   block(("g1",), ("g1",), "TF_Shared_Other"))
    assert contents(branch(tree, FIRST)) == ["TF_Shared_Other", "g2", NAME]
    assert contents(branch(tree, SECOND)) == ["TF_Shared_Other", "g2", NAME]


@pytest.mark.parametrize("difference", ["method", "query", "extra", "order", "body", "type"])
def test_static_wire_field_differences_block(difference: str) -> None:
    one = static("a?x=1&x=2")
    headers = (("Content-Type", "text/plain"), ("X-Tag", "synthetic"))
    request = replace(one.requests[0], method="POST", headers=headers, body=b"PRIVATE data")
    one = replace(one, requests=(request,))
    overrides = {"method": {"method": "PUT"}, "query": {"url": request.url + "&extra=PRIVATE"},
                 "extra": {"headers": (*headers, ("X-Extra", "PRIVATE"))},
                 "order": {"headers": headers[::-1]}, "body": {"body": b"different"},
                 "type": {"headers": (("Content-Type", "application/json"), headers[1])}}
    other = replace(one, requests=(replace(request, **overrides[difference]),))
    blocked(one, other, block(("g1",), ("g1",)))


@pytest.mark.parametrize("first_visible", [True, False])
def test_shared_query_cannot_change_caller_label_visibility(first_visible: bool) -> None:
    model = static("catalog?key=PRIVATE_QUERY")
    inputs = [(label, jmeter.JMeterGenerator(include_query=visible).generate(model)
               .files[jmeter.ARTIFACT]) for label, visible in
              ((FIRST, first_visible), (SECOND, not first_visible))]
    assert compose_jmx(inputs)
    with pytest.raises(Har2LoadError) as error:
        compose_jmx(inputs, shared_steps=(block(("g1",), ("g1",)),))
    assert error.value.code == "COMPOSE_SHARED_MISMATCH"
    assert "PRIVATE_QUERY" not in str(error.value)


def test_equivalent_static_source_bytes_do_not_make_editable_and_raw_interchangeable() -> None:
    model = static("catalog?key=%41")
    inputs = [(label, jmeter.JMeterGenerator(argument_mode=mode).generate(model)
               .files[jmeter.ARTIFACT]) for label, mode in ((FIRST, "editable"), (SECOND, "auto"))]
    assert compose_jmx(inputs)
    with pytest.raises(Har2LoadError) as error:
        compose_jmx(inputs, shared_steps=(block(("g1",), ("g1",)),))
    assert error.value.code == "COMPOSE_SHARED_MISMATCH"


def test_unknown_uc_or_single_caller_is_not_a_shared_fragment() -> None:
    one = static("a")
    first = block(("g1",), ("g1",))
    for uses in (first.uses[:1], first.uses[:1] * 2,
                 (first.uses[0], replace(first.uses[1], uc="TF_PRIVATE"))):
        blocked(one, one, replace(first, uses=uses))


def test_nonparticipants_are_unchanged_and_sharing_adds_no_runtime() -> None:
    one, other = generated(static("b")), generated(static("a"))
    inputs = [(FIRST, one), (SECOND, one), ("TF_Other", other)]
    legacy = compose_jmx(inputs)
    assert legacy == compose_jmx(inputs, shared_steps=())
    tree = ET.fromstring(compose_jmx(inputs, shared_steps=(block(("g1",), ("g1",)),)))
    for label in ("TF_Other", "DebugTG_TF_Other"):
        assert ET.tostring(branch(tree, label)) == ET.tostring(branch(ET.fromstring(legacy), label))
    assert not any(n.tag.startswith("JSR223") or n.tag == "UserParameters" for n in tree.iter())


def test_like_requests_cannot_be_reordered_across_step_boundaries() -> None:
    one, other = static("a", "b"), static("b", "a")
    err = blocked(one, other, block(("g1", "g2"), ("g1", "g2")))
    assert str(err) == "Shared block #1, use #2, group position #1: composition is blocked."


def test_output_cap_still_applies_after_adding_shared_fragments(monkeypatch: pytest.MonkeyPatch
                                                               ) -> None:
    data = generated(static("a", "b", "c", "d"))
    inputs = [(FIRST, data), (SECOND, data)]
    blocks = (block(("g2",), ("g2",)),)
    exact = len(compose_jmx(inputs, shared_steps=blocks))
    assert exact > len(data)
    monkeypatch.setattr(jmeter, "MAX_GENERATED_BYTES", exact - 1)
    with pytest.raises(Har2LoadError) as exc:
        compose_jmx(inputs, shared_steps=blocks)
    assert exc.value.code == "COMPOSE_SHARED_LIMIT"


def test_three_calls_resolve_one_definition() -> None:
    data = generated(static("items"))
    labels = (FIRST, SECOND, "TF_Third")
    decision = SharedBlock(NAME, tuple(StepUse(label, PIN, ("g1",)) for label in labels))
    tree = ET.fromstring(compose_jmx([(label, data) for label in labels], shared_steps=(decision,)))
    assert len(list(tree.iter("HTTPSamplerProxy"))) == 1
    assert len(list(tree.iter("CookieManager"))) == 3
    for label in labels:
        assert contents(branch(tree, label)) == [NAME]
