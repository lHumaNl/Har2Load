import json
import xml.etree.ElementTree as ET
from copy import deepcopy

import pytest

from har2load.application import Application
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from tests.test_exchange_review_fields import _repin
from tests.test_parameter_application import changes, declarations


def _fixture(path, *, both=True, base="equipmentList", single="equipmentId", items=(7, 29, 7),
             header=False):
    app, ws = Application(), path / "ws"
    producer = {"content": [{"id": i} for i in items]}
    payload = {"ids": "7,29,7", "chosen": 7}
    raw = path / "source.har"
    raw.write_text(json.dumps({"log": {"entries": [
        {"request": {"method": "GET", "url": "https://example.invalid/equipment"},
         "response": {"status": 200, "headers": [{"name": "X-Id", "value": "abc"}],
                      "content": {"mimeType": "application/json",
                                                 "text": json.dumps(producer)}}},
        {"request": {"method": "POST", "url": "https://example.invalid/apply",
                     "postData": {"mimeType": "application/json", "text": json.dumps(payload)}},
         "response": {"status": 200}}]}}))
    app.import_capture(raw, ws)
    first, last = (r["id"] for r in app.summary(ws)["data"]["entries"])
    picked = declarations(first, last)
    picked[0]["binding"]["location"]["pointer"] = "/chosen"
    picked[1]["variable"]["name"] = single
    picked[2]["extractor"].update(cardinality="random_one", selector={
        "dialect": "json_path_candidates_v1", "expression": "$.content[*].id"})
    all_ids = deepcopy(picked)
    all_ids[0]["binding"].update(id="bind_all", variable_id="var_all",
                                 location={"area": "request_json", "pointer": "/ids"})
    all_ids[1]["variable"].update(id="var_all", name=base + "_ALL", value_type="string",
                                  source={"kind": "extracted", "extractor_id": "ext_all"})
    all_ids[2]["extractor"].update(id="ext_all", cardinality="all_concat",
                                   on_failure="native_concat")
    ops = (picked if both else []) + all_ids
    if header:
        _, v, e = declarations(first, last)
        v["variable"].update(name="fromHeader", id="var_h", value_type="string",
                             source={"kind": "extracted", "extractor_id": "ext_h"})
        e["extractor"].update(id="ext_h", area="response_headers",
                              cardinality="occurrence", occurrence=1, allow_empty=True,
                              selector={"dialect": "name_v1", "name": "X-Id"})
        ops.extend([v, e])
    app.changes_apply(ws, changes(path, first, ops))
    return app, ws


@pytest.mark.parametrize("both", [False, True])
def test_native_concat_alone_or_alongside_independent_draw(tmp_path, both):
    app, ws = _fixture(tmp_path, both=both)
    checks = app.validate(ws)["data"]["checks"]
    assert all(c["status"] == "matched" and c["match_count"] == 3 for c in checks)
    bundle = tmp_path / "out"
    expected = app.generate(ws, targets=("jmeter",))["data"]["files"]
    actual = app.generate(ws, targets=("jmeter",), output=bundle)["data"]["files"]
    assert expected == actual
    root = ET.parse(bundle / "jmeter/scenario.jmx")
    processors = {p.findtext("*[@name='JSONPostProcessor.referenceNames']"): p
                  for p in root.iter("JSONPostProcessor")}
    assert set(processors) == ({"equipmentId", "equipmentList"} if both else {"equipmentList"})
    assert {p.findtext("*[@name='JSONPostProcessor.jsonPathExprs']") for p in processors.values()
            } == {"$.content[*].id"}
    for ref, post in processors.items():
        concat = ref == "equipmentList"
        assert post.findtext("*[@name='JSONPostProcessor.match_numbers']") == ("-1" if concat
                                                                              else "0")
        assert post.findtext("*[@name='JSONPostProcessor.compute_concat']") == str(concat).lower()
    _, use = root.iter("HTTPSamplerProxy")
    body = use.findtext(".//*[@name='Argument.value']")
    assert '"${equipmentList_ALL}"' in body and ('${equipmentId}' in body) == both
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    reviewed = review_exchanges(app, ws, bundle, source=None, selection=None,
                                offset=0, limit=2, review_pin=None)
    assert reviewed["data"]["total"] == 2
    report = json.loads((bundle / "report.json").read_bytes())
    failure = next(v["failure_policy"] for v in report["variables"] if v["id"] == "var_all")
    assert failure["marker"] is None and failure["jmeter"]["policy"] == "native_concat"
    assert any("absent or stale" in s for s in report["targets"]["jmeter"]["limitations"])
    processors["equipmentList"].find("*[@name='JSONPostProcessor.compute_concat']").text = "false"
    _repin(bundle, root.getroot())
    with pytest.raises(Har2LoadError):
        review_exchanges(app, ws, bundle, source=None, selection=None, offset=0, limit=1,
                         review_pin=None)


def test_concat_blocks_competing_random_reference_name_and_unsupported_targets(tmp_path):
    app, ws = _fixture(tmp_path, base="equipmentId")
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == "blocked"
    assert "JMETER_CONCAT_EXPORT_UNSUPPORTED" in {r["code"] for r in result["diagnostics"]}
    assert app.generate(ws, targets=("loadrunner",))["data"]["generation_status"] == "blocked"


def test_concat_blocks_invalid_pool_instead_of_joining_partial_ids(tmp_path):
    app, ws = _fixture(tmp_path, both=False, items=["A", "B,C"])
    result = app.generate(ws, targets=("jmeter",))
    assert result["data"]["generation_status"] == "blocked"
    assert "JMETER_CONCAT_POOL_UNVERIFIED" in {r["code"] for r in result["diagnostics"]}


@pytest.mark.parametrize(("map_kind", "damage"), [
    ("extractor", "match_number"), ("variable", "export_name"), ("initialize", "reference_name"),
    ("binding", "selection_policy"), ("reset", "locator"),
])
def test_review_rejects_mismapped_concat_output(tmp_path, map_kind, damage):
    app, ws = _fixture(tmp_path)
    out = tmp_path / "out"
    app.generate(ws, targets=("jmeter",), output=out)
    report = json.loads((out / "report.json").read_bytes())
    row, = [r for r in report["source_map"] if r["target"] == "jmeter" and r["kind"] == map_kind
            and r["entity_id"] in ("ext_all", "var_all", "bind_all")]
    if map_kind == "reset":
        row["locator"] = {}
    else:
        row["locator"][damage] = "incorrect"
    root = ET.parse(out / "jmeter/scenario.jmx").getroot()
    (out / "report.json").write_text(json.dumps(report))
    _repin(out, root)
    with pytest.raises(Har2LoadError) as err:
        review_exchanges(app, ws, out, source=None, selection=None, offset=0, limit=1,
                         review_pin=None)
    assert err.value.code == "REVIEW_EXCHANGE_MISMATCH"


@pytest.mark.parametrize("header", [False, True])
def test_review_rejects_extra_native_writer_to_random_variable_even_when_rehashed(tmp_path, header):
    app, ws = _fixture(tmp_path, single="picked_ALL", header=header)
    out = tmp_path / "out"
    app.generate(ws, targets=("jmeter",), output=out)
    review_exchanges(app, ws, out, source=None, selection=None, offset=0, limit=1, review_pin=None)
    root = ET.parse(out / "jmeter/scenario.jmx").getroot()
    concat = next(n for n in root.iter("JSONPostProcessor")
                  if n.findtext("*[@name='JSONPostProcessor.match_numbers']") == "-1")
    branch = next(b for b in root.iter("hashTree") if concat in b)
    extra = deepcopy(concat)
    extra.set("testname", "extra writer")
    extra.find("*[@name='JSONPostProcessor.referenceNames']").text = "picked"
    branch.extend([extra, ET.Element("hashTree")])
    if header:
        report_file = out / "report.json"
        report = json.loads(report_file.read_bytes())
        locators = {r["entity_id"]: r["locator"] for r in report["source_map"]
                    if r["target"] == "jmeter" and r["kind"] == "extractor"}
        loc = locators["ext_h"]
        loc.update(deepcopy(locators["ext_all"]))
        loc["component_path"][-1] = "extra writer"
        report_file.write_text(json.dumps(report))
    _repin(out, root)
    with pytest.raises(Har2LoadError) as error:
        review_exchanges(app, ws, out, source=None, selection=None, offset=0, limit=1,
                         review_pin=None)
    assert error.value.code == "REVIEW_BOUND_FIELD_MISMATCH"
