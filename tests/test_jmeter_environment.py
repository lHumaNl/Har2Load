"""Synthetic structural tests for environment UDV and bounded address substitution."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from tests.test_jmeter_hosts import args
from tests.test_jmeter_runtime import prop

MAIN = "https://api.invalid"
SIDE = "https://api.invalid:8443"
CLEAR = "http://api.invalid"


def plan(*urls: str, headers: tuple[tuple[str, str], ...] = ()) -> RequestPlan:
    requests = tuple(NativeRequest(f"r{i}", "g", "GET", url, headers if i == 0 else ())
                     for i, url in enumerate(urls))
    return RequestPlan(requests, (NativeGroup("g", "safe", tuple(r.id for r in requests)),))


def tree(model: RequestPlan, aliases: dict[str, str] | None = None,
         groups: dict[str, list[str]] | None = None) -> ET.Element:
    result = jmeter.JMeterGenerator(environment_aliases=aliases or {}, udv_groups=groups
                                    ).generate(model)
    assert result.status == "generated", result.diagnostics
    assert result.metadata["environment_policy"] == "service_environment_v1"
    return ET.fromstring(result.files[jmeter.ARTIFACT])


def values(root: ET.Element) -> list[str]:
    return [prop(row, "Header.value") for row in root.iter("elementProp")
            if row.get("elementType") == "Header"]


def panels(root: ET.Element) -> dict[str, dict[str, str]]:
    branch = root[0][1]
    groups = {}
    for node, subtree in zip(branch[::2], branch[1::2], strict=True):
        if node.tag == "Arguments":
            assert node.attrib["enabled"] == "true" and node.attrib["guiclass"] == "ArgumentsPanel"
            assert subtree.tag == "hashTree" and not len(subtree)
            groups[node.attrib["testname"]] = {
                prop(row, "Argument.name"): prop(row, "Argument.value")
                for row in node.findall("collectionProp/elementProp")}
    return groups


def rejection(model: RequestPlan, code: str, aliases: dict[str, str] | None = None) -> None:
    result = jmeter.JMeterGenerator(environment_aliases=aliases or {}).generate(model)
    assert result.status == "blocked" and not result.files and not result.source_map
    assert [d.code for d in result.diagnostics] == [code]
    assert "private" not in repr(result.diagnostics)


def test_origin_ranking_tie_by_recording_order_defaults_and_editable_arguments() -> None:
    root = tree(plan(MAIN + "/a?q=c", SIDE + "/", CLEAR + "/", SIDE + "/2", MAIN + "/3"),
                {SIDE: "visor"})
    assert args(root) == []
    assert list(panels(root)) == ["UDV Target", "UDV Base"]
    assert panels(root)["UDV Base"] == {"encoding": "UTF-8"}
    assert panels(root)["UDV Target"] == {"mainProtocol": "https",
        "mainHost": "api.invalid", "mainPort": "443", "mainPortSuffix": "",
        "visorProtocol": "https", "visorHost": "api.invalid", "visorPort": "8443",
        "visorPortSuffix": ":8443", "service3Protocol": "http", "service3Host": "api.invalid",
        "service3Port": "80", "service3PortSuffix": ""}
    defaults, = root.iter("ConfigTestElement")
    assert [prop(defaults, "HTTPSampler." + key) for key in
            ("protocol", "domain", "port", "contentEncoding")] == [
                "${mainProtocol}", "${mainHost}", "${mainPort}", "${encoding}"]
    first, second, third, *_ = root.iter("HTTPSamplerProxy")
    assert [prop(first, "HTTPSampler." + key) for key in
            ("protocol", "domain", "port", "contentEncoding")] == [""] * 4
    assert prop(second, "HTTPSampler.domain") == "${visorHost}"
    assert prop(second, "HTTPSampler.contentEncoding") == ""
    assert prop(third, "HTTPSampler.protocol") == "${service3Protocol}"
    assert prop(third, "HTTPSampler.port") == "${service3Port}"
    assert first.findtext(".//stringProp[@name='Argument.name']") == "q"


def test_rewrite_header_uses_its_own_origin_preserves_nested_and_opaque_values() -> None:
    custom = (SIDE + "/here?next=" + MAIN + "&enc=https%3A%2F%2Fapi.invalid " +
              "<" + MAIN + ':443/x>; rel="next"')
    opaque = "encoded=https%3A%2F%2Fapi.invalid opaque=" + MAIN + "/t"
    creds = "https://user@api.invalid/path?q=" + MAIN
    headers = (("Origin", "null"), ("Origin", MAIN), ("X-Service", custom),
               ("Referer", creds), ("X-Opaque", opaque), ("X-Opaque", MAIN + ".else/path"))
    root = tree(replace(plan(MAIN, SIDE, headers=headers), jmeter_captured_hosts={
        "r0": ("api.invalid",), "r1": ("api.invalid:8443",)}), {SIDE: "visor"})
    assert values(root) == ["null", "${protocol}://${mainHost}${mainPortSuffix}",
        "${protocol}://${visorHost}${visorPortSuffix}/here?next=" + MAIN +
        "&enc=https%3A%2F%2Fapi.invalid <${protocol}://${mainHost}:${mainPort}/x>; rel=\"next\"",
        creds, opaque, MAIN + ".else/path", "${mainHost}${mainPortSuffix}",
        "${visorHost}${visorPortSuffix}"]


def test_no_host_synthesized_and_folded_binding_value_is_not_rewritten() -> None:
    model = plan(MAIN, headers=(("X-Captured", MAIN), ("X-Folded", MAIN)))
    request = replace(model.requests[0], bound_header_positions=(1,))
    root = tree(replace(model, requests=(request,)))
    assert values(root) == ["${protocol}://${mainHost}${mainPortSuffix}", MAIN]


def test_static_folded_variable_name_collision_even_without_a_binding() -> None:
    rejection(replace(plan(MAIN), jmeter_reserved_names=frozenset({"mainPort"})),
              "JMETER_ENVIRONMENT_NAME_COLLISION")


def test_static_agents_follow_capture_order_even_if_sampler_order_differs() -> None:
    agent = MAIN + "/Agent (a & b)\t"
    model = plan(MAIN, SIDE, headers=(("User-Agent", agent), ("USER-AGENT", "folded")))
    first, second = model.requests
    requests = (replace(first, bound_header_positions=(1,)),
                replace(second, headers=(("uSeR-AgEnT", ""), ("User-Agent", agent))))
    group = replace(model.groups[0], exchange_ids=(second.id, first.id))
    root = tree(replace(model, requests=requests, groups=(group,)))
    assert panels(root)["UDV Base"] == {"encoding": "UTF-8", "userAgent": agent, "userAgent2": ""}
    assert values(root) == ["${userAgent2}", "${userAgent}", "${userAgent}", "folded"]
    assert [prop(row, "Header.name") for row in root.iter("elementProp")
            if row.get("elementType") == "Header"] == ["uSeR-AgEnT", "User-Agent",
                                                      "User-Agent", "USER-AGENT"]


def test_custom_groups_move_only_requested_generated_names_after_aliasing() -> None:
    model = plan(MAIN, headers=(("User-Agent", "private"),))
    root = tree(model, {MAIN: "api"}, {"API Settings": ["apiPort", "apiPortSuffix"],
                                       "Base": ["apiHost"], "Target": ["userAgent"]})
    assert panels(root) == {
        "UDV Target": {"protocol": "https", "userAgent": "private"},
        "UDV Base": {"encoding": "UTF-8", "mainHost": "api.invalid"},
        "UDV API Settings": {"mainPort": "443", "mainPortSuffix": ""},
    }
    assert not args(root)


@pytest.mark.parametrize("groups", [
    {"Empty": []}, {"": ["encoding"]}, {"${private}": ["encoding"]},
    {"A\nB": ["encoding"]}, {"Custom": ["encoding", "encoding"]},
    {"Base": ["encoding"], "Target": ["encoding"]}, {"Custom": ["userAgent"]},
    {"Custom": ["UTF-8"]}, {"Custom": ["mainHost", "apiHost"]},
    {"Custom": ["apiPort"], "Target": ["mainPort"]}, {"Custom": ["apiProtocol"]},
])
def test_invalid_groups_fail_without_partial_artifacts(groups: dict[str, list[str]]) -> None:
    result = jmeter.JMeterGenerator(environment_aliases={MAIN: "api"}, udv_groups=groups
                                    ).generate(plan(MAIN))
    assert not result.files and not result.source_map
    assert [d.code for d in result.diagnostics] == ["JMETER_UDV_GROUP_INVALID"]


def test_grouping_cannot_change_historical_direct_generator_defaults() -> None:
    result = jmeter.JMeterGenerator(udv_groups={}).generate(plan(MAIN))
    assert result.status == "blocked" and not result.files


@pytest.mark.parametrize("value,code", [
    ("${private}", "JMETER_METASYNTAX_UNSUPPORTED"),
    ("a\\b", "JMETER_ENVIRONMENT_HEADER_UNSUPPORTED"),
])
def test_unrepresentable_static_agent_blocks(value: str, code: str) -> None:
    rejection(plan(MAIN, headers=(("User-Agent", value),)), code)


def test_second_agent_cannot_shadow_a_folded_variable() -> None:
    model = plan(MAIN, headers=(("User-Agent", "A"), ("User-Agent", "a")))
    rejection(replace(model, jmeter_reserved_names=frozenset({"userAgent2"})),
              "JMETER_ENVIRONMENT_NAME_COLLISION")


def test_request_scheme_disambiguates_identical_hostname_in_host_header() -> None:
    candidate = replace(plan(MAIN, CLEAR), jmeter_captured_hosts={
        "r0": ("api.invalid",), "r1": ("api.invalid",)})
    assert values(tree(candidate)) == ["${mainHost}${mainPortSuffix}",
                                       "${service2Host}${service2PortSuffix}"]


@pytest.mark.parametrize("endpoint,host", [(MAIN, "api.invalid:443"), (CLEAR, "api.invalid:80")])
def test_httpclient4_normalized_explicit_default_host_port_blocks_only_environment(
    endpoint: str, host: str,
) -> None:
    model = replace(plan(endpoint), jmeter_captured_hosts={"r0": (host,)})
    rejection(model, "JMETER_ENVIRONMENT_HOST_DEFAULT_PORT_UNSUPPORTED")
    assert jmeter.JMeterGenerator().generate(model).status == "generated"


def test_host_must_match_sampler_even_when_another_service_is_known() -> None:
    rejection(replace(plan(MAIN, SIDE), jmeter_captured_hosts={"r0": ("api.invalid:8443",)}),
              "JMETER_ENVIRONMENT_HOST_UNSUPPORTED")


def test_link_list_recognizes_adjacent_targets_but_not_quoted_text_or_nested_urls() -> None:
    quoted = 'title="see https://api.invalid/help \\"quoted\\" here"'
    link = f"<{MAIN}/x?next={SIDE}>,<{SIDE}/y>; {quoted};rel=next,<{MAIN}/z>"
    r = tree(plan(MAIN, SIDE, headers=(("Link", link),)))
    assert values(r) == ["<${protocol}://${mainHost}${mainPortSuffix}/x?next=" + SIDE +
                         ">,<${protocol}://${service2Host}${service2PortSuffix}/y>; " + quoted +
                         ";rel=next,<${protocol}://${mainHost}${mainPortSuffix}/z>"]


@pytest.mark.parametrize("ows", [" ", "\t"], ids=["space", "tab"])
def test_link_parameter_whitespace_preserved_and_next_service_rewritten(ows: str) -> None:
    first, second = "https://a.invalid", "https://b.invalid"
    link = f"<{first}/x>{ows};rel=next,<{second}/y>"
    root = tree(plan(first, second, headers=(("Link", link),)))
    assert values(root) == ["<${protocol}://${mainHost}${mainPortSuffix}/x>" + ows +
                            ";rel=next,<${protocol}://${service2Host}${service2PortSuffix}/y>"]


def test_reinsert_host_at_materialized_position_with_original_spelling() -> None:
    model = plan(MAIN, headers=(("X-Copy", "a"), ("X-Copy", "b"), ("Content-Type", "text/plain")))
    r = tree(replace(model, jmeter_captured_hosts={"r0": ("api.invalid",)},
                     jmeter_host_placement={"r0": ("HoST", 1)}))
    assert values(r) == ["a", "${mainHost}${mainPortSuffix}", "b", "text/plain"]
    assert [prop(row, "Header.name") for row in r.iter("elementProp")
            if row.get("elementType") == "Header"] == ["X-Copy", "HoST", "X-Copy", "Content-Type"]


@pytest.mark.parametrize("many", [False, True])
def test_restored_host_counts_in_per_sampler_and_global_limits(monkeypatch: pytest.MonkeyPatch,
                                                              many: bool) -> None:
    monkeypatch.setattr(jmeter, "MAX_HEADERS", 3 if many else 2)
    monkeypatch.setattr(jmeter, "MAX_TOTAL_HEADERS", 3)
    count = 2 if many else 1
    model = plan(*[MAIN] * count, headers=(("X-Row", "1"), ("Content-Type", "text/plain")))
    hosts = {r.id: ("api.invalid",) for r in model.requests}
    rejection(replace(model, jmeter_captured_hosts=hosts), "JMETER_HEADER_LIMIT")


@pytest.mark.parametrize("aliases,code", [
    ({MAIN: "${private}"}, "JMETER_ENVIRONMENT_ALIAS_INVALID"),
    ({MAIN + "/": "api"}, "JMETER_ENVIRONMENT_ALIAS_INVALID"),
    ({"https://private.invalid": "api"}, "JMETER_ENVIRONMENT_SERVICE_UNKNOWN"),
    ({MAIN: "service2"}, "JMETER_ENVIRONMENT_NAME_COLLISION"),
    ({MAIN: "api", SIDE: "api"}, "JMETER_ENVIRONMENT_NAME_COLLISION"),
    ({MAIN: "api", SIDE: "main"}, "JMETER_ENVIRONMENT_NAME_COLLISION"),
    ({MAIN: "api", MAIN + ":443": "another"}, "JMETER_ENVIRONMENT_ALIAS_AMBIGUOUS"),
    ({"https://private@api.invalid": "api"}, "JMETER_ENVIRONMENT_AUTHORITY_UNSUPPORTED"),
])
def test_invalid_aliases_reject_without_values(aliases: dict[str, str], code: str) -> None:
    rejection(plan(MAIN, SIDE), code, aliases)


@pytest.mark.parametrize("captured", [("api.invalid", "api.invalid"), ("private.invalid",), ()])
def test_no_ambiguous_or_unknown_host_override(captured: tuple[str, ...]) -> None:
    rejection(replace(plan(MAIN), jmeter_captured_hosts={"r0": captured}),
              "JMETER_ENVIRONMENT_HOST_UNSUPPORTED")


def test_historical_shape_ignores_environment_only_inputs() -> None:
    candidate = plan(MAIN)
    attached = replace(candidate, jmeter_captured_hosts={"r0": ("unknown.invalid",)})
    for mode in (False, True):
        generator = jmeter.JMeterGenerator(host_defaults=mode)
        assert generator.generate(attached) == generator.generate(candidate)
