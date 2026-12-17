"""Offline CLI acceptance: a reviewed bulk change must affect only named request fields."""

import hashlib
import json
import xml.etree.ElementTree as ET

from har2load.cli import main
from tests.test_parameter_application import changes, declarations

ORDER, COLOR = "orders.synthetic.invalid", "cobalt-428"
ORDER_REF, COLOR_REF = "${OrderId}", "${Shade}"
JSON_BODY = {"nest/ed": [{"~id": ORDER, "color": COLOR}], ORDER: "key only",
             "optOut": ORDER, "near": f"{COLOR}-suffix", "count": 42, "keep": None}
TEXT = f"π:{COLOR} / {ORDER} / {COLOR}!"


def _entry(path, *, media=None, text=None, response=None, headers=()):
    request = {"method": "POST" if media else "GET", "url": f"https://{ORDER}/{path}",
               "headers": [{"name": k, "value": v} for k, v in headers]}
    if media:
        request["postData"] = {"mimeType": media, "text": text}
    return {"request": request, "comment": f"Step {COLOR}",
            "response": {"status": 200, "content": {
                "mimeType": "application/json", "text": json.dumps(response or {})}}}


def _entries():
    return [
        _entry(f"before?id={ORDER}"),
        _entry(f"producer?id={ORDER}&shade={COLOR}", response={"id": ORDER}),
        _entry(f"producer-two?shade={COLOR}&handoff={ORDER}", response={"color": COLOR}),
        _entry("json", media="application/json", text=json.dumps(JSON_BODY)),
        _entry(f"list?q={ORDER}&q=keep&q={ORDER}&{COLOR}=name-only"),
        _entry("form?keep=query", media="application/x-www-form-urlencoded",
               text=f"f=keep&f={COLOR}&f={ORDER}"),
        _entry("text", media="text/plain", text=TEXT),
        _entry(f"archive/prefix-{ORDER}", headers=[("X-Shade", COLOR)]),
    ]


def _seed(first, second):
    ops = []
    for key, name, prop, producer in [("order", "OrderId", "id", first),
                                      ("shade", "Shade", "color", second)]:
        var, ext = declarations(producer, "unused")[1:]
        var["variable"].update(id="var_" + key, name=name, value_type="string",
                               source={"kind": "extracted", "extractor_id": "ext_" + key})
        ext["extractor"].update(id="ext_" + key, selector={"dialect": "json_path_subset_v1",
                                                            "expression": "$." + prop})
        ops.extend((var, ext))
    return ops


def _samplers(root):
    return {s.findtext("*[@name='Har2Load.exchange_id']"): s for s in root.iter("HTTPSamplerProxy")}


def _args(sampler):
    return [(arg.findtext("*[@name='Argument.name']"), arg.findtext("*[@name='Argument.value']"))
            for arg in sampler.findall(".//elementProp[@elementType='HTTPArgument']")]


def _bytes_by_path(parent):
    return {p.relative_to(parent): p.read_bytes() for p in parent.rglob("*") if p.is_file()}


def test_pinned_partial_change_only_rewrites_explicit_consumers(tmp_path, capsys):
    def cli(*args, error=None, private=False):
        code = main(list(map(str, args)))
        out, err = capsys.readouterr()
        if private:
            assert ORDER not in out + err and COLOR not in out + err
        result = json.loads(out)
        if error:
            assert code != 0 and result["status"] == "error", result
            assert result["diagnostics"][0]["code"] == error
        else:
            assert code == 0, result
        return result

    source, ws = tmp_path / "synthetic.har", tmp_path / "ws"
    original = json.dumps({"log": {"entries": _entries()}}).encode()
    source.write_bytes(original)
    cli("import", source, "--workspace", ws)
    scope = ["--workspace", ws]
    ids = [row["id"] for row in cli("summary", *scope)["data"]["entries"]]
    before, producer, second, nested, query, form, text, archive = ids
    cli("changes", "apply", changes(tmp_path, producer, _seed(producer, second)), *scope)
    generate = ["generate", *scope, "--target", "jmeter"]
    baseline = tmp_path / "baseline"
    cli(*generate, "--revision", 2, "--output", baseline)
    old = ET.parse(baseline / "jmeter/scenario.jmx")
    protected = _bytes_by_path(ws)
    bulk = ["bulk", "bindings", *scope, "--revision", 2,
            "--variable", "var_order", "--variable", "var_shade"]
    preview = cli(*bulk, "--check", "--limit", 20, private=True)["data"]
    pin = preview["preview_pin"]
    proposal = tmp_path / "proposed.json"
    cli(*bulk, "--preview-pin", pin, "--output", proposal, error="BULK_PARTIAL_REQUIRED",
        private=True)
    assert not proposal.exists()
    assert preview["partial"] and preview["contains_sensitive_data"]
    rows = preview["rows"]
    assert {(s["location"]["area"], s["reason"]) for s in rows
            if s["exchange_id"] == archive} == {
                ("request_path", "partial_value"), ("request_header", "unsupported_header")}
    assert all(s["exchange_id"] not in (before, producer) for s in rows)
    page = cli(*bulk, "--offset", 1, "--limit", 2, "--preview-pin", pin,
               "--check", private=True)["data"]
    assert page["preview_pin"] == pin and page["rows"] == rows[1:3]
    omit, = (s for s in rows if s["location"].get("pointer") == "/optOut")
    approved = [*bulk, "--exclude", omit["site_id"], "--allow-partial"]
    selected = cli(*approved, "--check", private=True)["data"]
    assert selected["preview_pin"] != pin
    cli(*approved, "--output", proposal, "--preview-pin", pin, error="BULK_PIN_MISMATCH",
        private=True)
    assert not proposal.exists()
    cli(*approved, "--output", proposal, "--preview-pin", selected["preview_pin"], private=True)
    cli(*approved, "--output", proposal, "--preview-pin", selected["preview_pin"],
        error="BULK_DESTINATION_EXISTS", private=True)
    assert hashlib.sha256(proposal.read_bytes()).hexdigest() == selected["change_sha256"]
    ops = json.loads(proposal.read_bytes())["operations"]
    assert [op["op"] for op in ops] == ["upsert_binding"] * 10
    cli("changes", "validate", proposal, *scope)
    assert _bytes_by_path(ws) == protected
    cli("changes", "apply", proposal, *scope)
    cli("validate", *scope, "--revision", 3)
    cli(*generate, "--revision", 3, "--check")
    bundle = tmp_path / "bundle"
    cli(*generate, "--revision", 3, "--output", bundle)
    root = ET.parse(bundle / "jmeter/scenario.jmx")
    samplers, previous = _samplers(root), _samplers(old)
    assert list(samplers) == list(previous) == ids
    assert [(n.tag, n.get("testname")) for n in root.iter() if "testname" in n.attrib] == [
        (n.tag, n.get("testname")) for n in old.iter() if "testname" in n.attrib]
    for unchanged in (before, producer, archive):
        assert ET.tostring(samplers[unchanged]) == ET.tostring(previous[unchanged])
    assert _args(samplers[before]) == [("id", ORDER)]
    assert _args(samplers[producer]) == [("id", ORDER), ("shade", COLOR)]
    assert _args(samplers[second]) == [("shade", COLOR), ("handoff", ORDER_REF)]
    assert samplers[archive].findtext("*[@name='HTTPSampler.path']") == f"/archive/prefix-{ORDER}"
    branches = {n.findtext("*[@name='Har2Load.exchange_id']"): parent[i + 1]
                for parent in root.iter("hashTree") for i, n in enumerate(parent)
                if n.tag == "HTTPSamplerProxy"}
    header, = branches[archive].findall(".//elementProp[@elementType='Header']")
    assert (header.findtext("*[@name='Header.name']"),
            header.findtext("*[@name='Header.value']")) == ("X-Shade", COLOR)
    for entity, name, path in [(producer, "OrderId", "$.id"), (second, "Shade", "$.color")]:
        post, = branches[entity].findall("JSONPostProcessor")
        assert post.findtext("*[@name='JSONPostProcessor.referenceNames']") == name
        assert post.findtext("*[@name='JSONPostProcessor.jsonPathExprs']") == path
    panels = root.findall(".//Arguments")
    assert any(p.get("testname") == "UDV Target" and ORDER in ET.tostring(p).decode()
               for p in panels)
    assert list(map(ET.tostring, panels)) == list(map(ET.tostring, old.findall(".//Arguments")))
    expected_json = {**JSON_BODY, "nest/ed": [{"~id": ORDER_REF, "color": COLOR_REF}]}
    assert [v for _, v in _args(samplers[nested])] == [json.dumps(expected_json)]
    assert _args(samplers[query]) == [
        ("q", ORDER_REF), ("q", "keep"), ("q", ORDER_REF), (COLOR, "name-only")]
    assert samplers[form].findtext("*[@name='HTTPSampler.path']") == "/form?keep=query"
    assert _args(samplers[form]) == [("f", "keep"), ("f", COLOR_REF), ("f", ORDER_REF)]
    assert [v for _, v in _args(samplers[text])] == [f"π:{COLOR_REF} / {ORDER_REF} / {COLOR_REF}!"]
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
    assert source.read_bytes() == original
