"""Offline contract tests using synthetic, generator-produced 0.11 plans."""

import base64
import hashlib
import json
import socket
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal

import pytest

from har2load import jmeter, jmeter_composition
from har2load.domain import Har2LoadError
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.jmeter_composition import compose_jmx
from har2load.jmeter_labels import FOLDED_BINDINGS
from har2load.jmeter_sources import literal_input
from har2load.shared_steps import SharedBlock, StepUse
from tests.test_jmeter import plan as static
from tests.test_jmeter_cookies import same_name_seeds
from tests.test_jmeter_extensions import authored
from tests.test_jmeter_headers import headers
from tests.test_jmeter_runtime import config, correlation, plan, prop, variable
from tests.test_jmeter_sources import external

FIRST, SECOND = "TF_UC1.1", "TF_UC2"


def generated(candidate: RequestPlan) -> bytes:
    build = JMeterGenerator().generate(candidate)
    assert build.status == "generated", build.diagnostics
    return build.files[ARTIFACT]


def composed(one: RequestPlan, two: RequestPlan) -> ET.Element:
    return ET.fromstring(compose_jmx([(FIRST, generated(one)), (SECOND, generated(two))]))


def tags(tree: ET.Element) -> list[str]:
    return [node.tag for node in tree[::2]]


def test_explicit_paths_and_separate_debug_groups_preserve_step_order() -> None:
    one = static(name="A & B")
    second = replace(one.requests[0], id="r2", group_id="g2")
    third = replace(second, id="r3")
    one = replace(one, requests=(*one.requests, second, third),
                  groups=(*one.groups, NativeGroup("g2", "A & B", ("r3", "r2"))))
    branch = composed(one, static())[0][1]
    assert tags(branch) == ["ThreadGroup", "TestFragmentController"] * 2 + ["ResultCollector"]
    for offset, label in [(0, FIRST), (4, SECOND)]:
        group, children, wrapper, steps = branch[offset:offset + 4]
        assert group.get("testname") == "DebugTG_" + label and wrapper.get("testname") == label
        assert tags(children) == ["CookieManager", "ModuleController", "DebugSampler"]
        assert [p.text for p in children[2][0]] == ["Test Plan", "Har2Load", label]
        assert all(node.tag == "GenericController" for node in steps[::2])
    assert [s.get("testname") for s in branch[3][::2]] == ["TF_1_A & B", "TF_2_A & B"]
    assert [prop(s, "TestPlan.comments") for s in branch[3].iter("HTTPSamplerProxy")] == [
        "r1", "r3", "r2"]


def input_plan(value: str | None, spare: str | None) -> RequestPlan:
    candidate = plan(external(value))
    assert candidate.runtime is not None
    extra = {**external(spare, key="spare"), "name": "unbound", "id": "v2"}
    alias = {**external(None), "name": "alias", "id": "v3"}
    runtime = replace(candidate.runtime, variables=(*candidate.runtime.variables, extra, alias))
    return replace(candidate, runtime=runtime)


def assert_declarations(nodes: list[ET.Element], label: str) -> None:
    for node in nodes:
        declarations = config(node)["variables"]
        assert [d["source"]["key"] for d in declarations] == [
            f"har2load.input.{label}.{k}" for k in ("token", "spare", "token")]
        assert [d["name"] for d in declarations] == ["token", "unbound", "alias"]


def test_runtime_keys_scope_all_inputs_including_missing_and_unbound() -> None:
    first_value = '\\dir\r\n${x}\\\\end'
    first, second = input_plan(first_value, None), input_plan(None, "SYNTHETIC_PRIVATE")
    document = composed(first, second)
    assert not document.findall(".//elementProp[@elementType='Argument']")
    branch = document[0][1]
    for offset, label, key, value in [(0, FIRST, "token", first_value),
                                       (4, SECOND, "spare", "SYNTHETIC_PRIVATE")]:
        children, steps = branch[offset + 1], branch[offset + 3]
        assert tags(children) == ["CookieManager", "JSR223Sampler", "ModuleController",
                                  "DebugSampler"]
        parameters, subtree = children[3]
        assert parameters.tag == "UserParameters" and len(subtree) == 0
        assert [p.text for p in parameters.find("*[@name='UserParameters.names']")] == [
            f"har2load.input.{label}.{key}"]
        assert [p.text for p in parameters.findall("*[@name='UserParameters.thread_values']/*/*")
                ] == [literal_input(value)]
        assert_declarations([children[2], *steps.iter("JSR223PreProcessor"),
                             *steps.iter("JSR223PostProcessor")], label)
    assert b"SYNTHETIC_PRIVATE" not in ET.tostring(branch[1])
    assert FIRST.encode() not in ET.tostring(branch[5])


def test_static_body_and_names_round_trip_with_carriage_returns() -> None:
    body = b"x\r\ny\rz"
    request = NativeRequest("r", "g1", "POST", "https://example.invalid/",
                            (("Content-Type", "text/plain"),), body)
    tree = composed(static(request, "my group\r\n2"), plan())
    assert tree.find(".//GenericController").get("testname") == "TF_1_my group\r\n2"
    assert tree.find(".//*[@name='Argument.value']").text == body.decode()


def rejected(data: bytes) -> Har2LoadError:
    inputs = [(FIRST, generated(static())), (SECOND, data)]
    with pytest.raises(Har2LoadError) as error:
        compose_jmx(inputs)
    assert inputs[1][1] is data
    assert error.value.code.startswith("COMPOSE_") and error.value.exit_code == 3
    assert "PRIVATE" not in str(error.value)
    return error.value


@pytest.mark.parametrize("candidate,defaults,historical_sha256", [
    (static(), False, "bbf85684cc04701ed41342fa297f423c86c1be6d5a1ded6373d22216dbb67e83"),
    (static(), True, "9727e34133163e2a376158037784c21dae69e64a19d2ed4555d046fbc7fe7fff"),
    (plan(), False, "353d0cd120c4d6ce915a8fbd1250c43930faf0b0ed3cf437b3f0797b62d78032"),
    (plan(), True, "c80752fc428b7d4cddcdfa37bcd83dbebb5ce414788d560b0367d5847ed727d2"),
])
def test_compose_preserves_verified_labels_across_layout_conversion(
    candidate: RequestPlan, defaults: bool, historical_sha256: str,
) -> None:
    old = JMeterGenerator(host_defaults=defaults, legacy_sampler_labels=True,
                          argument_mode="raw").generate(candidate)
    new = JMeterGenerator(host_defaults=defaults).generate(candidate)
    # Pinned from the pre-endpoint-label generator, not the current round-trip implementation.
    assert hashlib.sha256(old.files[ARTIFACT]).hexdigest() == historical_sha256
    inputs = [(FIRST, old.files[ARTIFACT]), (SECOND, new.files[ARTIFACT])]
    result = ET.fromstring(compose_jmx(inputs, host_defaults=not defaults))
    new_label = ET.fromstring(new.files[ARTIFACT]).find(".//HTTPSamplerProxy").attrib["testname"]
    assert new_label != "HTTP_1_r1"
    assert [s.attrib["testname"] for s in result.iter("HTTPSamplerProxy")] == [
        "HTTP_1_r1", new_label]


@pytest.mark.parametrize("mode", ["auto", "editable", "raw"])
@pytest.mark.parametrize("include_query", [False, True])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_raw_round_trip_preserves_argument_rows_labels_and_body(
    mode: str, include_query: bool, method: str,
) -> None:
    pairs = "x=first&x=second"
    request = NativeRequest("r1", "g1", method, "https://example.invalid/path",
                            (("Content-Type", "application/x-www-form-urlencoded"),))
    request = (replace(request, url=request.url + "?" + pairs) if method == "GET" else
               replace(request, body=pairs.encode(), body_kind="form"))
    artifact = JMeterGenerator(argument_mode=mode, include_query=include_query
                               ).generate(static(request)).files[ARTIFACT]
    original = ET.fromstring(artifact).find(".//HTTPSamplerProxy")
    combined = compose_jmx([(FIRST, artifact), (SECOND, artifact)])
    assert original is not None
    assert [ET.tostring(s) for s in ET.fromstring(combined).iter("HTTPSamplerProxy")] == [
        ET.tostring(original)] * 2


@pytest.mark.parametrize("tamper", ["value", "order", "marker", "unchanged"])
def test_noncanonical_editable_rows_must_agree_with_original_source(tamper: str) -> None:
    request = replace(static().requests[0], url="https://example.invalid/path?x=%41&x=b")
    data = JMeterGenerator(argument_mode="editable", include_query=True).generate(
        static(request)).files[ARTIFACT]
    root = ET.fromstring(data)
    if tamper == "unchanged":
        assert compose_jmx([(FIRST, data), (SECOND, data)])
        return
    sampler = root.find(".//HTTPSamplerProxy")
    rows = sampler.find("elementProp[@guiclass='HTTPArgumentsPanel']/collectionProp")
    if tamper == "value":
        rows[0].find("stringProp[@name='Argument.value']").text = "PRIVATE_EDIT"
    elif tamper == "order":
        rows[:] = list(reversed(rows))
    else:
        sampler.remove(sampler.find("stringProp[@name='Har2Load.original_query_b64_v1']"))
    assert rejected(ET.tostring(root)).code == "COMPOSE_JMX_INVALID"


def test_raw_composer_does_not_infer_argument_policy_per_sampler() -> None:
    first = replace(static().requests[0], url="https://example.invalid/path?x=one")
    second = replace(first, id="r2")
    group = replace(static().groups[0], exchange_ids=(first.id, second.id))
    model = RequestPlan((first, second), (group,))
    raw = ET.fromstring(JMeterGenerator(argument_mode="raw").generate(model).files[ARTIFACT])
    named = ET.fromstring(JMeterGenerator().generate(model).files[ARTIFACT])
    before = raw.find(".//HTTPSamplerProxy")
    parent = next(node for node in raw.iter("hashTree") if before in list(node))
    parent[list(parent).index(before)] = named.find(".//HTTPSamplerProxy")
    assert rejected(ET.tostring(raw)).code == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("label", ["HTTP_2_r2", "HTTP_3_r2", "PRIVATE"])
def test_raw_round_trip_rejects_mixed_and_forged_sampler_labels(label: str) -> None:
    one = static()
    two = replace(one.requests[0], id="r2")
    candidate = replace(one, requests=(*one.requests, two),
                        groups=(replace(one.groups[0], exchange_ids=("r1", "r2")),))
    tree = ET.fromstring(generated(candidate))
    samplers = tree.findall(".//HTTPSamplerProxy")
    samplers[1].set("testname", label)
    assert rejected(ET.tostring(tree)).code == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("legacy_first", [True, False])
def test_shared_step_uses_verified_representative_labels(legacy_first: bool) -> None:
    model = correlation()
    inputs = [(label, JMeterGenerator(host_defaults=True, legacy_sampler_labels=legacy,
                                      argument_mode="raw" if legacy else "auto")
               .generate(model).files[ARTIFACT])
              for label, legacy in ((FIRST, legacy_first), (SECOND, not legacy_first))]
    expected = [n.attrib["testname"] for n in ET.fromstring(inputs[0][1]).iter("HTTPSamplerProxy")]
    uses = tuple(StepUse(label, "a" * 64, ("g1",)) for label, _ in inputs)
    sharing = (SharedBlock("TF_Common", uses),)
    tree = ET.fromstring(compose_jmx(inputs, shared_steps=sharing, host_defaults=True))
    assert [n.attrib["testname"] for n in tree.iter("HTTPSamplerProxy")] == expected
    assert [prop(n, "TestPlan.comments") for n in tree.iter("HTTPSamplerProxy")] == ["r1", "r2"]


@pytest.mark.parametrize("other", [(), ((0, "alternate"),)])
def test_static_shared_steps_require_identical_folded_binding_declarations(
    other: tuple[tuple[int, str], ...],
) -> None:
    request = static().requests[0]
    inputs = [(label, generated(static(replace(request, label_path_bindings=bindings))))
              for label, bindings in ((FIRST, ((0, "item"),)), (SECOND, other))]
    uses = tuple(StepUse(label, "a" * 64, ("g1",)) for label, _ in inputs)
    with pytest.raises(Har2LoadError) as err:
        compose_jmx(inputs, shared_steps=(SharedBlock("TF_Common", uses),))
    assert err.value.code == "COMPOSE_SHARED_MISMATCH"


@pytest.mark.parametrize("metadata", ['[[0,"bad name"]]', '[[0, "item"]]', '[[0,"alternate"]]'])
def test_raw_folded_metadata_must_be_valid_canonical_and_match_the_label(metadata: str) -> None:
    request = replace(static().requests[0], label_path_bindings=((0, "item"),))
    tree = ET.fromstring(generated(static(request)))
    field = tree.find(f".//HTTPSamplerProxy/stringProp[@name='{FOLDED_BINDINGS}']")
    assert field is not None
    field.text = metadata
    assert rejected(ET.tostring(tree)).code == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("prefix", [b"<!DOCTYPE x>", b'<!DOCTYPE x [<!ENTITY x "PRIVATE">]>',
                                    b"<?PRIVATE data?>", b"<!--PRIVATE-->"])
def test_forbidden_xml_markup(prefix: bytes) -> None:
    rejected(prefix + generated(static()).split(b"\n", 1)[1])


@pytest.mark.parametrize("xpath,attribute,value", [
    (".//TestPlan", "enabled", "false"), (".//DebugSampler", "testclass", "PRIVATE"),
    (".//ResultCollector/stringProp[@name='filename']", "", "PRIVATE"),
    (".//ModuleController/collectionProp/stringProp[last()]", "", "PRIVATE"),
    (".//JSR223PostProcessor/stringProp[@name='script']", "", "PRIVATE"),
    (".//JSR223Sampler/stringProp[@name='parameters']", "", "PRIVATE"),
    (".//JSR223PreProcessor/stringProp[@name='filename']", "", "PRIVATE"),
])
def test_changed_profile_is_not_silently_accepted(xpath: str, attribute: str, value: str) -> None:
    tree = ET.fromstring(generated(plan()))
    node = tree.find(xpath)
    assert node is not None
    if attribute:
        node.set(attribute, value)
    else:
        node.text = value
    rejected(ET.tostring(tree))


@pytest.mark.parametrize("xpath", [".//TestPlan", ".//CookieManager", ".//HTTPSamplerProxy",
                                   ".//TransactionController", "./hashTree/hashTree"])
def test_refuse_unknown_component_or_property_even_beside_valid_ones(xpath: str) -> None:
    tree = ET.fromstring(generated(static()))
    ET.SubElement(tree.find(xpath), "PRIVATE")
    rejected(ET.tostring(tree))


def test_refuse_authored_even_when_only_in_an_event_config() -> None:
    assert rejected(generated(authored())).code == "COMPOSE_AUTHORED_UNSUPPORTED"
    tree = ET.fromstring(generated(plan()))
    node = tree.find(".//JSR223PostProcessor")
    record = config(node)
    record["extensions"]["helpers"].append({"id": "PRIVATE"})
    node.find("stringProp[@name='parameters']").text = base64.b64encode(
        json.dumps(record).encode()).decode()
    assert rejected(ET.tostring(tree)).code == "COMPOSE_AUTHORED_UNSUPPORTED"


def test_seeded_cookies_preserve_native_flags_and_locations_only_in_their_own_uc() -> None:
    one = replace(static(), initial_cookies=same_name_seeds())
    two = replace(plan(), initial_cookies=(replace(same_name_seeds()[0], value="other"),))
    branch = composed(one, two)[0][1]
    assert not branch.findall("CookieManager")
    for subtree, model in [(branch[1], one), (branch[5], two)]:
        source = ET.fromstring(generated(model)).find(".//CookieManager")
        assert ET.tostring(subtree[0]) == ET.tostring(source)
    assert b"SYNTHETIC_ROOT_COOKIE" not in ET.tostring(branch[5])


def script_fields(data: bytes) -> list[tuple[str, str]]:
    return [(prop(n, "parameters"), prop(n, "script")) for n in ET.fromstring(data).iter()
            if n.tag.startswith("JSR223")]


@pytest.mark.parametrize("candidate", [
    headers(), correlation(), plan(variable({"kind": "generated", "generator": "uuid"})),
    plan({**variable({"kind": "generated", "generator": "integer",
         "minimum": -(2**63), "maximum": 2**63 - 1}), "value_type": "integer"}),
    plan({**variable({"kind": "literal", "value": Decimal("1E-10000")}),
          "value_type": "number", "change_id": "actual-1"}),
])
def test_non_external_configs_and_scripts_are_byte_for_byte_preserved(
    candidate: RequestPlan, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_: object, **__: object) -> None:
        pytest.fail("Composition must not run a process or access the network")
    first, other = generated(candidate), generated(static())
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    inputs = [(FIRST, first), (SECOND, other)]
    composed_bytes = compose_jmx(inputs)
    assert composed_bytes == compose_jmx(inputs)
    assert script_fields(composed_bytes) == script_fields(first)


@pytest.mark.parametrize("data", [b"<broken", b"<x/>", b"<x>" * 50 + b"</x>" * 50])
def test_depth_and_malformed_xml_are_value_free(data: bytes) -> None:
    err = rejected(data)
    assert err.code == ("COMPOSE_LIMIT" if data.startswith(b"<x>") else "COMPOSE_JMX_INVALID")


@pytest.mark.parametrize("data,code", [(b"PRIVATE malformed data", "COMPOSE_JMX_INVALID"),
                                       (generated(authored()), "COMPOSE_AUTHORED_UNSUPPORTED")])
def test_failed_second_input_identified_only_by_ordinal(data: bytes, code: str) -> None:
    err = rejected(data)
    assert err.code == code
    assert str(err) == "JMeter composition is blocked for UC input #2."


def test_aggregate_budget_is_checked_before_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    one = generated(static())
    monkeypatch.setattr(jmeter_composition, "MAX_GENERATED_BYTES", len(one))
    with pytest.raises(Har2LoadError) as err:
        compose_jmx([(FIRST, one), (SECOND, one)])
    assert err.value.code == "COMPOSE_LIMIT"


def test_expanded_output_budget_is_checked_independently(monkeypatch: pytest.MonkeyPatch) -> None:
    candidate = plan(external())
    declarations = tuple({**external(key=f"k{i}"), "id": f"v{i}", "name": f"val{i}"}
                         for i in range(64))
    candidate = replace(candidate, runtime=replace(candidate.runtime, variables=declarations))
    data = generated(candidate)
    inputs = [(FIRST, data), (SECOND, data)]
    assert len(compose_jmx(inputs)) > 2 * len(data)
    monkeypatch.setattr(jmeter, "MAX_GENERATED_BYTES", 2 * len(data))
    with pytest.raises(Har2LoadError) as err:
        compose_jmx(inputs)
    assert err.value.code == "COMPOSE_LIMIT" and err.value.exit_code == 3
