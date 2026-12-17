"""Synthetic HAR → ordinary JMX → pinned exchange review. No target execution."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from har2load.application import Application
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.jmeter import ARTIFACT
from tests import test_extension_application as extensions
from tests.test_exchange_review_fields import _declarations, _repin
from tests.test_exchange_review_rows import _import
from tests.test_parameter_application import changes, declarations

type _Row = dict[str, Any]
type _Case = tuple[Application, Path, Path]
_ORIGIN = "https://example.invalid"
_PATH = "stringProp[@name='HTTPSampler.path']"
_ID = "A/B+&?"
_WIRE = "A%2FB%2B%26%3F"
_ENCODED = "${__urlencode(${order_id})}"
_JSON = {"mimeType": "application/json", "text": '{"id":"A/B+&?","keep":true}'}


def _extracted(path: Path, request: _Row, *locations: tuple[str, int],
               value: str = _ID) -> _Case:
    response = {"mimeType": "application/json", "text": json.dumps({"id": value})}
    app, ws = _import(path, [
        {"request": {"method": "GET", "url": _ORIGIN + "/create"},
         "response": {"status": 200, "content": response}},
        {"request": request, "response": {"status": 200}},
    ])
    first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    use, variable, extractor = declarations(first, last)
    variable["variable"]["value_type"] = "string"
    extractor["extractor"]["allow_empty"] = value == ""
    ops = [variable, extractor]
    for area, index in locations:
        binding = dict(use["binding"], id=f"{area}_{index}",
                       location={"area": area, "index": index})
        ops.append({"op": "upsert_binding", "binding": binding})
    app.changes_apply(ws, changes(path, first, ops))
    assert app.validate(ws)["data"]["checks"][0]["status"] == "matched"
    return app, ws, path / "bundle"


def _review(case: _Case, limit: int = 2) -> _Row:
    return review_exchanges(*case, source=None, selection=None, offset=0,
                            limit=limit, review_pin=None)["data"]


def _generate(case: _Case) -> tuple[ET.Element, ET.Element, _Row]:
    app, ws, bundle = case
    check = app.generate(ws, targets=("jmeter",))
    result = app.generate(ws, targets=("jmeter",), output=bundle)
    assert result["data"]["generation_status"] == "generated", result["diagnostics"]
    assert check["data"]["files"] == result["data"]["files"]
    target = json.loads((bundle / "report.json").read_bytes())["targets"]["jmeter"]
    assert target["url_binding_policy"] in ("native_urlencode_v1", "explicit_unreserved_v1")
    root = ET.parse(bundle / ARTIFACT).getroot()
    row = _review(case)["rows"][-1]
    sampler, = [s for s in root.iter("HTTPSamplerProxy")
                if s.findtext("*[@name='Har2Load.exchange_id']") == row["exchange_id"]]
    assert "?" not in sampler.attrib["testname"]
    return root, sampler, row


def _table(sampler: ET.Element) -> list[tuple[str, str]]:
    assert sampler.findtext("*[@name='HTTPSampler.postBodyRaw']") == "false"
    rows = sampler.findall(".//elementProp[@elementType='HTTPArgument']")
    assert all(r.findtext("*[@name='HTTPArgument.always_encode']") == "true" for r in rows)
    return [(r.findtext("*[@name='Argument.name']"), r.findtext("*[@name='Argument.value']"))
            for r in rows]


def _post(path: Path, *, form: bool = False) -> _Case:
    url = f"{_ORIGIN}/orders/{_WIRE}/copy/{_WIRE}/?id={_WIRE}&id={_WIRE}&keep=a%2fb+c&id={_WIRE}"
    body = {"mimeType": "application/x-www-form-urlencoded", "text": f"id={_WIRE}&id={_WIRE}"}
    locations = [("request_path", 1), ("request_query", 1), ("request_query", 3)]
    if form:
        locations.append(("request_form", 1))
    return _extracted(path, {"method": "POST", "url": url, "postData": body if form else _JSON},
                      *locations)


@pytest.mark.parametrize("form", [False, True])
def test_post_encodes_only_bound_url_positions_and_keeps_body_separate(
        tmp_path: Path, form: bool) -> None:
    root, sampler, row = _generate(_post(tmp_path, form=form))
    extractor, = root.iter("JSONPostProcessor")
    assert extractor.findtext("*[@name='JSONPostProcessor.referenceNames']") == "order_id"
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    assert sampler.findtext(_PATH) == (
        f"/orders/{_ENCODED}/copy/{_WIRE}/?id={_WIRE}&id={_ENCODED}&keep=a%2fb+c&id={_ENCODED}")
    consumers = row["consumers"]
    expected = {"request_path_1", "request_query_1", "request_query_3"}
    if form:
        expected.add("request_form_1")
        assert row["emitted_body"] == "form_arguments"
        assert _table(sampler) == [("id", _ID), ("id", "${order_id}")]
    else:
        assert row["emitted_body"] == "raw"
        assert sampler.findtext(".//*[@name='Argument.value']") == _JSON["text"]
    assert {item["binding_id"] for item in consumers["items"]} == expected
    assert all(item["implementation"] == "runtime_reference" for item in consumers["items"])


def test_get_native_table_owns_query_encoding_but_not_path(tmp_path: Path) -> None:
    request = {"method": "GET", "url": f"{_ORIGIN}/orders/{_WIRE}?id={_WIRE}&id={_WIRE}"}
    case = _extracted(tmp_path, request, ("request_path", 1), ("request_query", 0))
    _, sampler, row = _generate(case)
    assert sampler.findtext(_PATH) == f"/orders/{_ENCODED}"
    assert _table(sampler) == [("id", "${order_id}"), ("id", _ID)]
    assert row["argument_representation"] == "editable"
    assert (row["source_path"], row["emitted_path"]) == ("/orders/{bound}", "/orders/{runtime}")


def test_query_only_allows_decoded_spaces_without_touching_path(tmp_path: Path) -> None:
    request = {"method": "POST", "url": _ORIGIN + "/orders?name=a+b%2Bc", "postData": _JSON}
    case = _extracted(tmp_path, request, ("request_query", 0), value="a b+c")
    _, sampler, row = _generate(case)
    assert sampler.findtext(_PATH) == f"/orders?name={_ENCODED}"
    assert not row["path_changed"]


def test_explicit_unreserved_contract_and_embedded_origin(tmp_path):
    pair = "redirect_uri=https%3A%2F%2Fexample.invalid%2Freturn"
    response = {"mimeType": "application/json", "text": '{"id":"A-b_1"}'}
    app, ws = _import(tmp_path, [
        {"request": {"method": "GET", "url": _ORIGIN + "/start"},
         "response": {"status": 200, "content": response}},
        {"request": {"method": "GET", "url": "https://id.invalid/auth?" + pair},
         "response": {"status": 200}},
        {"request": {"method": "POST", "url": _ORIGIN + "/A-b_1?token=A-b_1", "postData": _JSON},
         "response": {"status": 200}},
    ])
    first, _, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    use, var, ext = declarations(first, last)
    var["variable"]["value_type"] = "string"
    ops = [var, ext]
    for area in ["request_path", "request_query"]:
        ops.append({"op": "upsert_binding", "binding": dict(
            use["binding"], id=area, url_encoding="unreserved_v1",
            location={"area": area, "index": 0})})
    app.changes_apply(ws, changes(tmp_path, first, ops))
    case = (app, ws, tmp_path / "out")
    root, _, _ = _generate(case)
    _, get, post = root.iter("HTTPSamplerProxy")
    assert _table(get) == [("redirect_uri", "${protocol}://${mainHost}${mainPortSuffix}/return")]
    assert post.findtext(_PATH) == "/${order_id}?token=${order_id}"
    assert _review(case, limit=3)["total"] == 3
    _repin(case[2], root, version="0.24.0a2")
    with pytest.raises(Har2LoadError):
        _review(case)


@pytest.mark.parametrize("area", ["request_query", "request_form"])
def test_post_form_and_url_binding_ownership_are_independent(tmp_path, area):
    form = {"mimeType": "application/x-www-form-urlencoded",
            "text": "a=https%3A%2F%2Fexample.invalid%2Fr&b=https%3A%2F%2FEXAMPLE.invalid%2Fr"}
    request = {"method": "POST", "url": _ORIGIN + "/?a=input", "postData": form}
    app, ws = _import(tmp_path, [{"request": request, "response": {"status": 200}}])
    eid = app.summary(ws)["data"]["entries"][0]["id"]
    ops = _declarations(eid, {"area": area, "index": 0}, False)
    ops[0]["variable"]["source"]["value"] = _ORIGIN + "/r"
    app.changes_apply(ws, extensions.changes(tmp_path, eid, ops))
    out = tmp_path / "out"
    app.generate(ws, targets=("jmeter",), output=out)
    sampler, = ET.parse(out / ARTIFACT).iter("HTTPSamplerProxy")
    first = _ORIGIN + "/r" if area == "request_form" else "${protocol}://${mainHost}${mainPortSuffix}/r"
    assert _table(sampler) == [("a", first), ("b", "https://EXAMPLE.invalid/r")]
    assert _review((app, ws, out))["total"] == 1


@pytest.mark.parametrize("value", ["a b", "a+b", "a/b", "a&b", "a%2Fb", "é"])
def test_unreserved_opt_in_requires_recorded_producer_proof(tmp_path, value):
    request = {"method": "GET", "url": _ORIGIN + "/orders/old"}
    case = _extracted(tmp_path, request, ("request_path", 1), value=value)
    app, ws, _ = case
    change = json.loads((tmp_path / "params.json").read_bytes())
    use = change["operations"][-1]
    use["binding"]["url_encoding"] = "unreserved_v1"
    first = app.summary(ws)["data"]["entries"][0]["id"]
    app.changes_apply(ws, changes(tmp_path, first, [use], identifier="token", base=2))
    _blocked(case, "JMETER_NATIVE_EXTRACTOR_UNSUPPORTED")


@pytest.mark.parametrize("static", [False, True])
def test_get_only_features_reject_rehashed_older_producer(tmp_path, static):
    if static:
        req = {"method": "GET", "url": _ORIGIN + "/?next=https%3A%2F%2Fexample.invalid%2Fr"}
        app, ws = _import(tmp_path, [{"request": req, "response": {"status": 200}}])
        case = (app, ws, tmp_path / "out")
    else:
        req = {"method": "GET", "url": _ORIGIN + "/?token=good"}
        case = _extracted(tmp_path, req, ("request_query", 0), value="good")
        app, ws, _ = case
        use = json.loads((tmp_path / "params.json").read_bytes())["operations"][-1]
        use["binding"]["url_encoding"] = "unreserved_v1"
        first = app.summary(ws)["data"]["entries"][0]["id"]
        app.changes_apply(ws, changes(tmp_path, first, [use], identifier="token", base=2))
    app.generate(ws, targets=("jmeter",), output=case[2])
    assert _review(case)["total"] == (1 if static else 2)
    _repin(case[2], ET.parse(case[2] / ARTIFACT).getroot(),
           version="0.21.0a4" if static else "0.24.0a2")
    with pytest.raises(Har2LoadError, match="consistent generated bundle"):
        _review(case)


def test_external_native_key_and_declared_local_export_are_distinct(tmp_path: Path) -> None:
    request = {"method": "POST", "url": _ORIGIN + "/orders/old?key=old", "postData": _JSON}
    app, ws = _import(tmp_path, [{"request": request, "response": {"status": 200}}])
    eid = app.summary(ws)["data"]["entries"][0]["id"]
    external, path = _declarations(eid, {"area": "request_path", "index": 1}, True)
    path["binding"]["id"] = "external_path"
    external["variable"]["source"]["initial_value"] = _ID
    local, query, code = extensions.operations(eid, targets=("jmeter",))
    code["block"].update(runtime_abi="jmeter_local_groovy_v1", reset_outputs=False,
                         failure_policy="author_managed", failed_input_policy="author_managed")
    app.changes_apply(ws, extensions.changes(tmp_path, eid, [external, path, local, query, code]))
    root, sampler, row = _generate((app, ws, tmp_path / "bundle"))
    assert sampler.findtext(_PATH) == (
        "/orders/${__urlencode(${given})}?key=${__urlencode(${token})}")
    script, = [n for n in root.iter() if n.tag.startswith("JSR223")]
    assert script.tag == "JSR223PreProcessor"
    assert script.findtext("*[@name='script']") == code["block"]["source"]
    assert {i["source_kind"] for i in row["consumers"]["items"]} == {"external", "agent_code"}


@pytest.mark.parametrize(("original", "tampered"), [
    (f"/{_ENCODED}/", "/${order_id}/"),
    (f"id={_WIRE}&id={_ENCODED}", f"id={_ENCODED}&id={_WIRE}"),
])
def test_review_rejects_rehashed_url_tampering_outside_page(
        tmp_path: Path, original: str, tampered: str) -> None:
    case = _post(tmp_path)
    root, sampler, _ = _generate(case)
    prop = sampler.find(_PATH)
    assert prop is not None and prop.text and original in prop.text
    prop.text = prop.text.replace(original, tampered)
    _repin(case[2], root)
    with pytest.raises(Har2LoadError) as error:
        _review(case, limit=1)
    assert error.value.code == "REVIEW_BOUND_FIELD_MISMATCH"


def _blocked(case: _Case, diagnostic: str) -> None:
    app, ws, bundle = case
    result = app.generate(ws, targets=("jmeter",), output=bundle)
    assert result["data"]["generation_status"] == "blocked"
    assert diagnostic in {d["code"] for d in result["diagnostics"]}
    assert not (bundle / ARTIFACT).exists()


@pytest.mark.parametrize("value", ["", ".", "..", "a b", "a\tb", "a\x7fb"])
def test_unsafe_recorded_path_token_blocks_publication(tmp_path: Path, value: str) -> None:
    request = {"method": "GET", "url": _ORIGIN + "/orders/old"}
    case = _extracted(tmp_path, request, ("request_path", 1), value=value)
    _blocked(case, "JMETER_NATIVE_EXTRACTOR_UNSUPPORTED")


@pytest.mark.parametrize(("segment", "seed"), [("%2e%2E", _ID), ("a%20b", _ID), ("old", "a b")])
def test_external_path_checks_both_decoded_capture_and_initial_input(
        tmp_path: Path, segment: str, seed: str) -> None:
    request = {"method": "GET", "url": f"{_ORIGIN}/orders/{segment}"}
    app, ws = _import(tmp_path, [{"request": request, "response": {"status": 200}}])
    eid = app.summary(ws)["data"]["entries"][0]["id"]
    ops = _declarations(eid, {"area": "request_path", "index": 1}, True)
    ops[0]["variable"]["source"]["initial_value"] = seed
    app.changes_apply(ws, extensions.changes(tmp_path, eid, ops))
    _blocked((app, ws, tmp_path / "bundle"), "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED")


def test_valid_path_does_not_authorize_header_substitution(tmp_path: Path) -> None:
    request = {"method": "GET", "url": _ORIGIN + "/orders/old",
               "headers": [{"name": "X-Id", "value": "old"}]}
    case = _extracted(tmp_path, request, ("request_path", 1), ("request_header", 0))
    _blocked(case, "JMETER_NATIVE_EXTRACTOR_UNSUPPORTED")


def test_random_pool_cannot_prove_path_token_contract(tmp_path: Path) -> None:
    response = {"mimeType": "application/json", "text": '{"rows":[{"id":"ok"},{"id":"a b"}]}'}
    app, ws = _import(tmp_path, [
        {"request": {"method": "GET", "url": _ORIGIN + "/list"},
         "response": {"status": 200, "content": response}},
        {"request": {"method": "GET", "url": _ORIGIN + "/orders/ok"},
         "response": {"status": 200}},
    ])
    first, last = (e["id"] for e in app.summary(ws)["data"]["entries"])
    use, variable, extractor = declarations(first, last)
    variable["variable"]["value_type"] = "string"
    use["binding"]["location"] = {"area": "request_path", "index": 1}
    extractor["extractor"].update(cardinality="random_one", selector={
        "dialect": "json_path_candidates_v1", "expression": "$.rows[*].id"})
    app.changes_apply(ws, changes(tmp_path, first, [use, variable, extractor]))
    assert app.validate(ws)["data"]["checks"][0]["match_count"] == 2
    _blocked((app, ws, tmp_path / "bundle"), "JMETER_RANDOM_EXPORT_UNSUPPORTED")


@pytest.mark.parametrize("seed", ["a b", "..", "valid-id"])
@pytest.mark.parametrize("alias", ["a", "z"])
def test_shared_native_seed_still_applies_to_unseeded_path_alias(tmp_path, seed, alias):
    request = {"method": "GET", "url": _ORIGIN + "/orders/old"}
    app, ws = _import(tmp_path, [{"request": request, "response": {"status": 200}}])
    eid = app.summary(ws)["data"]["entries"][0]["id"]
    var, use = _declarations(eid, {"area": "request_path", "index": 1}, True)
    declared = var["variable"]
    declared["source"]["initial_value"] = seed
    unseeded = {**declared, "id": alias, "name": "other",
                "source": {"kind": "external", "allow_empty": False, "key": "given"}}
    use["binding"]["variable_id"] = alias
    ops = [var, {"op": "upsert_variable", "variable": unseeded}, use]
    app.changes_apply(ws, extensions.changes(tmp_path, eid, ops))
    case = (app, ws, tmp_path / "bundle")
    if seed == "valid-id":
        assert _generate(case)[1].findtext(_PATH) == "/orders/${__urlencode(${given})}"
    else:
        _blocked(case, "JMETER_NATIVE_BINDING_ENCODING_UNSUPPORTED")


def test_combined_path_query_budget_counts_every_encoded_use(tmp_path: Path) -> None:
    # Each half fits, but six 64 KiB values at three bytes per input byte exceed 1 MiB.
    request = {"method": "POST", "url": _ORIGIN + "/a/b/c?id=a&id=b&id=c", "postData": _JSON}
    slots = [(area, i) for area in ("request_path", "request_query") for i in range(3)]
    _blocked(_extracted(tmp_path, request, *slots), "JMETER_RUNTIME_VALUE_LIMIT")
