"""Synthetic manual JMX only. Inventory is not execution or a dependency check."""

import hashlib
import json
import os
from pathlib import Path
from typing import cast

import pytest

from har2load import jmx_donor
from har2load.domain import Har2LoadError, JSONValue
from har2load.jmx_donor import read_donor, tree_page
from har2load.presentation import envelope


def _document(children: str = "", props: str = "") -> str:
    return (f'<jmeterTestPlan><hashTree><TestPlan testname="Plan">{props}</TestPlan>'
            f"<hashTree>{children}</hashTree></hashTree></jmeterTestPlan>")


def _file(tmp_path: Path, raw: bytes | str) -> Path:
    path = tmp_path / "donor.jmx"
    path.write_bytes(raw if isinstance(raw, bytes) else raw.encode())
    return path


def _rows(page: dict[str, JSONValue]) -> list[dict[str, JSONValue]]:
    return cast(list[dict[str, JSONValue]], page["nodes"])


@pytest.mark.parametrize("attrs", [
    "", ' version="1.2"', ' properties="5.0"', ' jmeter="5.5"',
    ' jmeter="5.5" properties="5.0" version="1.2"',
])
def test_native_envelope_is_supported(tmp_path: Path, attrs: str) -> None:
    root = _document().replace("<jmeterTestPlan>", f"<jmeterTestPlan{attrs}>")
    raw = '<?xml version="1.0"?>' + root
    donor = read_donor(_file(tmp_path, raw))
    assert donor.envelope_supported is True
    assert tree_page(donor, 0, 1)["envelope_supported"] is True


@pytest.mark.parametrize("raw", [
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan version="1.1">'),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan properties="5.1">'),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan jmeter="5.6">'),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan jmeter="5.5 " version="1.2">'),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan extension="private">'),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan xml:base="private">'),
    _document().replace("<hashTree>", '<hashTree extension="private">', 1),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan xmlns:n="urn:private">'),
    _document().replace("<hashTree>", '<hashTree xmlns="">', 1),
    _document().replace("<jmeterTestPlan>", '<jmeterTestPlan xmlns="urn:private">'),
    _document().replace("<hashTree>", '<n:hashTree xmlns:n="urn:private">', 1)
    .replace("</hashTree></jmeterTestPlan>", "</n:hashTree></jmeterTestPlan>"),
    _document(props='<stringProp xmlns:unused="urn:private"/>'),
    _document(props='<stringProp xml:lang="en"/>'),
    '<?xml version="1.1"?>' + _document(),
])
def test_unknown_envelope_is_inventoried_but_not_transferable(tmp_path: Path, raw: str) -> None:
    donor = read_donor(_file(tmp_path, raw))
    assert list(donor.nodes) == ["0"]
    assert donor.envelope_supported is False
    assert tree_page(donor, 0, 1)["envelope_supported"] is False


def test_preorder_same_names_opaque_types_and_uninterpreted_properties(tmp_path: Path) -> None:
    props = '<elementProp name="private"><stringProp name="body">secret!</stringProp></elementProp>'
    nested = '<Unknown testname="A &amp; B" enabled="FALSE"/><hashTree/>'
    children = f'<TestFragmentController testname="A &amp; B"/><hashTree>{nested}</hashTree>'
    raw = _document(children + '<acme.Unknown enabled="expression"/><hashTree/>', props)
    path = _file(tmp_path, raw)
    donor = read_donor(path)
    assert donor.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.read_text() == raw
    assert list(donor.nodes) == ["0", "0.0", "0.0.0", "0.1"]
    assert [n.parent_id for n in donor.nodes.values()] == [None, "0", "0.0", "0"]
    assert donor.nodes["0"].element.findtext("./elementProp/stringProp") == "secret!"
    assert donor.nodes["0.0"].tree[0] is donor.nodes["0.0.0"].element
    page = tree_page(donor, 0, 100)
    assert page["donor_sha256"] == donor.sha256 and page["contains_sensitive_data"] is True
    assert [r["enabled"] for r in _rows(page)] == [True, True, False, None]
    assert [r["name"] for r in _rows(page)] == ["Plan", "A & B", "A & B", ""]
    assert _rows(page)[-1]["type"] == "acme.Unknown" and page["next_offset"] is None
    assert all(value not in json.dumps(page) for value in ("secret!", "private", "expression"))


def test_script_and_xinclude_remain_inert_data(tmp_path: Path) -> None:
    props = ('<code><![CDATA[<?script?><!DOCTYPE fragment>]]></code>'
             '<x:include xmlns:x="http://www.w3.org/2001/XInclude" href="file:absent"/>')
    donor = read_donor(_file(tmp_path, _document(props=props)))
    assert donor.nodes["0"].element.findtext("code") == "<?script?><!DOCTYPE fragment>"
    assert donor.nodes["0"].element[1].tag == "{http://www.w3.org/2001/XInclude}include"
    assert "absent" not in json.dumps(tree_page(donor, 0, 1))


@pytest.mark.parametrize("preamble", [
    '<!DOCTYPE jmeterTestPlan>',
    '<!DOCTYPE jmeterTestPlan SYSTEM "file:absent">',
    '<!DOCTYPE jmeterTestPlan [<!ENTITY x "sensitive">]>',
    '<?xml-stylesheet href="file:absent"?>',
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_forbid_markup_at_parse_time(tmp_path: Path, preamble: str, encoding: str) -> None:
    raw = f'<?xml version="1.0" encoding="{encoding}"?>{preamble}{_document()}'.encode(encoding)
    with pytest.raises(Har2LoadError) as error:
        read_donor(_file(tmp_path, raw))
    assert error.value.code == "JMX_XML_FORBIDDEN"
    assert "absent" not in str(error.value)


@pytest.mark.parametrize(("raw", "code"), [
    ("", "JMX_XML_INVALID"),
    (_document(props="&undefined;"), "JMX_XML_INVALID"),
    (_document() + "<?run local?>", "JMX_XML_FORBIDDEN"),
    ('<?xml version="1.0" encoding="private-codec"?>' + _document(), "JMX_XML_ENCODING"),
    ("<hashTree/>", "JMX_TREE_INVALID"),
    ("<jmeterTestPlan/>", "JMX_TREE_INVALID"),
    ("<jmeterTestPlan><hashTree><TestPlan/><hashTree/><TestPlan/><hashTree/>"
     "</hashTree></jmeterTestPlan>", "JMX_TREE_INVALID"),
    (_document().replace("TestPlan testname", "ThreadGroup testname")
     .replace("</TestPlan>", "</ThreadGroup>"), "JMX_TREE_INVALID"),
    (_document("<ThreadGroup/>"), "JMX_TREE_INVALID"),
    (_document("<TestPlan/><hashTree/>"), "JMX_TREE_INVALID"),
    (_document("<stringProp/><hashTree/>"), "JMX_TREE_INVALID"),
    (_document("<ThreadGroup/><notTree/>"), "JMX_TREE_INVALID"),
    (_document("<hashTree/><hashTree/>"), "JMX_TREE_INVALID"),
    (_document("unexpected"), "JMX_TREE_INVALID"),
    (_document("<ThreadGroup/>unexpected<hashTree/>"), "JMX_TREE_INVALID"),
])
def test_reject_invalid_donor(tmp_path: Path, raw: str, code: str) -> None:
    with pytest.raises(Har2LoadError) as error:
        read_donor(_file(tmp_path, raw))
    assert error.value.code == code


@pytest.mark.parametrize(("constant", "value", "props", "code"), [
    ("MAX_DONOR_BYTES", 10, "", "INPUT_TOO_LARGE"),
    ("MAX_XML_DEPTH", 4, "<a><b/></a>", "JMX_XML_LIMIT"),
    ("MAX_XML_ELEMENTS", 5, "<p/><p/>", "JMX_XML_LIMIT"),
    ("MAX_XML_ATTRIBUTES", 2, '<p a="1" b="2"/>', "JMX_XML_LIMIT"),
    ("MAX_NAMESPACE_LENGTH", 2, '<n:p xmlns:n="urn:long"/>', "JMX_XML_LIMIT"),
])
def test_resource_bounds_include_properties(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, constant: str, value: int,
    props: str, code: str,
) -> None:
    monkeypatch.setattr(jmx_donor, constant, value)
    with pytest.raises(Har2LoadError) as error:
        read_donor(_file(tmp_path, _document(props=props)))
    assert error.value.code == code


def test_nonregular_and_linked_files_are_rejected(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(_file(tmp_path, _document()))
    with pytest.raises(Har2LoadError) as error:
        read_donor(link)
    assert error.value.code == "WORKSPACE_UNSAFE_PATH"
    for path in (tmp_path, link.with_name("absent")):
        with pytest.raises(Har2LoadError):
            read_donor(path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs only")
def test_fifo_does_not_block_waiting_for_a_writer(tmp_path: Path) -> None:
    path = tmp_path / "fifo"
    os.mkfifo(path)
    with pytest.raises(Har2LoadError) as error:
        read_donor(path)
    assert error.value.code == "INPUT_NOT_REGULAR"


@pytest.mark.parametrize(("offset", "limit"), [(-1, 1), (0, 101), (0, 0), (False, 1), (0, True)])
def test_invalid_ranges(tmp_path: Path, offset: int, limit: int) -> None:
    donor = read_donor(_file(tmp_path, _document()))
    with pytest.raises(Har2LoadError) as error:
        tree_page(donor, offset, limit)
    assert error.value.code == "VIEW_RANGE_INVALID"


def test_byte_bounded_unicode_pages_progress_without_losing_positions(tmp_path: Path) -> None:
    label = "\U0001f34e" * (jmx_donor.MAX_LABEL_LENGTH + 1)
    donor = read_donor(_file(tmp_path, _document(f'<Custom testname="{label}"/><hashTree/>' * 99)))
    ids: list[JSONValue] = []
    while len(ids) < len(donor.nodes):
        page = tree_page(donor, len(ids), 100)
        rows = _rows(page)
        assert 0 < len(rows) < 100
        assert rows[-1]["labels_truncated"] is True
        assert rows[-1]["name"] == label[:-1]
        ids.extend(row["id"] for row in rows)
        expected = len(ids) if len(ids) < 100 else None
        assert page["next_offset"] == expected
        assert len(json.dumps(envelope("jmx-tree", page), ensure_ascii=True)) < 65536
    assert ids == list(donor.nodes)
    assert _rows(tree_page(donor, 2**80, 100)) == []
