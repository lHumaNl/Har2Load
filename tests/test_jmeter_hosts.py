"""Offline host-layout and reversible composition contracts with synthetic requests."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter, jmeter_runtime
from har2load.domain import Har2LoadError, JSONValue
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.jmeter_composition import compose_jmx
from har2load.jmeter_hosts import HostLayoutRejected, canonical_authority, host_variables
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from har2load.shared_steps import SharedBlock
from tests.test_jmeter import blocked
from tests.test_jmeter_composition import FIRST, SECOND
from tests.test_jmeter_cookies import seed
from tests.test_jmeter_extensions import authored
from tests.test_jmeter_runtime import plan as runtime_plan
from tests.test_jmeter_runtime import prop
from tests.test_jmeter_shared_steps import block, local_runtime, private_rows
from tests.test_jmeter_sources import external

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
    assert args(root) == [("mainHost", "a.invalid"), ("host2", "b.invalid")]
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
        assert args(tree) == [("mainHost", "main.invalid"), ("host2", "side.invalid")]
        assert data.count(b"main.invalid") == data.count(b"side.invalid") == 1
        assert tree.find(".//HTTPSamplerProxy/" + ORIGINAL) is None
        assert [s.findtext(DOMAIN) for s in tree.iter("HTTPSamplerProxy")] == [
            "", "${host2}", ""] * repetitions
    assert compose(layout, literal, False) == compose(literal, literal, False)


def test_only_noncanonical_static_spellings_need_provenance() -> None:
    candidate = plan("http://[2001:0DB8:0:0:0:0:0:1]/", "https://[2001:db8::1]/")
    literal, layout = (generate(candidate, enabled) for enabled in (False, True))
    tree = ET.fromstring(layout)
    assert args(tree) == [("mainHost", "[2001:db8::1]")]
    assert [s.findtext(ORIGINAL) for s in tree.iter("HTTPSamplerProxy")] == [
        "[2001:0DB8:0:0:0:0:0:1]", None]
    assert compose(layout, literal, False) == compose(literal, literal, False)


def test_shared_aliases_count_called_occurrences_not_fragment_nodes() -> None:
    # The private host appears twice before factoring. The shared host appears four times,
    # but has only two physical samplers after factoring. The first request is private.
    urls = ("http://private.invalid/x", "https://shared.invalid/s", "http://shared.invalid:80/s")
    one, two = (generate(plan(*urls), mode) for mode in (True, False))
    root = ET.fromstring(compose(one, two, True, block(("g1", "g2"), ("g1", "g2"))))
    assert args(root) == [("mainHost", "shared.invalid"), ("host2", "private.invalid")]
    assert [s.findtext(DOMAIN) for s in root.iter("HTTPSamplerProxy")] == [
        "${host2}", "${host2}", "", ""]
    assert len(list(root.iter("ConfigTestElement"))) == 1


def test_authored_explicitly_blocked_with_no_partial_layout() -> None:
    candidate = authored()
    blocked(JMeterGenerator(host_defaults=True).generate(candidate),
            "JMETER_HOST_DEFAULTS_AUTHORED_UNSUPPORTED")
    assert generate(candidate, False) == JMeterGenerator().generate(candidate).files[ARTIFACT]


@pytest.mark.parametrize("runtime_first", [True, False])
def test_mixed_composition_full_global_defaults(runtime_first: bool) -> None:
    inputs = [generate(runtime_plan(), False), generate(plan("http://safe.invalid/"), True)]
    if not runtime_first:
        inputs.reverse()
    root = ET.fromstring(compose(*inputs, True))
    assert args(root)[0] == ("mainHost", "example.invalid" if runtime_first else "safe.invalid")
    assert prop(root.find(".//JSR223PreProcessor"), "script") == jmeter_runtime.HOST_DEFAULTS_SCRIPT
    assert ET.fromstring(compose(*inputs, False)).find(".//ConfigTestElement") is None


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
    (".//TestPlan//stringProp[@name='Argument.value']", "${untrusted}"),
])
def test_every_layout_field_round_trips_before_any_transform(xpath: str, value: str) -> None:
    data = generate(plan("https://ORIGINAL.invalid/", "http://other.invalid/"), True)
    root = ET.fromstring(data)
    root.find(xpath).text = value
    for mode in (False, True):
        with pytest.raises(Har2LoadError) as exc:
            compose(data, ET.tostring(root), mode)
        assert exc.value.code == "COMPOSE_JMX_INVALID"


def dynamic(parts: tuple[str | RuntimeSlot, ...]) -> RequestPlan:
    candidate = runtime_plan(external("x"))
    runtime = candidate.runtime
    assert runtime is not None
    request = replace(runtime.requests[0], url=RuntimeTemplate(parts))
    return replace(candidate, runtime=replace(runtime, requests=(request,)))


def scalar_method(method: str) -> RequestPlan:
    candidate = dynamic(("https://[2001:0DB8::1]:08443?p=+%2F&p=", RuntimeSlot("b", "v1", "form")))
    runtime = candidate.runtime
    assert runtime is not None
    original = candidate.requests[0]
    native = replace(original, method=method, body=None if method == "GET" else original.body)
    template = runtime.requests[0]
    request = replace(template, body=None if method == "GET" else template.body)
    return replace(candidate, requests=(native,), runtime=replace(runtime, requests=(request,)))


@pytest.mark.parametrize("method", ["GET", "DELETE", "POST"])
def test_scalar_uses_fixed_authority_and_full_url_for_unmodified_suffix(method: str) -> None:
    candidate = scalar_method(method)
    legacy, layout = (generate(candidate, mode) for mode in (False, True))
    root = ET.fromstring(layout)
    assert args(root) == [("token", "x"), ("mainHost", "[2001:db8::1]")]
    sampler = root.find(".//HTTPSamplerProxy")
    assert sampler.find(ORIGINAL) is None
    assert prop(sampler, "HTTPSampler.protocol") == "https"
    assert prop(sampler, "HTTPSampler.port") == "8443"
    assert prop(sampler, "HTTPSampler.domain") == ""
    assert prop(sampler, "HTTPSampler.path") == jmeter_runtime.FAILED_URL
    assert "sampler.getDomain()" in prop(root.find(".//JSR223PreProcessor"), "script")
    assert prop(root.find(".//JSR223PostProcessor"), "script") == jmeter_runtime.SCRIPT
    assert compose(legacy, layout, False) == compose(legacy, legacy, False)
    assert compose(legacy, layout, True) == compose(legacy, legacy, True)


@pytest.mark.parametrize("candidate", [plan("http://example.invalid/"), runtime_plan()])
def test_redundant_marker_is_not_a_recognized_layout(candidate: RequestPlan) -> None:
    layout = generate(candidate, True)
    tree = ET.fromstring(layout)
    sampler = tree.find(".//HTTPSamplerProxy")
    ET.SubElement(sampler, "stringProp", name="Har2Load.original_domain").text = "example.invalid"
    with pytest.raises(Har2LoadError) as exc:
        compose(layout, ET.tostring(tree), False)
    assert exc.value.code == "COMPOSE_JMX_INVALID"


def test_shared_scalar_keeps_caller_local_configs_and_new_script_only_before() -> None:
    one, two = generate(local_runtime("x"), True), generate(local_runtime("y"), False)
    shared = block(("gx",), ("gy",))
    layout, literal = (ET.fromstring(compose(one, two, mode, shared)) for mode in (True, False))
    for label in (FIRST, SECOND):
        assert private_rows(layout, label) == private_rows(literal, label)
    for pre in layout.iter("JSR223PreProcessor"):
        assert prop(pre, "script") == jmeter_runtime.HOST_DEFAULTS_SCRIPT
        assert prop(pre, "parameters").startswith("${har2load.shared.")
    for post in layout.iter("JSR223PostProcessor"):
        assert prop(post, "script") == jmeter_runtime.SCRIPT


@pytest.mark.parametrize("parts", [
    ("https://", RuntimeSlot("b", "v1", "path"), "/"),
    ("https://safe.invalid", RuntimeSlot("b", "v1", "form")),
    ("https://${untrusted}/x",), ("ftp://safe.invalid/",), ("https://[::1]:65536/",),
])
def test_cannot_enable_static_host_policy_over_unexpandable_scalar(
    parts: tuple[str | RuntimeSlot, ...],
) -> None:
    candidate = dynamic(parts)
    blocked(JMeterGenerator(host_defaults=True).generate(candidate),
            "JMETER_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED")
    old = generate(candidate, False)
    with pytest.raises(Har2LoadError) as exc:
        compose(old, old, True)
    assert exc.value.code == "COMPOSE_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED"


@pytest.mark.parametrize("declaration", [external(None, key="mainHost"),
                                         {**external("x"), "name": "mainHost"}])
def test_existing_keys_even_absent_and_exported_names_are_not_shadowed(
    declaration: dict[str, JSONValue],
) -> None:
    candidate = runtime_plan(declaration)
    blocked(JMeterGenerator(host_defaults=True).generate(candidate),
            "JMETER_HOST_DEFAULTS_NAME_COLLISION")
    old = generate(candidate, False)
    with pytest.raises(Har2LoadError) as exc:
        compose(old, old, True)
    assert exc.value.code == "COMPOSE_HOST_DEFAULTS_NAME_COLLISION"


def test_collision_is_checked_against_actual_global_aliases() -> None:
    runtime = generate(runtime_plan({**external(None), "name": "host2"}), True)
    second = generate(plan("http://second.invalid/"), False)
    with pytest.raises(Har2LoadError) as exc:
        compose(runtime, second, True)
    assert exc.value.code == "COMPOSE_HOST_DEFAULTS_NAME_COLLISION"


@pytest.mark.parametrize("first,claim", [(True, False), (False, True)])
def test_manifest_layout_claim_must_match_verified_jmx(first: bool, claim: bool) -> None:
    inputs = [(FIRST, generate(runtime_plan(), first)), (SECOND, generate(runtime_plan(), False))]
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
    assert args(root) == [("mainHost", host)]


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
def test_wrong_script_role_is_never_normalized(xpath: str) -> None:
    data = generate(runtime_plan(), True)
    root = ET.fromstring(data)
    root.find(xpath + "/stringProp[@name='script']").text = (
        jmeter_runtime.SCRIPT if "PreProcessor" in xpath else jmeter_runtime.HOST_DEFAULTS_SCRIPT)
    with pytest.raises(Har2LoadError) as exc:
        compose(data, ET.tostring(root), False)
    assert exc.value.code == "COMPOSE_JMX_INVALID"
