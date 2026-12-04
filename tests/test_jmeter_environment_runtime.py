"""Verify runtime paths, headers, source ownership, and fail-closed boundaries in XML."""

from dataclasses import replace

import pytest

from har2load import jmeter_environment_runtime as environment
from har2load import jmeter_runtime
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_business_runtime import _layout
from tests.test_jmeter_environment import panels, rejection, tree, values
from tests.test_jmeter_extensions import authored
from tests.test_jmeter_runtime import config, plan, prop
from tests.test_jmeter_sources import external


def test_authored_business_plan_keeps_opaque_source_and_bindings_with_environment() -> None:
    source = "emit('v1', 'https://example.invalid/${opaque}')"
    original = _layout(authored(source))
    model = original.runtime
    assert model is not None
    request, = original.requests
    origin = "https://example.invalid"
    headers = (*request.headers, ("X-Token", origin), ("uSeR-AgEnT", "${captured}"),
               ("X-Literal", "${untrusted}"), ("User-Agent", "static"))
    request = replace(request, headers=headers)
    template = RuntimeTemplate(("/never-transport",))
    base, = model.requests
    templates = ((name, RuntimeTemplate((value,))) for name, value in headers)
    typed = tuple((name, RuntimeTemplate((RuntimeSlot("binding", "v1", "header"),))
                   if i == 2 else t) for i, (name, t) in enumerate(templates))
    url = replace(template, parts=(origin + "/escaped%2F?q=", RuntimeSlot("q", "v1", "form")))
    dynamic = replace(base, url=url, headers=typed)
    root = tree(replace(original, requests=(request,), runtime=replace(model, requests=(dynamic,)),
                        jmeter_captured_hosts={request.id: ("example.invalid",)},
                        jmeter_host_placement={request.id: ("hoST", 1)}))
    assert values(root) == ["application/json", "${mainHost}${mainPortSuffix}",
                            "${protocol}://${mainHost}${mainPortSuffix}", "", "", "${userAgent}"]
    assert panels(root)["UDV — Base"] == {"encoding": "UTF-8", "userAgent": "static"}
    sampler, = root.iter("HTTPSamplerProxy")
    assert prop(sampler, environment.ROWS) == "2:3,3:4"
    assert prop(sampler, "HTTPSampler.path") == jmeter_runtime.FAILED_URL
    initializer, preparer = root.iter("JSR223PreProcessor")
    assert prop(initializer, "script") == jmeter_runtime.SCRIPT
    assert prop(preparer, "script") == environment.SCRIPT
    assert prop(next(root.iter("JSR223PostProcessor")), "script") == jmeter_runtime.SCRIPT
    cfg = config(preparer)["request"]
    assert cfg["headers"][2] == ["uSeR-AgEnT", {"parts": [
        {"binding_id": "binding", "variable_id": "v1", "encoding": "header"}]}]
    assert cfg["url"]["parts"] == ["/escaped%2F?q=", {"binding_id": "q",
                                                      "variable_id": "v1", "encoding": "form"}]
    assert cfg["body"]["parts"][1]["encoding"] == "json"
    assert config(next(root.iter("JSR223Sampler")))["extensions"]["blocks"][0]["source"] == source
    script = prop(preparer, "script")
    assert "sampler.setProperty('HTTPSampler.path', path)" in script
    assert "setHeaderManager" not in script and "sampler.setPath(url)" not in script
    assert "${" not in script


@pytest.mark.parametrize("name", ["mainHost", "mainPortSuffix", "encoding", "protocol"])
def test_reserved_runtime_external_keys_and_export_names(name: str) -> None:
    for declaration in (external(None, key=name), {**external("x"), "name": name}):
        rejection(plan(declaration), "JMETER_ENVIRONMENT_NAME_COLLISION")


def test_dynamic_authority_and_partial_header_block_without_partial_tree() -> None:
    original = plan()
    model = original.runtime
    assert model is not None
    request, = model.requests
    slot = RuntimeSlot("b", "v1", "header")
    url = replace(request, url=RuntimeTemplate(("https://example.invalid", slot, "/")))
    rejection(replace(original, runtime=replace(model, requests=(url,))),
              "JMETER_ENVIRONMENT_AUTHORITY_UNSUPPORTED")
    header = replace(request, headers=(("Content-Type", RuntimeTemplate(("prefix", slot))),))
    rejection(replace(original, runtime=replace(model, requests=(header,))),
              "JMETER_ENVIRONMENT_HEADER_UNSUPPORTED")


@pytest.mark.parametrize("value,expected", [
    ("agent", "JMETER_ENVIRONMENT_NAME_COLLISION"),
    ("${private}", "JMETER_ENVIRONMENT_HEADER_UNSUPPORTED"),
    ("a\\b", "JMETER_ENVIRONMENT_HEADER_UNSUPPORTED"),
])
def test_static_runtime_agent_must_be_inert_and_not_shadow_external_input(
    value: str, expected: str,
) -> None:
    original = plan(external(key="userAgent"))
    model = original.runtime
    assert model is not None
    native, = original.requests
    dynamic, = model.requests
    native = replace(native, headers=(*native.headers, ("User-Agent", value)))
    agent = ("User-Agent", RuntimeTemplate((value,)))
    dynamic = replace(dynamic, headers=(*dynamic.headers, agent))
    rejection(replace(original, requests=(native,), runtime=replace(model, requests=(dynamic,))),
              expected)
