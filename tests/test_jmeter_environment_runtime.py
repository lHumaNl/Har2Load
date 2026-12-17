"""Verify runtime fields and address rewriting agree without an assembly processor."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load import jmeter
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_environment import tree, values
from tests.test_jmeter_runtime import assert_blocked, plan
from tests.test_jmeter_sources import external, text_plan


@pytest.mark.parametrize("kind", ["string", "integer"])
def test_external_input_is_not_interpolated_as_json_without_an_escaping_proof(kind):
    declaration = {**external("7", key="INPUT"), "value_type": kind}
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(plan(declaration))
    assert_blocked(build)


@pytest.mark.parametrize("with_header", [False, True])
def test_unrelated_binding_preserves_literal_windows_post(with_header: bool) -> None:
    original = plan(external("initial", key="INPUT"))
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
    assert b.findtext(".//stringProp[@name='Argument.value']") == "${INPUT}"
    assert b.findtext(".//boolProp[@name='HTTPArgument.always_encode']") == "true"
    if with_header:
        assert r"\\server\share" in values(root)


@pytest.mark.parametrize("mode", ["auto", "editable", "raw"])
def test_post_query_needing_url_encoding_never_leaks_into_body(mode: str) -> None:
    original = text_plan(external("initial"))
    model = original.runtime
    assert model is not None
    url = "https://example.invalid/submit?trace=old"
    content = "application/x-www-form-urlencoded"
    req = replace(original.requests[0], url=url, body=b"item=old&item=second",
                  headers=(("Content-Type", content),))
    relative = RuntimeTemplate((url.removesuffix("old"), RuntimeSlot("q", "v1", "form")))
    body = RuntimeTemplate(("item=", RuntimeSlot("f", "v1", "form"), "&item=second"))
    dynamic = replace(model.requests[0], url=relative, body=body,
                      headers=(("Content-Type", RuntimeTemplate((content,))),))
    builder = jmeter.JMeterGenerator(environment_aliases={}, argument_mode=mode)
    result = builder.generate(replace(original, requests=(req,),
                                      runtime=replace(model, requests=(dynamic,))))
    if mode == "raw":
        # A query encoder must not enable an unencoded dynamic form body.
        assert_blocked(result)
        return
    assert result.status == "generated", result.diagnostics
    root = ET.fromstring(result.files[jmeter.ARTIFACT])
    sampler, = root.iter("HTTPSamplerProxy")
    assert sampler.findtext("*[@name='HTTPSampler.path']") == (
        "/submit?trace=${__urlencode(${token})}")
    assert [(row.findtext("*[@name='Argument.name']"), row.findtext("*[@name='Argument.value']"))
            for row in sampler.findall(".//elementProp[@elementType='HTTPArgument']")] == [
        ("item", "${token}"), ("item", "second"),
    ]


@pytest.mark.parametrize("name", ["mainHost", "mainPortSuffix", "encoding", "protocol", "__time"])
def test_reserved_runtime_external_keys_and_export_names(name: str) -> None:
    for declaration in (external("x", key=name), {**external("x"), "name": name}):
        assert_blocked(jmeter.JMeterGenerator(environment_aliases={}).generate(
            text_plan(declaration)))


@pytest.mark.parametrize("area", ["authority", "partial_header", "captured_header"])
def test_unsupported_header_or_authority_does_not_publish_partial_native_tree(area: str) -> None:
    original = text_plan(external("initial"))
    model = original.runtime
    assert model is not None
    request, = model.requests
    slot = RuntimeSlot("b", "v1", "header")
    if area == "authority":
        request = replace(request, url=RuntimeTemplate(("https://example.invalid", slot, "/")))
    else:
        value = (("prefix", slot) if area == "partial_header" else ("${__time()}",))
        request = replace(request, headers=(*request.headers, ("X-Note", RuntimeTemplate(value))))
        native = replace(original.requests[0], headers=(*original.requests[0].headers,
                                                        ("X-Note", "recorded")))
        original = replace(original, requests=(native,))
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(replace(
        original, runtime=replace(model, requests=(request,))))
    assert_blocked(build)


def test_runtime_environment_has_only_explicit_binding_and_static_agent() -> None:
    original = text_plan(external("initial"))
    model = original.runtime
    assert model is not None
    native, = original.requests
    dynamic, = model.requests
    native = replace(native, headers=(*native.headers, ("User-Agent", "Synthetic Agent")))
    agent = ("User-Agent", RuntimeTemplate(("Synthetic Agent",)))
    dynamic = replace(dynamic, headers=(*dynamic.headers, agent))
    build = jmeter.JMeterGenerator(environment_aliases={}).generate(replace(
        original, requests=(native,), runtime=replace(model, requests=(dynamic,))))
    assert build.status == "generated", build.diagnostics
    root = ET.fromstring(build.files[jmeter.ARTIFACT])
    assert values(root) == ["text/plain", "${userAgent}"]
    assert root.findtext(".//HTTPSamplerProxy//*[@name='Argument.value']") == "${token}"
    assert not any(n.tag.startswith("JSR223") for n in root.iter())
