"""Verify script ownership against pinned declarations, independently of generator locators."""

import xml.etree.ElementTree as ET
from collections import Counter
from hashlib import sha256

from har2load.domain import JSONValue
from har2load.exchange_review_xml import _obj, _objects, _prop, _require, _samplers, _text
from har2load.extensions import LOCAL_GROOVY_ABI
from har2load.jmeter_presentation import EXCHANGE_PROPERTY

type _Row = dict[str, JSONValue]
type _Script = tuple[str, str, str]
_EVENT_TAG = {"before_request": "JSR223PreProcessor", "after_response": "JSR223PostProcessor"}
_PROPERTIES = {"script", "scriptLanguage", "parameters", "filename", "cacheKey"}


def _declared(scenario: _Row) -> Counter[_Script]:
    extensions = _obj(scenario.get("target_extensions", {}))
    result: Counter[_Script] = Counter()
    for block in _objects(extensions.get("blocks", [])):
        if block["target"] != "jmeter":
            continue
        _require(block.get("runtime_abi") == LOCAL_GROOVY_ABI and block["language"] == "groovy")
        source = _text(block["source"])
        _require(sha256(source.encode()).hexdigest() == block.get("source_digest"))
        place = _obj(block["placement"])
        result[_text(place["exchange_id"]), _EVENT_TAG[_text(place["event"])], source] += 1
    return result


def _source(node: ET.Element) -> str:
    _require(node.tag in _EVENT_TAG.values() and node.get("enabled") == "true")
    names = {p.get("name", "") for p in node}
    _require(len(names) == len(node) and names <= _PROPERTIES)
    _require(all(p.tag == "stringProp" and not len(p) for p in node))
    _require(_prop(node, "scriptLanguage") == "groovy")
    _require(all(not _prop(node, k) for k in ("parameters", "filename") if k in names))
    return _prop(node, "script")


def verify_scripts(scenario: _Row, root: ET.Element) -> None:
    """Even a consistently rehashed file or a changed renderer cannot authorize extra code."""
    declared = _declared(scenario)
    remaining = {node for node in root.iter() if node.tag.startswith("JSR223")}
    for sampler in _samplers(root):
        exchange = _prop(sampler.element, EXCHANGE_PROPERTY)
        for node, branch in zip(sampler.children[::2], sampler.children[1::2], strict=True):
            if node not in remaining:
                continue
            key = (exchange, node.tag, _source(node))
            _require(not len(branch) and declared[key] > 0)
            declared[key] -= 1
            remaining.remove(node)
    _require(not remaining and not any(declared.values()))
