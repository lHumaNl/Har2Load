"""Offline host-layout and reversible composition contracts with synthetic requests."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load.domain import Har2LoadError
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.jmeter_composition import compose_jmx
from har2load.jmeter_hosts import HostLayoutRejected, canonical_authority, host_variables, lower
from har2load.shared_steps import SharedBlock, StepUse
from tests.test_jmeter import blocked
from tests.test_jmeter_cookies import seed
from tests.test_jmeter_json_extractor import _plan as runtime_plan

FIRST, SECOND = "TF_UC1.1", "TF_UC2"

DOMAIN = "stringProp[@name='HTTPSampler.domain']"
ORIGINAL = "stringProp[@name='Har2Load.original_domain']"


def plan(*urls: str) -> RequestPlan:
    requests = tuple(NativeRequest(f"r{i}", f"g{i}", "GET", url) for i, url in enumerate(urls))
    groups = tuple(NativeGroup(r.group_id, r.group_id, (r.id,)) for r in requests)
    return RequestPlan(tuple(reversed(requests)), groups)


def generate(candidate: RequestPlan, enabled: bool) -> bytes:
    result = JMeterGenerator(host_defaults=enabled).generate(candidate)
    assert result.status == "generated", result.diagnostics
    return result.files[ARTIFACT]


def args(root: ET.Element) -> list[tuple[str | None, str | None]]:
    return [(e.get("name"), e.findtext("stringProp[@name='Argument.value']")) for e in
            root.findall("./hashTree/TestPlan/elementProp/collectionProp/elementProp")]


def assert_empty_plan_udv(root: ET.Element) -> None:
    hidden, = root.findall("./hashTree/TestPlan/"
                           "elementProp[@name='TestPlan.user_defined_variables']/"
                           "collectionProp[@name='Arguments.arguments']")
    assert len(hidden) == 0


def _target_args(root: ET.Element) -> list[tuple[str | None, str | None]]:
    assert_empty_plan_udv(root)
    target, = root.findall("./hashTree/hashTree/Arguments")
    assert target.get("testname") == "UDV Target"
    assert target.get("enabled") == "true" and target.get("guiclass") == "ArgumentsPanel"
    assert [node.tag for node in root[0][1][:4]] == [
        "Arguments", "hashTree", "ConfigTestElement", "hashTree"]
    return [(e.get("name"), e.findtext("stringProp[@name='Argument.value']"))
            for e in target.findall("collectionProp/elementProp")]


def compose(one: bytes, two: bytes, enabled: bool, *blocks: SharedBlock) -> bytes:
    return compose_jmx([(FIRST, one), (SECOND, two)], host_defaults=enabled, shared_steps=blocks)


def test_rank_helper_and_effective_order_with_tied_hosts_and_mixed_origins() -> None:
    hosts = ["d", "b", "a", "c", "a", "c", "b", "b"]
    assert list(host_variables(iter(hosts)).items()) == [
        ("b", "mainHost"), ("a", "host2"), ("c", "host3"), ("d", "host4")]
    assert host_variables(()) == {}
    data = generate(plan("http://A.invalid:80/a", "https://b.invalid:999/x",
                         "https://a.invalid/", "http://B.invalid/"), True)
    root = ET.fromstring(data)
    assert _target_args(root) == [("mainHost", "a.invalid"), ("host2", "b.invalid")]
    assert root.findtext("./hashTree/hashTree/ConfigTestElement/" + DOMAIN) == "${mainHost}"
    assert root.find(".//ConfigTestElement/elementProp/collectionProp") is not None
    samplers = list(root.iter("HTTPSamplerProxy"))
    assert [s.findtext(DOMAIN) for s in samplers] == ["", "${host2}", "", "${host2}"]
    assert [s.findtext("stringProp[@name='HTTPSampler.port']") for s in samplers] == [
        "80", "999", "", ""]
    assert [s.findtext("stringProp[@name='HTTPSampler.protocol']") for s in samplers] == [
        "http", "https", "https", "http"]


def test_non_host_properties_unchanged_and_original_spelling_reversible() -> None:
    url = "https://Example.invalid/Example.invalid?q=Example.invalid"
    original = plan(url)
    req = replace(original.requests[0], method="POST", body=b"Example.invalid",
                  headers=(("Content-Type", "text/plain"), ("X-Domain", "Example.invalid")))
    candidate = replace(original, requests=(req,), initial_cookies=(seed(),))
    literal, layout = generate(candidate, False), generate(candidate, True)
    a, b = ET.fromstring(literal), ET.fromstring(layout)
    assert b.findtext(".//HTTPSamplerProxy/" + ORIGINAL) == "Example.invalid"
    for xpath in [".//CookieManager", ".//HeaderManager", ".//HTTPSamplerProxy/elementProp",
                  ".//HTTPSamplerProxy/stringProp[@name='HTTPSampler.path']"]:
        assert ET.tostring(a.find(xpath)) == ET.tostring(b.find(xpath))
    assert compose(layout, literal, False) == compose(literal, literal, False)
    assert compose(layout, literal, True) == compose(literal, literal, True)


def test_canonical_static_hosts_appear_only_once_in_udvs_even_after_composition() -> None:
    candidate = plan("http://main.invalid/", "https://side.invalid/", "https://main.invalid/x")
    literal, layout = (generate(candidate, enabled) for enabled in (False, True))
    for data, repetitions in [(layout, 1), (compose(layout, literal, True), 2)]:
        tree = ET.fromstring(data)
        assert _target_args(tree) == [("mainHost", "main.invalid"), ("host2", "side.invalid")]
        assert data.count(b"main.invalid") == data.count(b"side.invalid") == 1
        assert tree.find(".//HTTPSamplerProxy/" + ORIGINAL) is None
        assert [s.findtext(DOMAIN) for s in tree.iter("HTTPSamplerProxy")] == [
            "", "${host2}", ""] * repetitions
    assert compose(layout, literal, False) == compose(literal, literal, False)


def test_only_noncanonical_static_spellings_need_provenance() -> None:
    candidate = plan("http://[2001:0DB8:0:0:0:0:0:1]/", "https://[2001:db8::1]/")
    literal, layout = (generate(candidate, enabled) for enabled in (False, True))
    tree = ET.fromstring(layout)
    assert _target_args(tree) == [("mainHost", "[2001:db8::1]")]
    assert [s.findtext(ORIGINAL) for s in tree.iter("HTTPSamplerProxy")] == [
        "[2001:0DB8:0:0:0:0:0:1]", None]
    assert compose(layout, literal, False) == compose(literal, literal, False)


def test_shared_aliases_count_called_occurrences_not_fragment_nodes() -> None:
    # The private host appears twice before factoring. The shared host appears four times,
    # but has only two physical samplers after factoring. The first request is private.
    urls = ("http://private.invalid/x", "https://shared.invalid/s", "http://shared.invalid:80/s")
    one, two = (generate(plan(*urls), mode) for mode in (True, False))
    shared = SharedBlock("TF_Common", tuple(
        StepUse(uc, "0" * 64, ("g1", "g2")) for uc in (FIRST, SECOND)))
    root = ET.fromstring(compose(one, two, True, shared))
    assert _target_args(root) == [("mainHost", "shared.invalid"), ("host2", "private.invalid")]
    assert [s.findtext(DOMAIN) for s in root.iter("HTTPSamplerProxy")] == [
        "${host2}", "${host2}", "", ""]
    assert len(list(root.iter("ConfigTestElement"))) == 1


@pytest.mark.parametrize("defaults", [False, True])
def test_historical_runtime_layout_is_rejected_even_for_a_native_extractor(defaults: bool) -> None:
    blocked(JMeterGenerator(host_defaults=defaults, environment_aliases=None).generate(
        runtime_plan()), "JMETER_NATIVE_FIELDS_REQUIRE_ORDINARY_LAYOUT")


@pytest.mark.parametrize("url", ["http://bad_host.invalid/", "http://foo%20bar/",
                                 "http://[fe80::1%25zone]/", "http://host.invalid:/"])
def test_unrepresentable_authorities_block_only_new_layout(url: str) -> None:
    blocked(JMeterGenerator(host_defaults=True).generate(plan(url)),
            "JMETER_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED")


@pytest.mark.parametrize("xpath,value", [
    (".//ConfigTestElement/" + DOMAIN, "${host2}"),
    (".//HTTPSamplerProxy/" + DOMAIN, "${mainHost}"),
    (".//HTTPSamplerProxy/" + DOMAIN, "${__groovy(untrusted)}"),
    (".//HTTPSamplerProxy/" + DOMAIN, "${host02}"),
    (".//HTTPSamplerProxy/" + DOMAIN, "${host999}"),
    (".//HTTPSamplerProxy/" + ORIGINAL, "forged.invalid"),
    (".//Arguments[@testname='UDV Target']//stringProp[@name='Argument.value']", "${untrusted}"),
])
def test_every_layout_field_round_trips_before_any_transform(xpath: str, value: str) -> None:
    data = generate(plan("https://ORIGINAL.invalid/", "http://other.invalid/"), True)
    root = ET.fromstring(data)
    root.find(xpath).text = value
    for mode in (False, True):
        with pytest.raises(Har2LoadError) as exc:
            compose(data, ET.tostring(root), mode)
        assert exc.value.code == "COMPOSE_JMX_INVALID"


def test_hidden_copy_of_a_visible_alias_blocks_composition() -> None:
    data = generate(plan("http://example.invalid/"), True)
    tree = ET.fromstring(data)
    hidden, = tree.findall("./hashTree/TestPlan/elementProp/collectionProp")
    visible, = tree.findall("./hashTree/hashTree/Arguments/collectionProp/elementProp")
    hidden.append(visible)
    with pytest.raises(Har2LoadError) as exc:
        compose(data, ET.tostring(tree), True)
    assert exc.value.code == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("hidden", [False, True])
def test_static_lowering_cannot_shadow_preexisting_variables(hidden: bool) -> None:
    candidate = plan("https://example.invalid/")
    tree = ET.fromstring(generate(candidate, False))
    test_plan, branch = tree[0]
    if hidden:
        collection, = test_plan.findall("elementProp/collectionProp")
        ET.SubElement(collection, "elementProp", name="mainHost", elementType="Argument")
    else:
        jmeter._component(branch, "Arguments", "ArgumentsPanel", "UDV Target")
    with pytest.raises(HostLayoutRejected, match="^JMETER_HOST_DEFAULTS_NAME_COLLISION$"):
        lower(test_plan, branch, ((branch, candidate),))


def test_redundant_marker_is_not_a_recognized_layout() -> None:
    layout = generate(plan("http://example.invalid/"), True)
    tree = ET.fromstring(layout)
    sampler = tree.find(".//HTTPSamplerProxy")
    ET.SubElement(sampler, "stringProp", name="Har2Load.original_domain").text = "example.invalid"
    with pytest.raises(Har2LoadError) as exc:
        compose(layout, ET.tostring(tree), False)
    assert exc.value.code == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("first,claim", [(True, False), (False, True)])
def test_manifest_layout_claim_must_match_verified_jmx(first: bool, claim: bool) -> None:
    candidate = plan("http://static.invalid/")
    inputs = [(FIRST, generate(candidate, first)), (SECOND, generate(candidate, False))]
    with pytest.raises(Har2LoadError) as exc:
        compose_jmx(inputs, source_layouts=(claim, False))
    assert exc.value.code == "COMPOSE_JMX_INVALID"


@pytest.mark.parametrize("authority,host", [
    ("X.invalid:65535", "x.invalid"), ("x.invalid.", "x.invalid."),
    ("[2001:0000::1]:00080", "[2001::1]"), ("127.0.0.1:01", "127.0.0.1"),
])
def test_shared_inventory_authority_and_renderer_agree(authority: str, host: str) -> None:
    assert canonical_authority(authority) == host
    root = ET.fromstring(generate(plan("http://" + authority), True))
    assert _target_args(root) == [("mainHost", host)]


@pytest.mark.parametrize("authority", [
    "", "name:", "me@x", "x:0", "x:65536", "[::1]:-1", "[not-an-ip]", "x.invalid:80/path",
    "a" * 64, "Private.${mainHost}", "foo\\host", "x:123\n", "é", "x:" + "0" * 260 + "1",
])
def test_inventory_authority_rejects_whole_unsafe_input_without_value(authority: str) -> None:
    with pytest.raises(HostLayoutRejected, match="^JMETER_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED$"):
        canonical_authority(authority)


def test_layout_output_limit_is_not_bypassed(monkeypatch: pytest.MonkeyPatch) -> None:
    candidate = plan("http://first.invalid/a", "http://second.invalid/b")
    raw = generate(candidate, False)
    plain_size = len(compose(raw, raw, False))
    monkeypatch.setattr(jmeter, "MAX_GENERATED_BYTES", len(raw))
    blocked(JMeterGenerator(host_defaults=True).generate(candidate), "JMETER_OUTPUT_LIMIT")
    monkeypatch.setattr(jmeter, "MAX_GENERATED_BYTES", plain_size)
    with pytest.raises(Har2LoadError) as exc:
        compose(raw, raw, True)
    assert exc.value.code == "COMPOSE_LIMIT"


@pytest.mark.parametrize("xpath", [".//JSR223PreProcessor", ".//JSR223PostProcessor"])
def test_unexpected_script_on_static_sampler_is_never_normalized(xpath: str) -> None:
    data = generate(plan("http://static.invalid/"), True)
    root = ET.fromstring(data)
    owner = root.find(".//HTTPSamplerProxy/..")
    branch = owner[list(owner).index(owner.find("HTTPSamplerProxy")) + 1]
    script = ET.SubElement(branch, xpath.removeprefix(".//"), testname="unexpected", enabled="true")
    ET.SubElement(script, "stringProp", name="script").text = "// synthetic"
    ET.SubElement(branch, "hashTree")
    with pytest.raises(Har2LoadError) as exc:
        compose(data, ET.tostring(root), False)
    assert exc.value.code == "COMPOSE_JMX_INVALID"
