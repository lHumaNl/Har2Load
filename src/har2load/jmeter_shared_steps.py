"""Factor pinned ranges of equivalent requests in verified static generator trees only."""

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Never, Self

from har2load import jmeter
from har2load.domain import Har2LoadError
from har2load.generation_types import NativeRequest, RequestPlan
from har2load.shared_steps import TF_LABEL, SharedBlock, StepUse

_COMMENTS = "stringProp[@name='TestPlan.comments']"
type _Pair = tuple[ET.Element, ET.Element]


@dataclass(frozen=True)
class _Position:
    block: int
    use: int = 0
    step: int = 0

    def reject(self, code: str) -> Never:
        where = f"Shared block #{self.block}"
        if self.use:
            where += f", use #{self.use}"
        if self.step:
            where += f", group position #{self.step}"
        raise Har2LoadError("COMPOSE_SHARED_" + code, where + ": composition is blocked.", 3)


def _pairs(branch: ET.Element) -> Iterator[_Pair]:
    return zip(branch[::2], branch[1::2], strict=True)


@dataclass
class Caller:
    plan: RequestPlan
    wrapped: ET.Element
    include_query: bool

    def select(self, ids: tuple[str, ...], pos: _Position) -> list[_Pair]:
        # A previous replacement is a ModuleController and cannot be selected twice.
        available = list(_pairs(self.wrapped))
        by_id = {n.findtext(_COMMENTS): i for i, (n, _) in enumerate(available)
                 if n.tag == "GenericController"}
        start = by_id.get(ids[0]) if ids else None
        if start is None:
            _Position(pos.block, pos.use, 1).reject("RANGE")
        for step, group in enumerate(ids, 1):
            if by_id.get(group) != start + step - 1:
                _Position(pos.block, pos.use, step).reject("RANGE")
        return available[start:start + len(ids)]

    def replace(self, steps: list[_Pair], target: str) -> None:
        index = list(self.wrapped).index(steps[0][0])
        tree = ET.Element("hashTree")
        module, _ = jmeter._component(tree, "ModuleController", "ModuleControllerGui",
                                      "MC_" + target)
        path = ET.SubElement(module, "collectionProp", name="ModuleController.node_path")
        for i, segment in enumerate(("Test Plan", jmeter.PLAN_NAME, target)):
            jmeter._property(path, str(i), segment)
        self.wrapped[index:index + len(steps) * 2] = list(tree)


@dataclass
class _Use:
    caller: Caller
    steps: list[_Pair]
    signatures: list[tuple[object, ...]] = field(default_factory=list)

    @classmethod
    def prepare(cls, caller: Caller, use: StepUse, pos: _Position) -> Self:
        item = cls(caller, caller.select(use.groups, pos))
        by_id = {g.id: g for g in caller.plan.groups}
        groups = [by_id[key] for key in use.groups]
        requests = {r.id: r for r in caller.plan.requests}
        for i, group in enumerate(groups, 1):
            nodes = item.steps[i - 1][1].iter("HTTPSamplerProxy")
            item.signatures.append(tuple(
                _signature(requests[key], node, caller.include_query)
                for key, node in zip(group.exchange_ids, nodes, strict=True)))
        return item


def _signature(req: NativeRequest, node: ET.Element, include_query: bool) -> tuple[object, ...]:
    # A single shared sampler has only one GUI and result label. Do not expose
    # query text in a caller which hid it, or substitute editable rows for raw data.
    named = node.find("elementProp[@guiclass='HTTPArgumentsPanel']") is not None
    return (req.method, req.url, req.headers, req.body, req.label_path_bindings,
            req.label_query_bindings, include_query and "?" in req.url, named)


def _equivalent(reference: _Use, candidate: _Use, pos: _Position) -> None:
    if len(reference.steps) != len(candidate.steps):
        missing = min(len(reference.steps), len(candidate.steps)) + 1
        _Position(pos.block, pos.use, missing).reject("RANGE")
    for i, (a, b) in enumerate(zip(reference.signatures, candidate.signatures, strict=True), 1):
        if a != b:
            _Position(pos.block, pos.use, i).reject("MISMATCH")


def _lower_block(output: ET.Element, callers: dict[str, Caller], block: SharedBlock,
                 ordinal: int) -> None:
    names = {node.get("testname", "").lower() for node, _ in _pairs(output)}
    if not TF_LABEL.fullmatch(block.name) or block.name.lower() in names:
        _Position(ordinal).reject("NAME")
    if len(block.uses) < 2 or len({u.uc for u in block.uses}) != len(block.uses):
        _Position(ordinal).reject("RANGE")
    uses: list[_Use] = []
    for i, use in enumerate(block.uses, 1):
        pos = _Position(ordinal, i)
        if use.uc not in callers:
            pos.reject("RANGE")
        item = _Use.prepare(callers[use.uc], use, pos)
        if uses:
            _equivalent(uses[0], item, pos)
        uses.append(item)
    _publish_block(output, block.name, uses)


def _publish_block(output: ET.Element, name: str, uses: list[_Use]) -> None:
    _, shared = jmeter._component(output, "TestFragmentController", "TestFragmentControllerGui",
                                  name)
    for use in uses:
        use.caller.replace(use.steps, name)
    for pair in uses[0].steps:
        shared.extend(pair)


def lower_shared_steps(output: ET.Element, callers: dict[str, Caller],
                       blocks: tuple[SharedBlock, ...]) -> None:
    """Transform a private unpublished tree; an error discards the entire composition."""
    for ordinal, block in enumerate(blocks, 1):
        _lower_block(output, callers, block, ordinal)
