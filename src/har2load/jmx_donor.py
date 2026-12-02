"""Private, offline inventory of a manual JMX. Never deserialize JMeter classes."""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Never
from xml.etree import ElementTree as ET
from xml.parsers import expat

from har2load.domain import Har2LoadError, JSONValue
from har2load.presentation import MAX_PAGE_ENTRIES, validate_range
from har2load.workspace import read_limited

MAX_DONOR_BYTES = 8 * 1024 * 1024
MAX_XML_DEPTH = 64
MAX_XML_ELEMENTS = 100_000  # Includes all properties, not just component/hashTree pairs.
MAX_XML_ATTRIBUTES = 200_000
MAX_NAMESPACE_LENGTH = 256
MAX_LABEL_LENGTH = 256
_ROW_BUDGET = 60 * 1024  # Reserve space for the CLI envelope, digest and pagination metadata.
_HASH_TREE = "hashTree"
_PLAN = "TestPlan"
_DOCUMENT = "jmeterTestPlan"
_NATIVE_ROOT_METADATA = {"version": "1.2", "properties": "5.0", "jmeter": "5.5"}
_XML_SPACE = " \t\r\n"
_ENABLED = {"true": True, "false": False}
_PROPERTY_TAGS = frozenset({
    "boolProp", "collectionProp", "doubleProp", "elementProp", "floatProp", "intProp",
    "longProp", "objProp", "stringProp",
})


@dataclass(frozen=True)
class DonorNode:
    id: str
    parent_id: str | None
    element: ET.Element
    tree: ET.Element


@dataclass(frozen=True)
class Donor:
    """Read-only snapshot. An unsupported envelope allows inventory only, never transfer."""

    sha256: str
    nodes: dict[str, DonorNode]
    envelope_supported: bool  # Necessary for transfer, never evidence of dependency closure.


def _forbidden(*_: object) -> Never:
    raise Har2LoadError("JMX_XML_FORBIDDEN", "DTD, custom entities and PIs are not supported.", 3)


def _limit() -> Never:
    raise Har2LoadError("JMX_XML_LIMIT", "Donor XML exceeds structural limits.", 3)


def _et_name(name: str) -> str:
    return "{" + name if "}" in name else name


class _BoundedTree:
    def __init__(self) -> None:
        self.builder = ET.TreeBuilder()
        self.depth = self.elements = self.attributes = 0
        self.native_xml = True

    def declaration(self, version: str, encoding: str | None, _standalone: int) -> None:
        # Only Expat's built-in encodings; do not dispatch donor names to Python codec hooks.
        if encoding and encoding.upper() not in {"UTF-8", "UTF-16", "US-ASCII", "ISO-8859-1"}:
            raise Har2LoadError("JMX_XML_ENCODING", "Unsupported donor XML encoding.", 3)
        if version != "1.0":
            self.native_xml = False

    def namespace(self, _prefix: str | None, uri: str | None) -> None:
        # Even unused bindings and undeclarations disappear from the ET attribute map.
        self.native_xml = False
        self.attributes += 1
        if (uri and len(uri) > MAX_NAMESPACE_LENGTH) or self.attributes > MAX_XML_ATTRIBUTES:
            _limit()

    def start(self, name: str, attrs: dict[str, str]) -> None:
        self.depth += 1
        self.elements += 1
        self.attributes += len(attrs)
        if self.depth > MAX_XML_DEPTH or self.elements > MAX_XML_ELEMENTS:
            _limit()
        if self.attributes > MAX_XML_ATTRIBUTES:
            _limit()
        # The predefined xml: prefix does not require an explicit namespace declaration.
        if self.native_xml and ("}" in name or any("}" in key for key in attrs)):
            self.native_xml = False
        self.builder.start(_et_name(name), {_et_name(k): v for k, v in attrs.items()})

    def end(self, name: str) -> None:
        self.builder.end(_et_name(name))
        self.depth -= 1


def _parse(raw: bytes) -> tuple[ET.Element, bool]:
    target = _BoundedTree()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler, parser.EndElementHandler = target.start, target.end
    parser.CharacterDataHandler = target.builder.data
    parser.StartNamespaceDeclHandler = target.namespace
    parser.XmlDeclHandler = target.declaration
    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = _forbidden
    parser.ProcessingInstructionHandler = parser.ExternalEntityRefHandler = _forbidden
    try:
        parser.Parse(raw, True)
        return target.builder.close(), target.native_xml
    except expat.ExpatError:
        raise Har2LoadError("JMX_XML_INVALID", "Malformed donor XML.", 3) from None


def _shape() -> Never:
    raise Har2LoadError("JMX_TREE_INVALID", "Expected one TestPlan and paired component trees.", 3)


def _container(element: ET.Element, tag: str) -> None:
    # Qualified wrappers can be inventoried, but retain their names and never qualify for transfer.
    if element.tag.rpartition("}")[2] != tag or (element.text or "").strip(_XML_SPACE):
        _shape()
    if any((child.tail or "").strip(_XML_SPACE) for child in element):
        _shape()


def _pairs(tree: ET.Element, parent: str | None) -> Iterator[DonorNode]:
    _container(tree, _HASH_TREE)
    if len(tree) % 2:
        _shape()
    for i in range(0, len(tree), 2):
        elem, children = tree[i], tree[i + 1]
        tag = elem.tag.rpartition("}")[2]
        if tag in (_HASH_TREE, _DOCUMENT) or elem.tag in _PROPERTY_TAGS:
            _shape()
        if (parent is None) != (tag == _PLAN):
            _shape()
        identifier = "0" if parent is None else f"{parent}.{i // 2}"
        yield DonorNode(identifier, parent, elem, children)
        yield from _pairs(children, identifier)


def read_donor(path: Path) -> Donor:
    """Read one explicitly local file; never follow links or references in its contents."""
    if path.anchor.startswith(("//", "\\\\")):
        raise Har2LoadError("JMX_PATH_INVALID", "Expected a local regular file.")
    raw = read_limited(path, MAX_DONOR_BYTES, private=True)
    root, native_xml = _parse(raw)
    _container(root, _DOCUMENT)
    if len(root) != 1 or len(root[0]) != 2:
        _shape()
    nodes = {node.id: node for node in _pairs(root[0], None)}
    native_metadata = all(_NATIVE_ROOT_METADATA.get(k) == v for k, v in root.attrib.items())
    supported = native_xml and native_metadata and not root[0].attrib
    return Donor(hashlib.sha256(raw).hexdigest(), nodes, envelope_supported=supported)


def _row(node: DonorNode) -> dict[str, JSONValue]:
    element = node.element
    name = element.get("testname", "")
    enabled = element.get("enabled", "true")
    return {
        "id": node.id, "parent_id": node.parent_id,
        "name": name[:MAX_LABEL_LENGTH], "type": element.tag[:MAX_LABEL_LENGTH],
        "labels_truncated": max(len(name), len(element.tag)) > MAX_LABEL_LENGTH,
        "enabled": _ENABLED.get(enabled.lower()) if len(enabled) <= len("false") else None,
    }


def tree_page(donor: Donor, offset: int, limit: int) -> dict[str, JSONValue]:
    """Labels are private. Page by source positions; stop early for escaped-JSON size."""
    validate_range(offset, limit, MAX_PAGE_ENTRIES)
    total = len(donor.nodes)
    start = min(offset, total)
    rows: list[JSONValue] = []
    budget = _ROW_BUDGET
    for node in islice(donor.nodes.values(), start, min(start + limit, total)):
        row = _row(node)
        budget -= len(json.dumps(row, ensure_ascii=True)) + 2
        if budget < 0:
            break
        rows.append(row)
    end = start + len(rows)
    return {
        "contains_sensitive_data": True, "donor_sha256": donor.sha256, "total": total,
        "envelope_supported": donor.envelope_supported, "nodes": rows,
        "next_offset": end if end < total else None,
    }
