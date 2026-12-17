"""Fold explicitly verified JSON fan-outs in the native tree, before serialization."""

import re
import xml.etree.ElementTree as ET
from typing import cast

from har2load import jmeter
from har2load.domain import JSONValue
from har2load.jmeter_presentation import EXCHANGE_PROPERTY
from har2load.row_loop_model import body_name, counter_name, templates

type Row = dict[str, JSONValue]
_BODY = ("elementProp[@name='HTTPsampler.Arguments']/collectionProp/elementProp/"
         "stringProp[@name='Argument.value']")
_MARKER = f"stringProp[@name='{EXCHANGE_PROPERTY}']"
_MISMATCH = "JMETER_ROW_LOOP_TEMPLATE_MISMATCH"


def _indexed(name: str, index: str) -> str:
    return "${__V(" + name + "_" + index + ")}"


def _counter(tree: ET.Element, name: str) -> None:
    node, _ = jmeter._component(tree, "CounterConfig", "CounterConfigGui", name + " <<< Counter")
    for prop, value in (("start", "1"), ("end", ""), ("incr", "1"), ("format", ""),
                        ("name", name), ("per_user", True), ("reset_on_tg_iteration", True)):
        jmeter._property(node, "CounterConfig." + prop, value)


def _extract(tree: ET.Element, name: str, expression: str, *, projection: bool) -> None:
    if projection:
        tag, label = "JMESPathExtractor", "JSON JMESPath Extractor"
        props = {"JMESExtractor.referenceName": name, "JMESExtractor.jmesPathExpr": expression,
                 "JMESExtractor.matchNumber": "-1", "JMESExtractor.defaultValue": "ERROR_" + name}
    else:
        tag, label = "JSONPostProcessor", "JSON Extractor"
        props = {"JSONPostProcessor.referenceNames": name,
                 "JSONPostProcessor.jsonPathExprs": expression,
                 "JSONPostProcessor.match_numbers": "-1",
                 "JSONPostProcessor.defaultValues": "ERROR_" + name}
    node, _ = jmeter._component(tree, tag, tag + "Gui", name + " <<< " + label)
    for key, value in props.items():
        jmeter._property(node, key, value)
    if not projection:
        jmeter._property(node, "JSONPostProcessor.compute_concat", False)


def _template(tree: ET.Element, loop: Row, slot: int, index: str,
              exports: set[str]) -> tuple[str, str, bool]:
    template = templates(loop)[slot]
    fields = cast(list[Row], template["fields"])
    constants = {k: str(v).lower() for k, v in cast(Row, template["constants"]).items()}
    path = cast(str, loop["path"])
    optional = next((f for f in fields if f.get("optional")), None)
    if optional is not None:
        # A missing property is NOT an empty JSONPath match. Project the entire
        # request per row so the missing member cannot shift any following pair.
        def obj(members: list[Row]) -> str:
            parts = [f"{f['target']}:{f['source']}" for f in members]
            parts.extend(f"{k}:`{v}`" for k, v in constants.items())
            return "{" + ",".join(parts) + "}"

        name = body_name(loop, slot)
        without = obj([f for f in fields if f is not optional])
        expr = f"map(&({optional['source']} && {obj(fields)} || {without}), {path[2:]})"
        _extract(tree, name, expr, projection=True)
        return name, _indexed(name, index), True

    pairs = []
    for field in fields:
        name = cast(str, field["name"])
        if name not in exports:
            _extract(tree, name, path + "[*]." + str(field["source"]), projection=False)
            exports.add(name)
        pairs.append(f'"{field["target"]}":"{_indexed(name, index)}"')
    pairs.extend(f'"{k}":{v}' for k, v in constants.items())
    return cast(str, fields[0]["name"]), "{" + ",".join(pairs) + "}", False


def _normalized(node: ET.Element, children: ET.Element, body: str, first: str) -> bytes:
    values = node.findall(_BODY)
    marker = node.find(_MARKER)
    if (marker is None or len(values) != 1
            or node.findtext("boolProp[@name='HTTPSampler.postBodyRaw']") != "true"
            or any(n.tag != "HeaderManager" for n in children[::2])):
        raise jmeter._Rejected(_MISMATCH)
    marker.text = first
    values[0].text = body
    return b"".join(ET.tostring(item, encoding="utf-8") for item in (node, children))


def _fold(parent: ET.Element, ids: list[str], loop: Row, locators: dict[str, Row],
          legacy: bool) -> tuple[int, int]:
    producer = cast(str, loop["producer_id"])
    start = next((i + 2 for i in range(0, len(parent), 2)
                  if parent[i].findtext(_MARKER) == producer), -1)
    if start < 0 or start + 2 * len(ids) > len(parent):
        raise jmeter._Rejected(_MISMATCH)
    controller = "LC_" + str(loop["name"])
    index = ("${__intSum(${__jm__" + controller + "__idx},1)}" if legacy
             else "${" + counter_name(loop) + "}")
    width = len(templates(loop))
    exports: set[str] = set()
    rendered = [_template(parent[start - 1], loop, slot, index, exports) for slot in range(width)]
    count = rendered[0][0]
    signatures: dict[int, bytes] = {}
    for offset, identifier in enumerate(ids):
        row, slot = divmod(offset, width)
        position = start + 2 * offset
        node, children = parent[position:position + 2]
        if node.tag != "HTTPSamplerProxy" or node.findtext(_MARKER) != identifier:
            raise jmeter._Rejected(_MISMATCH)
        signature = _normalized(node, children, rendered[slot][1], ids[slot])
        if signatures.setdefault(slot, signature) != signature:
            raise jmeter._Rejected(_MISMATCH)
        loc = locators[identifier]
        path = cast(list[JSONValue], loc["component_path"])
        loc["component_path"] = [*path[:-1], controller, path[-1]]
        details: Row = {"controller": controller, "ordinal": row + 1,
                        "template_exchange_id": ids[slot], "producer_id": producer,
                        "count_variable": count + "_matchNr"}
        if not legacy:
            details.update(counter=counter_name(loop), request_slot=slot + 1,
                           requests_per_row=width)
        loc["row_loop"] = details
    branch = ET.Element("hashTree")
    node, tree = jmeter._component(branch, "LoopController", "LoopControlPanel", controller)
    jmeter._property(node, "LoopController.continue_forever", False)
    jmeter._property(node, "LoopController.loops", "${" + count + "_matchNr}")
    if not legacy:
        _counter(tree, counter_name(loop))
    tree.extend(parent[start:start + 2 * width])
    parent[start:start + 2 * len(ids)] = list(branch)
    return len(exports), sum(item[2] for item in rendered)


def _names(loop: Row, legacy: bool) -> set[str]:
    names = {str(loop["name"])}
    for spec in templates(loop):
        names.update(str(f["name"]) for f in cast(list[Row], spec["fields"]))
    generated = [] if legacy else [counter_name(loop)]
    if "requests" in loop:
        generated.extend(body_name(loop, i) for i in range(len(templates(loop))))
    if not names.isdisjoint(generated) or len(set(generated)) != len(generated):
        raise jmeter._Rejected("JMETER_ENVIRONMENT_NAME_COLLISION")
    return names.union(generated)


def install(root: ET.Element, maps: list[Row], loops: list[Row], metadata: Row, *,
            legacy: bool, reserved: frozenset[str]) -> None:
    parents = {node.findtext(_MARKER): tree for tree in root.iter("hashTree")
               for node in tree[::2] if node.tag == "HTTPSamplerProxy"}
    locators = {cast(str, row["entity_id"]): cast(Row, row["locator"]) for row in maps
                if row["kind"] == "request"}
    existing = {n.text for n in root.iter("stringProp") if n.get("name") in (
        "JSONPostProcessor.referenceNames", "JMESExtractor.referenceName",
        "RegexExtractor.refname", "BoundaryExtractor.refname") and n.text}
    existing.update(n.text for n in root.findall(
        "./hashTree/hashTree/Arguments/collectionProp/elementProp/"
        "stringProp[@name='Argument.name']") if n.text)
    if not legacy:
        existing.update(reserved)
    dense = sparse = total = physical = 0
    for loop in loops:
        names = _names(loop, legacy)
        if any(n in names or re.sub(r"_(?:matchNr|[0-9]+)$", "", n) in names for n in existing):
            raise jmeter._Rejected("JMETER_ENVIRONMENT_NAME_COLLISION")
        ids = cast(list[str], loop["exchange_ids"])
        existing.update(names)
        d, s = _fold(parents[cast(str, loop["producer_id"])], ids, loop, locators, legacy)
        dense += d
        sparse += s
        total += len(ids)
        physical += len(templates(loop))
    policy = "ordered_json_rows_v1" if legacy else "ordered_json_rows_v2"
    metadata.update(row_loop_policy=policy, row_loop_count=len(loops),
                    row_loop_request_count=total, physical_http_sampler_count=len(parents)
                    - total + physical)
    kinds = set(cast(list[str], metadata["native_extractor_types"]))
    for count, kind, key in ((dense, "JSONPostProcessor", "native_json_extractor_count"),
                             (sparse, "JMESPathExtractor", "native_jmespath_extractor_count")):
        if count:
            kinds.add(kind)
            metadata[key] = cast(int, metadata.get(key, 0)) + count
    metadata["native_extractor_types"] = cast(JSONValue, sorted(kinds))
    metadata["native_extractor_count"] = (
        cast(int, metadata["native_extractor_count"]) + dense + sparse)
    cast(list[JSONValue], metadata["limitations"]).append(
        "Row loops use the live array length, not the recorded count. Required fields must "
        "stay present and token-safe. Request JSON is projected, not byte-preserved. "
        "No guard for malformed live rows or skipped producers; no native execution.")
