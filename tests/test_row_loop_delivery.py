"""A physical sampler template must account for each recorded logical request."""

import hashlib
import json
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load.application import Application
from har2load.delivery_verify import verify_delivery
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.saz_export import export_saz
from tests.test_delivery_verify import _capture, _entry
from tests.test_exchange_review_fields import _repin
from tests.test_full_exports import invoke


def _plan(tmp_path, capsys, *, sparse=False, change_header=False, extra=False, query=False):
    rows = [{"roomAoid": "a/1", "photo": "f1"}, {"roomAoid": "a/2", "photo": "f2"},
            {"roomAoid": "a/3", "photo": "f3"}]
    if sparse:
        del rows[1]["photo"]
    entries = [_entry(i) for i in range(4)]
    entries[0]["response"]["content"]["text"] = json.dumps({"content": rows})
    for item, e in zip(rows, entries[1:], strict=True):
        body = {"objectId": item["roomAoid"], "getPreview": True}
        if "photo" in item:
            body["fileId"] = item["photo"]
        req = e["request"]
        req["url"] = "https://example.invalid/photo"
        req["postData"]["text"] = json.dumps(body)
    if change_header:
        entries[-1]["request"]["headers"][0]["value"] = "must-not-be-lost"
    if query:
        req = entries[0]["request"]
        req.pop("postData")
        req.update(method="GET", url="https://example.invalid/list?initialRoom=123",
                   queryString=[{"name": "initialRoom", "value": "123"}])
    if extra:
        entries = entries + [_entry(4)] + entries + [_entry(9)]
    src = _capture(tmp_path, entries)
    ws, path = tmp_path / "ws", tmp_path / "author.json"
    Application().import_capture(src, ws)
    invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1, "--output", path)
    fields = [{"name": "initialRoom", "source": "roomAoid", "target": "objectId"},
              {"name": "initialFile", "source": "photo", "target": "fileId"}]
    if sparse:
        fields[1]["optional"] = True
    loop = {"name": "initialPhotos", "producer": 0, "start": 1, "end": 3,
            "path": "$.content", "fields": fields, "constants": {"getPreview": True}}
    doc = json.loads(path.read_bytes())
    doc.update(author="engineer", rationale="One photo request per room",
               evidence=[{"exchange": 0, "location": "/response/content"}],
               layout={"uc_id": "UC1", "name": "Rooms", "auth": [],
                       "steps": [{"name": "List", "end": 3}], "row_loops": [loop]})
    if extra:
        second = json.loads(json.dumps(loop))
        second.update(name="morePhotos", producer=5, start=6, end=8)
        for field in second["fields"]:
            field["name"] = "more" + field["name"]
        doc["layout"]["row_loops"].append(second)
        doc["layout"]["steps"][0]["end"] = 9
    path.write_text(json.dumps(doc))
    return src, ws, path


@pytest.mark.parametrize("sparse", [False, True])
def test_native_template_and_verified_expansion(tmp_path, capsys, sparse):
    src, ws, path = _plan(tmp_path, capsys, sparse=sparse)
    args = (path, "--workspace", ws)
    check = invoke(capsys, "author", "check", *args)["data"]
    assert check["jmeter_preview"] == "generated"
    assert check["row_loop_count"] == 1
    out = tmp_path / "proposal"
    invoke(capsys, "author", "prepare", *args, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", out)
    app = Application()
    for change in check["changes"]:
        app.changes_apply(ws, out / change["file"])
    bundle, saz, verified = tmp_path / "bundle", tmp_path / "copy.saz", tmp_path / "verified"
    assert app.generate(ws, targets=("jmeter",), output=bundle)["status"] == "ok"
    root = ET.parse(bundle / "jmeter/scenario.jmx")
    assert len(root.findall(".//HTTPSamplerProxy")) == 2
    loop = root.find(".//LoopController")
    assert loop is not None and loop.attrib["testname"] == "LC_initialPhotos"
    count = loop.findtext("stringProp[@name='LoopController.loops']")
    assert count == ("${initialPhotos_matchNr}" if sparse else "${initialRoom_matchNr}")
    sampler = root.findall(".//HTTPSamplerProxy")[1]
    body = sampler.findtext(".//stringProp[@name='Argument.value']")
    counter, = root.findall(".//CounterConfig")
    assert counter.get("testname") == "initialPhotosCount <<< Counter"
    assert {n.get("name"): n.text or "" for n in counter} == {
        "CounterConfig.name": "initialPhotosCount", "CounterConfig.start": "1",
        "CounterConfig.incr": "1", "CounterConfig.format": "", "CounterConfig.end": "",
        "CounterConfig.per_user": "true", "CounterConfig.reset_on_tg_iteration": "true"}
    assert "${initialPhotosCount}" in body
    assert "__groovy" not in body and "__intSum" not in body
    if sparse:
        assert body == "${__V(initialPhotos_${initialPhotosCount})}"
        jmes = root.find(".//JMESPathExtractor")
        assert jmes.findtext("stringProp[@name='JMESExtractor.matchNumber']") == "-1"
        expression = jmes.findtext("stringProp[@name='JMESExtractor.jmesPathExpr']")
        assert expression == ("map(&(photo && {objectId:roomAoid,fileId:photo,getPreview:`true`}"
                              " || {objectId:roomAoid,getPreview:`true`}), content)")
        assert not root.findall(".//JSONPostProcessor")
    else:
        assert "${__V(initialRoom_" in body and "${__V(initialFile_" in body
        assert [x.findtext("stringProp[@name='JSONPostProcessor.jsonPathExprs']")
                for x in root.findall(".//JSONPostProcessor")] == [
                    "$.content[*].roomAoid", "$.content[*].photo"]
        assert all(x.findtext("stringProp[@name='JSONPostProcessor.match_numbers']") == "-1"
                   for x in root.findall(".//JSONPostProcessor"))
    export_saz(src, saz)
    result = verify_delivery(app, ws, bundle, saz, revision=check["proposed_revision"],
                             output=verified)["data"]
    assert result["total"] == 4 and result["xml_counts"]["LoopController"] == 1
    assert result["xml_counts"]["JSR223"] == 0 and result["row_loop_count"] == 1
    assert [r["row_loop"]["ordinal"] for r in json.loads(verified.read_bytes())["rows"][1:]] == [
        1, 2, 3]


def test_different_request_properties_block_folding(tmp_path, capsys):
    _, ws, path = _plan(tmp_path, capsys, change_header=True)
    check = invoke(capsys, "author", "check", path, "--workspace", ws)["data"]
    assert check["jmeter_preview"] == "blocked"
    assert "JMETER_ROW_LOOP_TEMPLATE_MISMATCH" in check["diagnostic_codes"]


def test_loop_cannot_cross_step_boundary(tmp_path, capsys):
    _, ws, path = _plan(tmp_path, capsys)
    doc = json.loads(path.read_bytes())
    doc["layout"]["steps"] = [{"name": "List", "end": 1}, {"name": "More", "end": 3}]
    path.write_text(json.dumps(doc))
    check = invoke(capsys, "author", "check", path, "--workspace", ws)["data"]
    assert check["jmeter_preview"] == "blocked"


def test_query_key_not_a_variable_but_udv_is(tmp_path, capsys):
    _, ws, path = _plan(tmp_path, capsys, query=True)
    args = ("author", "check", path, "--workspace", ws)
    assert invoke(capsys, *args)["data"]["jmeter_preview"] == "generated"
    doc = json.loads(path.read_bytes())
    doc["layout"]["row_loops"][0]["fields"][0]["name"] = "mainHost"
    path.write_text(json.dumps(doc))
    assert invoke(capsys, *args, code=3)["diagnostics"][0]["code"] == "ROW_LOOP_INVALID"


@pytest.mark.parametrize("key", ["ordinal", "template_exchange_id"])
def test_multiple_loops_preserve_tail_and_reject_rehashed_map(tmp_path, capsys, key):
    _, ws, path = _plan(tmp_path, capsys, extra=True)
    out, bundle = tmp_path / "proposal", tmp_path / "bundle"
    invoke(capsys, "author", "prepare", path, "--workspace", ws, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", out)
    app = Application()
    app.changes_apply(ws, out / "change-001.json")
    app.generate(ws, targets=("jmeter",), output=bundle)

    def review():
        return review_exchanges(app, ws, bundle, source=None, selection=None, offset=0,
                                limit=10, review_pin=None)

    rows = review()["data"]["rows"]
    assert [r.get("row_loop", {}).get("ordinal") for r in rows] == [
        None, 1, 2, 3, None, None, 1, 2, 3, None]
    report = bundle / "report.json"
    data = json.loads(report.read_bytes())
    requests = [r for r in data["source_map"] if r["target"] == "jmeter" and r["kind"] == "request"]
    requests[8]["locator"]["row_loop"][key] = 2 if key == "ordinal" else requests[7]["entity_id"]
    report.write_text(json.dumps(data))
    _repin(bundle, ET.parse(bundle / "jmeter/scenario.jmx").getroot())
    with pytest.raises(Har2LoadError):
        review()


def _pairs(tmp_path, capsys, *, change=None):
    rows = [{"id": f"R{i}", "photo": f"F{i}"} for i in range(3)]
    entries = [_entry(i) for i in range(7)]
    entries[0]["response"]["content"]["text"] = json.dumps({"items": rows})
    for i, row in enumerate(rows):
        for j, field in enumerate(("id", "photo")):
            request = entries[1 + 2 * i + j]["request"]
            request["url"] = "https://example.invalid/" + field
            request["postData"]["text"] = json.dumps({"key": row[field]})
    if change:
        change(entries)
    src = _capture(tmp_path, entries)
    ws, path = tmp_path / "ws", tmp_path / "author.json"
    Application().import_capture(src, ws)
    invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1, "--output", path)
    loop = {"name": "rooms", "counter": "photoCount", "producer": 0, "start": 1, "end": 6,
            "path": "$.items", "requests": [
                {"fields": [{"name": "room", "source": "id", "target": "key"}], "constants": {}},
                {"fields": [{"name": "file", "source": "photo", "target": "key"}],
                 "constants": {}}]}
    doc = json.loads(path.read_bytes())
    doc.update(author="engineer", rationale="Two requests per row",
               evidence=[{"exchange": 0, "location": "/response/content"}],
               layout={"uc_id": "UC1", "name": "Rooms", "auth": [],
                       "steps": [{"name": "List", "end": 6}], "row_loops": [loop]})
    path.write_text(json.dumps(doc))
    return src, ws, path


def test_two_requests_share_one_counter_and_row_ordinal(tmp_path, capsys):
    src, ws, path = _pairs(tmp_path, capsys)
    out, bundle = tmp_path / "out", tmp_path / "bundle"
    app = Application()
    invoke(capsys, "author", "prepare", path, "--workspace", ws, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", out)
    app.changes_apply(ws, out / "change-001.json")
    app.generate(ws, targets=("jmeter",), output=bundle)
    root = ET.parse(bundle / "jmeter/scenario.jmx")
    assert len(root.findall(".//CounterConfig")) == 1
    tree = next(t for t in root.iter("hashTree") if t.find("CounterConfig") is not None)
    assert [n.tag for n in tree[::2]] == ["CounterConfig", "HTTPSamplerProxy", "HTTPSamplerProxy"]
    assert [s.findtext(".//stringProp[@name='Argument.value']") for s in tree[2::2]] == [
        '{"key":"${__V(room_${photoCount})}"}', '{"key":"${__V(file_${photoCount})}"}']
    saz, report = tmp_path / "x.saz", tmp_path / "verified"
    export_saz(src, saz)
    verify_delivery(app, ws, bundle, saz, revision=2, output=report)
    data = json.loads(report.read_bytes())
    assert data["xml_counts"]["HTTPSamplerProxy"] == 3 and data["total"] == 7
    assert data["xml_counts"]["CounterConfig"] == 1
    assert [(r["row_loop"]["ordinal"], r["row_loop"]["request_slot"])
            for r in data["rows"][1:]] == [(1, 1), (1, 2), (2, 1), (2, 2), (3, 1), (3, 2)]
    tree_file = tmp_path / "structure.json"
    invoke(capsys, "jmx", "structure", bundle / "jmeter/scenario.jmx", "--output", tree_file)
    structure = json.loads(tree_file.read_bytes())
    assert structure["counts"]["possible_unresolved"] == 0
    assert [r["index_variable"] for r in structure["references"] if r["kind"] == "indexed"] == [
        "photoCount", "photoCount"]
    issues = invoke(capsys, "review", "issues", "--workspace", ws, "--revision", 2,
                    "--bundle", bundle, "--source", src)
    assert issues["data"]["total"] == 0 and not issues["data"]["rows"]
    profile = invoke(capsys, "inspect-array", "--workspace", ws, "--revision", 1,
                     "--index", 0, "--pointer", "/items")
    assert profile["data"]["fields"][0]["matched_row_indices"] == [0, 1, 2]


def test_same_column_reuses_extractor_across_two_templates(tmp_path, capsys):
    def alter(entries):
        for i in range(3):
            entries[2 + 2 * i]["request"]["postData"]["text"] = json.dumps({"room": f"R{i}"})
    _, ws, path = _pairs(tmp_path, capsys, change=alter)
    plan = json.loads(path.read_bytes())
    second = plan["layout"]["row_loops"][0]["requests"][1]
    second["fields"] = [{"name": "room", "source": "id", "target": "room"}]
    path.write_text(json.dumps(plan))
    out, bundle = tmp_path / "proposal", tmp_path / "bundle"
    invoke(capsys, "author", "prepare", path, "--workspace", ws, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", out)
    app = Application()
    app.changes_apply(ws, out / "change-001.json")
    app.generate(ws, targets=("jmeter",), output=bundle)
    root = ET.parse(bundle / "jmeter/scenario.jmx")
    assert len(root.findall(".//JSONPostProcessor")) == 1
    assert sum("${__V(room_${photoCount})}" in (n.text or "")
               for n in root.iter("stringProp")) == 2


def test_issues_locate_overlapping_request_within_group(tmp_path, capsys):
    def alter(entries):
        entries[0]["time"] = 1500
    _, ws, path = _pairs(tmp_path, capsys, change=alter)
    out = tmp_path / "proposal"
    invoke(capsys, "author", "prepare", path, "--workspace", ws, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", out)
    Application().changes_apply(ws, out / "change-001.json")
    data = invoke(capsys, "review", "issues", "--workspace", ws, "--revision", 2)["data"]
    assert data["rows"] == [{"kind": "timing_overlap", "import_index": 1,
                             "producer_import_index": 0, "loop_index": 0, "ordinal": 1,
                             "request_slot": 1}]


def test_historical_review_is_versioned_and_layout_is_type_sensitive(tmp_path, capsys, monkeypatch):
    from har2load.jmeter import ARTIFACT, JMeterGenerator

    _, ws, path = _plan(tmp_path, capsys)
    app, proposal = Application(), tmp_path / "proposal"
    invoke(capsys, "author", "prepare", path, "--workspace", ws, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", proposal)
    app.changes_apply(ws, proposal / "change-001.json")

    def review(bundle):
        return review_exchanges(app, ws, bundle, source=None, selection=None, offset=0,
                                limit=10, review_pin=None)

    legacy, current = tmp_path / "old", tmp_path / "current"
    original = JMeterGenerator.generate
    with monkeypatch.context() as m:
        m.setattr(JMeterGenerator, "generate", lambda self, plan: original(
            self, replace(plan, review_indexed_loops=True)))
        app.generate(ws, targets=("jmeter",), output=legacy)
    _repin(legacy, ET.parse(legacy / ARTIFACT).getroot(), "0.28.0a1")
    assert review(legacy)["status"] == "ok"
    app.generate(ws, targets=("jmeter",), output=current)
    root = ET.parse(current / ARTIFACT).getroot()
    _repin(current, root, "0.28.0a1")
    with pytest.raises(Har2LoadError):
        review(current)
    report = current / "report.json"
    doc = json.loads(report.read_bytes())
    doc["jmeter_layout"]["row_loops"][0]["constants"]["getPreview"] = 1
    report.write_text(json.dumps(doc))
    _repin(current, root, "0.29.0a1")
    with pytest.raises(Har2LoadError):
        review(current)


@pytest.mark.parametrize("failure", ["counter", "width", "shift", "name", "extra"])
def test_bad_row_group_rejected(tmp_path, capsys, failure):
    def alter(entries):
        if failure == "shift":
            entries[-1]["request"]["postData"]["text"] = '{"key":"F1"}'
    _, ws, path = _pairs(tmp_path, capsys, change=alter)
    doc = json.loads(path.read_bytes())
    loop = doc["layout"]["row_loops"][0]
    if failure == "counter":
        loop["counter"] = "room"
    elif failure == "width":
        loop["end"] -= 1
    elif failure == "name":
        loop["counter"] = "private-value${x}"
    elif failure == "extra":
        loop["fields"] = []
    path.write_text(json.dumps(doc))
    invoke(capsys, "author", "check", path, "--workspace", ws, code=3)
