"""Synthetic, inert JMX only: no workspaces, replay, script or expression execution."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest

from har2load import jmx_structure
from har2load.domain import Har2LoadError
from har2load.jmx_structure import structure

type _Row = dict[str, Any]


def _prop(key: str, text: str, tag: str = "stringProp") -> str:
    return f'<{tag} name="{key}">{text}</{tag}>'


def _pair(tag: str, label: str, props: str = "", children: str = "") -> str:
    return f'<{tag} testname="{label}">{props}</{tag}><hashTree>{children}</hashTree>'


def _donor(tmp_path: Path, children: str, props: str = "") -> Path:
    plan = _pair("TestPlan", "PrivatePlan", props, children)
    path = tmp_path / "donor.jmx"
    path.write_text(f"<jmeterTestPlan><hashTree>{plan}</hashTree></jmeterTestPlan>")
    return path


def _report(donor: Path) -> _Row:
    output = donor.with_suffix(".json")
    structure(donor, output=output)
    return cast(_Row, json.loads(output.read_bytes()))


def _module(label: str) -> str:
    segments = "".join(_prop(str(i), name) for i, name in enumerate(
        ("Test Plan", "PrivatePlan", label)))
    route = f'<collectionProp name="ModuleController.node_path">{segments}</collectionProp>'
    return _pair("ModuleController", "PrivateCall", route)


def _panel(key: str) -> str:
    props = _prop("Argument.name", key) + _prop("Argument.value", "HIDDEN-UDV")
    return (f'<collectionProp name="Arguments.arguments"><elementProp name="{key}" '
            f'elementType="Argument">{props}</elementProp></collectionProp>')


def _json(names: str, matches: str, concat: bool = False) -> str:
    return _pair("JSONPostProcessor", "PrivateExtractor", (
        _prop("JSONPostProcessor.referenceNames", names)
        + _prop("JSONPostProcessor.match_numbers", matches)
        + _prop("JSONPostProcessor.compute_concat", str(concat).lower(), "boolProp")
        + _prop("JSONPostProcessor.jsonPathExprs", "$.HIDDEN-selector")
        + _prop("JSONPostProcessor.defaultValues", "HIDDEN-default")
    ))


def _counter() -> str:
    return _pair("CounterConfig", "photoCount", (
        _prop("CounterConfig.name", "photoCount")
        + _prop("CounterConfig.start", "1")
        + _prop("CounterConfig.incr", "1", "longProp")
        + _prop("CounterConfig.per_user", "true", "boolProp")
        + _prop("CounterConfig.reset_on_tg_iteration", "true", "boolProp")
    ))


def test_summary_private_boundary_and_digest(tmp_path: Path) -> None:
    panel = _pair("Arguments", "PrivatePanel", _panel("PrivateKey"))
    field = _prop("HTTPSampler.path", "https://HIDDEN.invalid/${PrivateKey}/${PrivateGap}")
    script = _prop("script", "vars.put('HIDDEN', '${HIDDEN}')")
    children = _pair("JSR223PreProcessor", "PrivateCode", script) + _json("PrivateName", "1")
    sampler = _pair("HTTPSamplerProxy", "PrivateSampler", field, children)
    path = _donor(tmp_path, panel + sampler + _pair("PrivateTag", "https://HIDDEN.invalid"))
    check = structure(path)
    assert check["operation"] == "jmx.structure" and list(tmp_path.iterdir()) == [path]
    pin = sha256(path.read_bytes()).hexdigest()
    out = tmp_path / "private.json"
    data = cast(_Row, structure(path, output=out, donor_sha256=pin)["data"])
    assert data == {**cast(_Row, check["data"]), "write_performed": True}
    assert data["donor_sha256"] == pin
    assert data["output_sha256"] == sha256(out.read_bytes()).hexdigest()
    assert "Private" not in json.dumps(data) and "HIDDEN" not in out.read_text()
    assert data["counts"]["possible_unresolved"] == 1
    assert data["issue_examples"] == [
        {"code": "POSSIBLE_UNRESOLVED", "node_id": "0.1", "reference_index": 1}]
    assert json.loads(out.read_bytes())["contains_sensitive_data"] is True


def test_routes_and_sampler_positions_do_not_expand_calls(tmp_path: Path) -> None:
    samplers = _pair("HTTPSamplerProxy", "duplicate") * 2
    controller = _pair("TransactionController", "TC_inner", children=samplers)
    fragment = _pair("TestFragmentController", "TF_private", children=controller)
    thread = _pair("ThreadGroup", "Debug", children=_module("TF_private") * 2)
    doc = _report(_donor(tmp_path, thread + fragment))
    assert doc["counts"]["physical_samplers"] == 2
    assert [r["target_node_id"] for r in doc["module_routes"]] == ["0.1", "0.1"]
    assert doc["module_routes"][0]["path"] == ["Test Plan", "PrivatePlan", "TF_private"]
    assert doc["nodes"][-1] == {
        "id": "0.1.0.1", "parent_id": "0.1.0", "position": 1, "type": "HTTPSamplerProxy",
        "name": "duplicate", "sampler_index": 1, "enabled": True,
    }


def test_ambiguous_and_missing_routes_are_not_guessed(tmp_path: Path) -> None:
    calls = _module("TF") + _module("missing")
    doc = _report(_donor(tmp_path, calls + _pair("TestFragmentController", "TF") * 2))
    assert [r["target_count"] for r in doc["module_routes"]] == [2, 0]
    assert all(r["target_node_id"] is None for r in doc["module_routes"])
    assert [r["code"] for r in doc["issues"]] == ["AMBIGUOUS_MODULE", "UNRESOLVED_MODULE"]


def test_udv_panels_include_embedded_not_http_arguments(tmp_path: Path) -> None:
    embedded = ('<elementProp name="TestPlan.user_defined_variables">'
                + _panel("base") + "</elementProp>")
    panel = _pair("Arguments", "UDV Target", _panel("mainHost"))
    args = '<elementProp name="HTTPsampler.Arguments">' + _panel("query") + "</elementProp>"
    body = _prop("Argument.value", "${mainHost}/${base}/${query}")
    sampler = _pair("HTTPSamplerProxy", "post", args + body)
    doc = _report(_donor(tmp_path, panel + sampler, embedded))
    assert doc["udv_panels"] == [
        {"node_id": "0", "embedded": True, "keys": ["base"]},
        {"node_id": "0.0", "embedded": False, "keys": ["mainHost"]},
    ]
    assert [ref["definition_node_id"] for ref in doc["references"]] == ["0.0", "0", None]
    assert "HIDDEN" not in json.dumps(doc)


def test_counter_and_nested_indexed_lookup(tmp_path: Path) -> None:
    producer = _pair("HTTPSamplerProxy", "list", children=_json("initialPhotos", "-1"))
    count = _prop("LoopController.loops", "${initialPhotos_matchNr}")
    body = _prop("Argument.value", "${__V(initialPhotos_${photoCount})}")
    child = _pair("HTTPSamplerProxy", "photo", body)
    loop = _pair("LoopController", "LC_photos", count, _counter() + child)
    doc = _report(_donor(tmp_path, producer + loop))
    assert not doc["issues"] and doc["counts"]["indexed_families"] == 1
    assert doc["counters"] == [{
        "node_id": "0.1.0", "name": "photoCount", "start": 1, "incr": 1,
        "per_user": True, "reset_on_tg_iteration": True,
    }]
    assert [(r["kind"], r["name"], r["definition_node_id"]) for r in doc["references"]] == [
        ("variable", "initialPhotos_matchNr", "0.0.0"), ("indexed", "initialPhotos", "0.0.0"),
        ("variable", "photoCount", "0.1.0"),
    ]
    assert doc["extractors"][0]["compute_concat"] is False
    assert doc["extractors"][0]["parent_id"] == "0.0"
    assert doc["references"][1]["index_variable"] == "photoCount"


def test_historical_loop_index_and_jmespath(tmp_path: Path) -> None:
    settings = _prop("JMESExtractor.referenceName", "rows")
    settings += _prop("JMESExtractor.matchNumber", "-1")
    producer = _pair("JMESPathExtractor", "project", settings)
    body = _prop("Argument.value", "${__V(rows_${__intSum(${__jm__LC_rows__idx},1)})}")
    loop = _pair("LoopController", "LC_rows", children=_pair("HTTPSamplerProxy", "post", body))
    doc = _report(_donor(tmp_path, producer + loop))
    assert not doc["issues"]
    assert [r["name"] for r in doc["references"]] == ["rows", "__jm__LC_rows__idx"]
    assert [r["definition_node_id"] for r in doc["references"]] == ["0.0", "0.1"]
    assert doc["references"][0]["index_variable"] == "__jm__LC_rows__idx"
    assert doc["extractors"][0]["outputs"][0]["cardinality"] == "all"


def test_sources_variable_scope_and_multiple_json_outputs(tmp_path: Path) -> None:
    header = _pair("RegexExtractor", "header", _prop("RegexExtractor.refname", "hdr")
                   + _prop("RegexExtractor.match_number", "2")
                   + _prop("RegexExtractor.useHeaders", "true"))
    chain = _pair("BoundaryExtractor", "token", _prop("BoundaryExtractor.refname", "token")
                  + _prop("BoundaryExtractor.match_number", "1")
                  + _prop("Sample.scope", "variable") + _prop("Scope.variable", "hdr"))
    body = _prop("Argument.value", "${ids_ALL} ${__V(ids_1)} ${ids_2} ${__V(token)}")
    doc = _report(_donor(tmp_path, header + chain + _json("ids;sample", "-1;0", True)
                         + _pair("HTTPSamplerProxy", "post", body)))
    assert not doc["issues"]
    assert doc["references"][0]["kind"] == "scope"
    assert doc["references"][0]["definition_node_id"] == "0.0"
    first, second, third = doc["extractors"]
    assert first["source"] == "response_headers" and first["outputs"][0]["match_number"] == 2
    assert second["scope_variable"] == "hdr" and second["source"] == "variable"
    assert third["source"] == "response_body" and third["scope"] == "parent"
    assert [o["cardinality"] for o in third["outputs"]] == ["all", "random"]


def test_missing_family_index_and_scalar_are_separate(tmp_path: Path) -> None:
    body = _prop("Argument.value", "${__V(one_${missing})} ${one_matchNr} ${one_1}")
    doc = _report(_donor(tmp_path, _json("one", "1") + _pair("HTTPSamplerProxy", "post", body)))
    assert doc["counts"]["possible_unresolved"] == 4
    assert [ref["name"] for ref in doc["references"]] == ["one", "missing", "one_matchNr", "one_1"]
    assert all(ref["possible_unresolved"] for ref in doc["references"])


def test_no_script_interpretation_escaped_literals_and_duplicate_names(tmp_path: Path) -> None:
    field = _prop("HTTPSampler.path", r"\${skip} \\${key} ${__urlencode(${key})} ${__P(HIDDEN)}")
    props = _prop("TestPlan.comments", "${skip}") + field
    panel = _pair("Arguments", "UDV", _panel("key"))
    doc = _report(_donor(tmp_path, panel * 2 + _pair("HTTPSamplerProxy", "test", props)))
    assert doc["counts"]["unrecognized_expressions"] == 2
    assert [r["name"] for r in doc["references"]] == ["key", "key"]
    assert all(r["definition_count"] == 2 and r["definition_node_id"] is None
               for r in doc["references"])
    assert "HIDDEN" not in json.dumps(doc)


def test_summary_examples_capped_and_names_remain_private(tmp_path: Path) -> None:
    body = _prop("PrivateField", "${PrivateGap}" * 200)
    path = _donor(tmp_path, _pair("PrivatePlugin", "PrivateLabel", body))
    data = cast(_Row, structure(path)["data"])
    assert data["counts"]["issues"] == 200 and data["issue_examples_truncated"]
    assert len(data["issue_examples"]) == 12
    assert "Private" not in json.dumps(data)


@pytest.mark.parametrize("preamble", [
    '<!DOCTYPE jmeterTestPlan SYSTEM "file:HIDDEN">',
    '<!DOCTYPE jmeterTestPlan [<!ENTITY x "HIDDEN">]>',
    "<?script HIDDEN?>",
])
def test_secure_intake_before_publication(tmp_path: Path, preamble: str) -> None:
    path = _donor(tmp_path, "")
    path.write_bytes((preamble + path.read_text()).encode("utf-16"))
    out = tmp_path / "report.json"
    with pytest.raises(Har2LoadError) as error:
        structure(path, output=out)
    assert error.value.code == "JMX_XML_FORBIDDEN" and not out.exists()
    assert "HIDDEN" not in str(error.value)


def test_byte_pin_no_overwrite(tmp_path: Path) -> None:
    path = _donor(tmp_path, "")
    out = tmp_path / "report.json"
    with pytest.raises(Har2LoadError) as error:
        structure(path, output=out, donor_sha256="0" * 64)
    assert error.value.code == "JMX_DONOR_PIN_MISMATCH" and not out.exists()
    out.write_bytes(b"manual")
    with pytest.raises(Har2LoadError) as error:
        structure(path, output=out)
    assert error.value.code == "JMX_STRUCTURE_DESTINATION_EXISTS"
    assert out.read_bytes() == b"manual"


@pytest.mark.parametrize("limit", ["_MAX_REPORT_BYTES", "_MAX_LINK_ROWS"])
def test_bounded_report_fails_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str,
) -> None:
    monkeypatch.setattr(jmx_structure, limit, 2)
    path = _donor(tmp_path, _pair("HTTPSamplerProxy", "post", _prop("body", "${x}" * 3)))
    out = tmp_path / "report.json"
    with pytest.raises(Har2LoadError) as error:
        structure(path, output=out)
    assert error.value.code == "JMX_STRUCTURE_LIMIT" and not out.exists()
