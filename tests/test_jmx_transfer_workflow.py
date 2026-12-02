"""Transfer is a pinned derivation, never an implicit edit of either input."""

import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from har2load.cli import main
from tests.test_compose_business_layout import declared_bundle


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def donor(path):
    path.write_text("""<jmeterTestPlan version="1.2" properties="5.0" jmeter="5.5"><hashTree>
<TestPlan testname="Source" testclass="TestPlan" guiclass="TestPlanGui"/><hashTree>
<TestFragmentController testname="TF_Login" testclass="TestFragmentController"
 guiclass="TestFragmentControllerGui"/><hashTree>
<HTTPSamplerProxy testname="sign-in" testclass="HTTPSamplerProxy" guiclass="HttpTestSampleGui">
<stringProp name="HTTPSampler.domain">${authHost}</stringProp>
<stringProp name="HTTPSampler.path">/login</stringProp>
<stringProp name="HTTPSampler.protocol">https</stringProp>
<stringProp name="HTTPSampler.method">GET</stringProp>
<boolProp name="HTTPSampler.follow_redirects">false</boolProp>
<boolProp name="HTTPSampler.auto_redirects">false</boolProp>
</HTTPSamplerProxy><hashTree/></hashTree></hashTree></hashTree></jmeterTestPlan>""")
    return path


def setup(tmp_path, scalar=False):
    base = declared_bundle(tmp_path, scalar)
    m = json.loads((base / "manifest.json").read_bytes())
    report = json.loads((base / "report.json").read_bytes())
    src = donor(tmp_path / "source.jmx")
    plan = {"schema_version": "1.0", "donor_sha256": digest(src), "fragment_id": "0.0",
            "capture_sha256": m["capture_sha256"], "revision": m["scenario_revision"],
            "model_sha256": m["model_sha256"], "literals": {"authHost": "auth.example.invalid"},
            "mode": "replace", "exchange_ids": report["jmeter_layout"]["prerequisites"],
            "before_exchange_id": None}
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    args = ["jmx", "transfer", "--workspace", tmp_path / "w", "--donor", src, "--plan", path]
    return plan, path, args


def run(capsys, *args, status=0):
    rc = main(list(map(str, args)))
    result = json.loads(capsys.readouterr().out)
    assert rc == status, result
    return result


def test_pinned_declaration_check_matches_publication(tmp_path, capsys):
    plan, path, args = setup(tmp_path)
    src = tmp_path / "source.jmx"
    before = {p: digest(p) for p in (src, path, *(tmp_path / "w").iterdir()) if p.is_file()}
    tree = run(capsys, "jmx", "tree", src)["data"]
    assert tree["donor_sha256"] == digest(src)
    deps = run(capsys, "jmx", "dependencies", src, "--fragment", "0.0", "--donor-sha256",
               digest(src))["data"]
    assert deps["required_variables"] == ["authHost"] and not deps["blockers"]
    checked = run(capsys, *args, "--check")["data"]
    assert checked["write_performed"] is False
    out = tmp_path / "out"
    published = run(capsys, *args, "--output", out)["data"]
    assert published["files"] == checked["files"]
    assert "auth.example.invalid" not in json.dumps(checked)
    m = json.loads((out / "manifest.json").read_bytes())
    assert all(digest(out / p) == h for p, h in m["files"].items())
    report = json.loads((out / "transfer.json").read_bytes())
    assert report["declaration"] == plan and report["declaration_sha256"] == digest(path)
    root = ET.parse(out / "jmeter/scenario.jmx")
    assert sum(n.get("testname") == "sign-in" for n in root.iter("HTTPSamplerProxy")) == 1
    assert len(list(root.iter("CookieManager"))) == len(list(root.iter("ThreadGroup"))) == 1
    assert {p: digest(p) for p in before} == before
    run(capsys, *args, "--output", out, status=3)
    refused = run(capsys, "compose", "jmeter", "--uc", "TF_A", out, "--uc", "TF_B", out,
                  "--check", status=3)
    assert refused["status"] == "error"


def test_add_has_explicit_anchor_and_retains_all_prerequisites(tmp_path, capsys):
    plan, path, args = setup(tmp_path)
    anchor, = plan["exchange_ids"]
    plan.update(mode="add", exchange_ids=[], before_exchange_id=anchor)
    path.write_text(json.dumps(plan))
    out = tmp_path / "add"
    result = run(capsys, *args, "--output", out)["data"]
    assert result["preview"]["replaced_count"] == 0
    report = json.loads((out / "transfer.json").read_bytes())
    assert report["effective_prerequisites"] == [
        {"donor_fragment_id": "0.0"}, {"exchange_id": anchor}]


def test_check_lists_missing_binding_without_disclosing_unused_value(tmp_path, capsys):
    plan, path, args = setup(tmp_path)
    plan["literals"] = {"unrelated": "PRIVATE_VALUE"}
    path.write_text(json.dumps(plan))
    out = tmp_path / "missing"
    error = run(capsys, *args, "--output", out, status=3)
    assert "PRIVATE_VALUE" not in json.dumps(error)
    assert error["data"]["missing_variable_examples"] == ["authHost"]
    assert not out.exists()


def test_changed_donor_requires_review_even_if_selected_content_is_same(tmp_path, capsys):
    _, _, args = setup(tmp_path)
    src = tmp_path / "source.jmx"
    with src.open("ab") as stream:
        stream.write(b"\n")
    assert run(capsys, *args, "--check", status=3)["diagnostics"][0]["code"] == (
        "JMX_DONOR_PIN_MISMATCH")


def test_private_node_inspection_shows_properties_not_sibling_branches(tmp_path, capsys):
    src = donor(tmp_path / "source.jmx")
    args = ("jmx", "inspect", src, "--donor-sha256", digest(src), "--node", "0.0.0")
    first = run(capsys, *args, "--limit", 15)
    assert first["continuation"]["node_id"] == "0.0.0"
    text = first["data"]["content"] + run(capsys, *args, "--offset", 15)["data"]["content"]
    elem = ET.fromstring(text)
    assert elem.findtext("stringProp[@name='HTTPSampler.domain']") == "${authHost}"
    assert "<hashTree" not in text and "TF_Login" not in text
    unknown = run(capsys, *args[:-1], "0.88", status=3)
    assert unknown["status"] == "error"


def test_case_alias_cannot_publish_inside_workspace(tmp_path, capsys):
    _, _, args = setup(tmp_path)
    alias = tmp_path / "W"
    if not alias.exists() or not alias.samefile(tmp_path / "w"):
        pytest.skip("Case-insensitive filesystem required for the identity-only case")
    out = alias / "new-output"
    result = run(capsys, *args, "--output", out, status=3)
    assert result["diagnostics"][0]["code"] == "JMX_TRANSFER_OUTPUT_IN_WORKSPACE"
    assert not out.exists()


def test_rejected_literal_identifies_component_not_value(tmp_path, capsys):
    plan, path, args = setup(tmp_path)
    plan["literals"]["authHost"] = "PRIVATE invalid host"
    path.write_text(json.dumps(plan))
    result = run(capsys, *args, "--check", status=3)
    assert "0.0.0" in result["diagnostics"][0]["message"]
    assert "PRIVATE" not in json.dumps(result)


def test_replacing_a_modeled_producer_reports_the_pinned_declaration(tmp_path, capsys):
    _, _, args = setup(tmp_path, scalar=True)
    out = tmp_path / "out"
    first = run(capsys, *args, "--check", status=3)
    second = run(capsys, *args, "--output", out, status=3)
    assert first == second and not out.exists()
    assert first["diagnostics"][0]["code"] == "JMX_PLACEMENT_MODEL_DEPENDENCY"
    assert first["data"]["blocked_declaration_id"]


def test_equivalent_external_jar_is_an_explicit_dependency_not_a_second_jar(tmp_path, capsys):
    plan, path, args = setup(tmp_path)
    src = tmp_path / "source.jmx"
    root = ET.parse(src)
    top = root.find("./hashTree/hashTree")
    jar = ET.SubElement(top, "CookieManager", guiclass="CookiePanel", testclass="CookieManager",
                        testname="DonorJar", enabled="true")
    ET.SubElement(jar, "collectionProp", name="CookieManager.cookies")
    for tag, key, value in [
        ("boolProp", "clearEachIteration", "true"),
        ("boolProp", "controlledByThreadGroup", "false"),
        ("stringProp", "policy", "standard"),
        ("stringProp", "implementation",
         "org.apache.jmeter.protocol.http.control.HC4CookieHandler"),
    ]:
        ET.SubElement(jar, tag, name="CookieManager." + key).text = value
    ET.SubElement(top, "hashTree")
    root.write(src)
    plan["donor_sha256"] = digest(src)
    path.write_text(json.dumps(plan))
    out = tmp_path / "out"
    blocked = run(capsys, *args, "--output", out, status=3)
    assert blocked["data"]["required_target_cookie_manager"] == "0.1" and not out.exists()
    plan["target_cookie_manager"] = "0.1"
    path.write_text(json.dumps(plan))
    run(capsys, *args, "--output", out)
    jar, = ET.parse(out / "jmeter/scenario.jmx").iter("CookieManager")
    assert jar.get("testname") != "DonorJar"


@pytest.mark.parametrize("field,value", [
    ("model_sha256", "0" * 64), ("capture_sha256", "0" * 64), ("donor_sha256", "0" * 64),
    ("revision", True), ("fragment_id", "not-a-node"), ("mode", "automatic"),
    ("literals", {"authHost": []}), ("additional", "unexpected"),
])
def test_mismatched_declaration_creates_no_output(tmp_path, capsys, field, value):
    plan, path, args = setup(tmp_path)
    plan[field] = value
    path.write_text(json.dumps(plan))
    out = tmp_path / "out"
    run(capsys, *args, "--output", out, status=3)
    assert not out.exists()
