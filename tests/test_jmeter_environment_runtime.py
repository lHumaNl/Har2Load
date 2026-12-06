"""Verify runtime paths, headers, source ownership, and fail-closed boundaries in XML."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_business_runtime import _layout
from tests.test_jmeter_environment import panels, rejection, tree, values
from tests.test_jmeter_extensions import authored
from tests.test_jmeter_runtime import config, plan, prop
from tests.test_jmeter_sources import external


@pytest.mark.parametrize(("kind", "expected"), [
    ("string", '{"x":"${token}"}'), ("integer", '{"x":${token}}'),
])
def test_json_only_export_uses_declared_name_and_destination_quotes(kind, expected):
    declaration = {**external(key="INPUT"), "value_type": kind}
    root = tree(plan(declaration))
    node, = root.iter("HTTPSamplerProxy")
    assert node.findtext(".//stringProp[@name='Argument.value']") == expected
    producer, = root.iter("JSR223Sampler")
    var, = config(producer)["variables"]
    assert var["json_export"] == kind and "native_fields" not in var


def test_authored_business_plan_keeps_opaque_source_and_bindings_with_environment() -> None:
    source = "emit('v1', 'https://example.invalid/${opaque}')"
    original = _layout(authored(source))
    model = original.runtime
    assert model is not None
    request, = original.requests
    origin = "https://example.invalid"
    headers = (*request.headers, ("X-Token", origin), ("uSeR-AgEnT", "${captured}"),
               ("X-Literal", "recorded"), ("User-Agent", "static"))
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
                            "${protocol}://${mainHost}${mainPortSuffix}",
                            "${H2L_field_header_token}", "recorded", "${userAgent}"]
    assert panels(root)["UDV Base"] == {"encoding": "UTF-8", "userAgent": "static"}
    sampler, = root.iter("HTTPSamplerProxy")
    assert prop(sampler, "HTTPSampler.path") == "/escaped%2F?q=${H2L_field_form_token}"
    body = sampler.findtext(".//stringProp[@name='Argument.value']")
    assert body == '{"x":${H2L_field_json_token}}'
    assert sampler.findtext("boolProp[@name='HTTPSampler.postBodyRaw']") == "true"
    assert sampler.find("stringProp[@name='TestPlan.comments']") is None
    _, producer = root.iter("JSR223PreProcessor")
    assert config(producer)["request"] == {"id": request.id}
    assert not list(root.iter("JSR223PostProcessor"))
    assert config(next(root.iter("JSR223Sampler")))["extensions"]["blocks"][0]["source"] == source
    for script in root.iterfind(".//stringProp[@name='script']"):
        assert not any(s in (script.text or "") for s in ("sampler.set", "def assemble", "${"))


def test_unbound_runtime_header_with_expression_is_not_exposed_to_jmeter() -> None:
    original = plan()
    model = original.runtime
    assert model is not None
    request, = original.requests
    dynamic, = model.requests
    field = ("X-Note", "${__time()}")
    request = replace(request, headers=(*request.headers, field))
    dynamic = replace(dynamic, headers=(*dynamic.headers, (field[0], RuntimeTemplate((field[1],)))))
    rejection(replace(original, requests=(request,), runtime=replace(model, requests=(dynamic,))),
              "JMETER_ENVIRONMENT_HEADER_UNSUPPORTED")


@pytest.mark.parametrize("with_header", [False, True])
def test_unrelated_binding_preserves_literal_windows_post(with_header: bool) -> None:
    original = plan(external(key="INPUT"))
    model = original.runtime
    assert model is not None
    raw = rb'{"path":"C:\\Temp\\file"}'
    headers = (("Content-Type", "application/json"),)
    if with_header:
        headers += (("X-Path", r"\\server\share"),)
    post = replace(original.requests[0], headers=headers, body=raw)
    get = replace(post, id="r2", method="GET", url="https://example.invalid/list?q=x",
                  headers=(), body=None)
    base = replace(model.requests[0], body=RuntimeTemplate((raw.decode(),)),
                   headers=tuple((k, RuntimeTemplate((v,))) for k, v in headers))
    query = replace(base, id="r2", body=None, headers=(), url=RuntimeTemplate((
        get.url[:-1], RuntimeSlot("b", "v1", "form"))))
    group = replace(original.groups[0], exchange_ids=(post.id, get.id))
    root = tree(replace(original, groups=(group,), requests=(post, get),
                        runtime=replace(model, requests=(base, query))))
    a, b = root.iter("HTTPSamplerProxy")
    assert a.findtext(".//stringProp[@name='Argument.value']", "").encode() == raw
    assert b.findtext(".//stringProp[@name='Argument.value']") == "${token}"
    if with_header:
        assert r"\\server\share" in values(root)


@pytest.mark.parametrize("mode", ["auto", "editable", "raw"])
def test_post_url_and_form_use_separate_native_variables(mode: str) -> None:
    original = plan()
    model = original.runtime
    assert model is not None
    req, = original.requests
    url = "https://example.invalid/submit?trace=old"
    content = "application/x-www-form-urlencoded"
    req = replace(req, url=url, body=b"item=old&item=second", headers=(("Content-Type", content),))
    relative = RuntimeTemplate((url.removesuffix("old"), RuntimeSlot("q", "v1", "form")))
    body = RuntimeTemplate(("item=", RuntimeSlot("f", "v2", "form"), "&item=second"))
    dynamic = replace(model.requests[0], url=relative, body=body,
                      headers=(("Content-Type", RuntimeTemplate((content,))),))
    other = {**model.variables[0], "id": "v2", "name": "itemId"}
    model = replace(model, requests=(dynamic,), variables=(*model.variables, other))
    builder = jmeter.JMeterGenerator(environment_aliases={}, argument_mode=mode)
    result = builder.generate(replace(original, requests=(req,), runtime=model))
    assert result.status == "generated", result.diagnostics
    root = ET.fromstring(result.files[jmeter.ARTIFACT])
    node, = root.iter("HTTPSamplerProxy")
    assert prop(node, "HTTPSampler.path") == "/submit?trace=${H2L_field_form_token}"
    rows = [(prop(row, "Argument.name"), prop(row, "Argument.value"))
            for row in node.findall(".//elementProp[@elementType='HTTPArgument']")]
    producer, = root.iter("JSR223Sampler")
    url_var, body_var = config(producer)["variables"]
    assert url_var["native_fields"] == {"form": "H2L_field_form_token"}
    if mode == "raw":
        assert body_var["native_fields"] == {"form": "H2L_field_form_itemId"}
        assert rows == [("", "item=${H2L_field_form_itemId}&item=second")]
    else:
        assert "native_fields" not in body_var
        assert rows == [("item", "${itemId}"), ("item", "second")]
    assert not list(root.iter("JSR223PreProcessor")) and not list(root.iter("JSR223PostProcessor"))


@pytest.mark.parametrize("name", ["mainHost", "mainPortSuffix", "encoding", "protocol"])
def test_reserved_runtime_external_keys_and_export_names(name: str) -> None:
    for declaration in (external(None, key=name), {**external("x"), "name": name}):
        rejection(plan(declaration), "JMETER_ENVIRONMENT_NAME_COLLISION")


def test_native_helpers_do_not_shadow_inputs_functions_or_generated_service_names() -> None:
    collision = "JMETER_ENVIRONMENT_NAME_COLLISION"
    rejection(plan(external("test", key="H2L_field_json_token")), collision)
    rejection(plan({**external("test"), "name": "__time"}), "JMETER_NATIVE_NAME_RESERVED")
    rejection(plan({**external("test"), "name": "tenantHost"}), collision,
              {"https://example.invalid": "H2L_field_json_tenant"})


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
