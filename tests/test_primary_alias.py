"""Primary service names in ordinary JMX and pinned historical review."""

from dataclasses import replace
from hashlib import sha256

import pytest

from har2load import jmeter, jmeter_environment
from har2load.generation_types import RequestPlan
from tests.test_jmeter_environment import CLEAR, MAIN, panels, plan, rejection, tree, values
from tests.test_jmeter_runtime import prop
from tests.test_jmeter_sources import external, text_plan

_ALIASES = {MAIN: "platform", CLEAR: "portal"}
_GROUPS = {"Network": ["platformHost", "platformProtocol", "portalHost"]}


def _mixed() -> RequestPlan:
    return plan(CLEAR + "/view?next=https%3A%2F%2Fapi.invalid%2Fok", MAIN, MAIN + ":443/x",
                headers=(("Referer", MAIN + "/home"),))


def test_primary_occurs_second_and_owns_defaults_headers_and_embedded_urls() -> None:
    root = tree(_mixed(), {CLEAR: "portal", "HTTPS://API.INVALID:443": "platform"}, _GROUPS)
    assert panels(root)["UDV Network"] == {
        "mainHost": "api.invalid", "mainProtocol": "https", "portalHost": "api.invalid"}
    defaults, = root.iter("ConfigTestElement")
    assert prop(defaults, "HTTPSampler.domain") == "${mainHost}"
    assert prop(defaults, "HTTPSampler.port") == "${mainPort}"
    assert prop(defaults, "HTTPSampler.protocol") == "${mainProtocol}"
    first, *_ = root.iter("HTTPSamplerProxy")
    assert prop(first, "HTTPSampler.domain") == "${portalHost}"
    address = "${mainProtocol}://${mainHost}${mainPortSuffix}"
    assert values(root) == [address + "/home"]
    assert first.findtext(".//stringProp[@name='Argument.value']") == address + "/ok"


def test_canonical_and_old_group_names_can_mix_without_mutating_the_config() -> None:
    groups = {"Network": ["mainHost", "platformPort", "protocol"]}
    aliases = {MAIN: "platform"}
    root = tree(plan(MAIN), aliases, groups)
    assert panels(root)["UDV Network"] == {
        "mainHost": "api.invalid", "mainPort": "443", "protocol": "https"}
    assert aliases == {MAIN: "platform"}
    assert groups == {"Network": ["mainHost", "platformPort", "protocol"]}


@pytest.mark.parametrize("name", ["mainHost", "mainPort", "mainPortSuffix", "mainProtocol"])
def test_custom_primary_cannot_hide_a_reserved_name(name: str) -> None:
    rejection(replace(_mixed(), jmeter_reserved_names=frozenset({name})),
              "JMETER_ENVIRONMENT_NAME_COLLISION", _ALIASES)


def test_previous_group_name_cannot_also_name_a_folded_variable() -> None:
    model = replace(_mixed(), jmeter_reserved_names=frozenset({"platformHost"}))
    generator = jmeter.JMeterGenerator(environment_aliases=_ALIASES, udv_groups=_GROUPS)
    result = generator.generate(model)
    assert not result.files and not result.source_map
    assert [d.code for d in result.diagnostics] == ["JMETER_ENVIRONMENT_NAME_COLLISION"]


def test_runtime_inputs_and_unrelated_literal_values_are_not_rewritten() -> None:
    model = text_plan(external("platformHost", key="INPUT"))
    root = tree(model, {"https://example.invalid": "platform"}, {"Address": ["platformHost"]})
    assert panels(root)["UDV Address"] == {"mainHost": "example.invalid"}
    assert panels(root)["UDV Inputs"] == {"INPUT": "platformHost"}


def test_legacy_review_reproduces_custom_primary_bytes() -> None:
    model = _mixed()
    root, maps = jmeter._document(model, legacy_sampler_labels=False, include_query=False,
                                  argument_mode="raw")
    jmeter_environment.lower(root, model, _ALIASES, _GROUPS, "auto", maps,
                             review_custom_primary_alias=True)
    jmeter._editable_tables(root, model, maps, "auto", reserve=0)
    assert jmeter_environment.rewrite_url_parameters(
        root, model, _ALIASES, review_custom_primary_alias=True) == 1
    # Generated from this synthetic fixture with the unmodified 0.27.0a1 serializer.
    assert sha256(jmeter._serialize(root)).hexdigest() == (
        "7dcb4fe407e5e5ed8f021ae1781bd223bfcccbbf99fd59fd8015088fee574ef7")
