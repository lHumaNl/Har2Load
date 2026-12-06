"""Synthetic structural checks only: no Groovy compilation or JMeter execution."""

import base64
import json
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from xml.sax.saxutils import escape

import pytest

from har2load import jmeter
from har2load import jmeter_business_runtime as placement
from har2load import jmeter_extensions as extensions
from har2load import jmeter_native_runtime as native
from har2load import jmeter_runtime as runtime
from har2load.domain import JSONValue
from har2load.generation_types import MAX_GENERATED_BYTES, RequestPlan
from har2load.runtime_types import RuntimePlan, RuntimeSlot, RuntimeTemplate
from tests.test_jmeter_business_runtime import _layout
from tests.test_jmeter_extensions import authored, helper
from tests.test_jmeter_runtime import config, correlation, plan, prop, resolve_path, variable


def _attach(candidate: RequestPlan) -> tuple[ET.Element, list[dict[str, JSONValue]]]:
    root, maps = jmeter._document(candidate, legacy_sampler_labels=False, include_query=False,
                                  argument_mode="raw")
    configs = native.pending_configs(candidate.runtime, MAX_GENERATED_BYTES)
    placement.attach_plan(root, candidate, configs, maps, native=True)
    jmeter._install_configs([n for n in root.iter() if n.tag.startswith("JSR223")], configs,
                            native.prepare_native(candidate.runtime, MAX_GENERATED_BYTES))
    return root, maps


@pytest.mark.parametrize("business", [False, True])
def test_sparse_producer_maps_and_native_consumer_with_no_processor(business: bool) -> None:
    candidate = correlation()
    tree, rows = _attach(_layout(candidate) if business else candidate)
    nodes = [node for node in tree.iter() if node.tag.startswith("JSR223")]
    assert len(nodes) == 3
    large = [n for n in nodes if prop(n, "parameters")]
    assert {(c["event"], (c["request"] or {}).get("id")) for c in map(config, large)} == {
        ("iteration_start", None), ("after_response", "r1")}
    small, = [n for n in nodes if not prop(n, "parameters")]
    assert small.tag == "JSR223PreProcessor" and "ERROR_token" in prop(small, "script")
    for row in rows:
        loc = row["locator"]
        node = resolve_path(tree, loc["component_path"], loc.get("request_exchange_id")
                            or (row["entity_id"] if row["kind"] == "request" else None))
        assert node.tag == loc["element_type"]
        if row["kind"] == "binding":
            assert node.tag == "HTTPSamplerProxy" and loc["request_exchange_id"] == "r2"
        if row["kind"] == "reset":
            assert loc["additional_request_exchange_ids"] == ["r1"]
    assert all(c["request"] in (None, {"id": "r1"}) for c in map(config, large))


def test_request_scoped_invalidation_runs_before_each_sampler_including_idle_ones() -> None:
    candidate = correlation()
    scoped = {**variable(), "id": "scoped", "name": "temporary", "reset": "before_request",
              "scope": "request", "initialize": {"event": "before_request", "exchange_id": "r2"}}
    model = replace(candidate.runtime, variables=(*candidate.runtime.variables, scoped))
    tree, rows = _attach(replace(candidate, runtime=model))
    reset = next(r["locator"] for r in rows if r["kind"] == "reset" and r["entity_id"] == "scoped")
    assert reset["additional_request_exchange_ids"] == ["r1", "r2"]
    cfg = config(resolve_path(tree, reset["component_path"], "r2"))
    assert [v["id"] for v in cfg["variables"]] == ["scoped"]
    assert cfg["extractors"] == [] and cfg["extensions"] is None
    assert native.SCRIPT.index("it.reset == name") < native.SCRIPT.index("it.initialize.event")


def test_only_consumed_derivatives_are_published_on_mark_and_success() -> None:
    model = deepcopy(plan().runtime)
    request, = model.requests
    slot = RuntimeSlot("query", "v1", "form")
    path = RuntimeTemplate(("/", replace(slot, encoding="path"), "?", slot))
    header = RuntimeTemplate((replace(slot, binding_id="h", encoding="header"),))
    request = replace(request, url=path, headers=(("X-Name", header),))
    plain = {**variable(), "id": "other", "name": "other"}
    request = replace(request, body=RuntimeTemplate((*request.body.parts,
                                                     RuntimeSlot("txt", "other", "text"))))
    model = replace(model, requests=(request,), variables=(*model.variables, plain))
    original = deepcopy(model)
    configs = native.prepare_native(model, MAX_GENERATED_BYTES)
    assert model == original and list(configs) == [("iteration_start", "")]
    program, = configs.values()
    first, second = json.loads(base64.b64decode(program.parameters))["variables"]
    assert first["native_fields"] == {e: "H2L_field_" + e + "_token"
                                      for e in ("json", "form", "header", "path")}
    assert first["header_bindings"] == ["h"]
    assert "native_fields" not in second and "header_bindings" not in second


def test_explicit_native_encoding_does_not_compute_an_unused_form_derivative() -> None:
    model = plan().runtime
    request, = model.requests
    slot = RuntimeSlot("query", "v1", "form")
    model = replace(model, requests=(replace(request, url=RuntimeTemplate(("/?q=", slot))),))
    configs = native.prepare_native(model, MAX_GENERATED_BYTES, plain_binding_ids=frozenset({
        "query"}))
    record, = json.loads(base64.b64decode(next(iter(configs.values())).parameters))["variables"]
    assert record["native_fields"] == {"json": "H2L_field_json_token"}
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        native.prepare_native(model, MAX_GENERATED_BYTES, plain_binding_ids=frozenset({"b1"}))


def test_producer_script_has_no_request_assembly_and_header_failure_is_local() -> None:
    script = native.SCRIPT
    for marker in ("assemble", "encodeSlot", "render(", "sampler.set", "setSuccessful",
                   "failed_url", "HeaderManager", "${"):
        assert marker not in script
    assert "publish(v, 'ERROR_' + v.name, false)" in script
    assert "publish(v, checked(value, v.value_type), true)" in script
    assert "encoding == 'json') return jsonScalar(value)" in script
    assert "value instanceof String ? JsonOutput.toJson((Object) value)" in script
    assert "java.net.URLEncoder.encode(text, 'UTF-8').replace('*', '%2A').replace('%7E', '~')" in (
        script)
    assert "encoding == 'path' ? encoded.replace('+', '%20')" in script
    header = script.split("if (encoding == 'header')", 1)[1].split("def encoded =", 1)[0]
    assert "log.warn('ERROR_BINDING_' + it)" in header
    assert "return 'ERROR_' + v.name" in header and "mark(" not in header
    assert "log.warn('ERROR_' + v.name)" in script


def test_external_request_scope_snapshots_all_keys_before_any_request_resets() -> None:
    scoped = {**variable({"kind": "external", "key": "token", "allow_empty": True}),
              "reset": "before_request", "scope": "request",
              "initialize": {"event": "before_request", "exchange_id": "r1"}}
    candidate = plan(scoped)
    tree, _ = _attach(candidate)
    initializer, = tree.iter("JSR223Sampler")
    pre, = tree.iter("JSR223PreProcessor")
    assert config(initializer)["variables"][0]["source"] == config(pre)["variables"][0]["source"]
    assert native.SCRIPT.index("initialInputs: initialSnapshot()") < native.SCRIPT.index(
        "def publish =")
    assert "if (!state.started) { event('session_start'); state.started = true }" in native.SCRIPT
    assert not list(tree.iter("JSR223PostProcessor"))


def test_helper_only_never_adds_idle_debug_initializer_or_local_processors() -> None:
    candidate = authored()
    request, = candidate.runtime.requests
    model = RuntimePlan((), (), (replace(request, body=None),), helpers=(helper(),))
    for c in (candidate, _layout(candidate)):
        tree, rows = _attach(replace(c, runtime=model))
        jsr = [node for node in tree.iter() if node.tag.startswith("JSR223")]
        assert len(jsr) == 1 and prop(jsr[0], "script") == extensions.SETUP_SCRIPT
        assert set(config(jsr[0])) == {"extensions"}
        assert not list(tree.iter("TestAction"))
        row, = [r for r in rows if r["kind"] == "helper_definition"]
        assert resolve_path(tree, row["locator"]["component_path"]) is jsr[0]


def test_authored_event_is_fused_after_lifecycle_and_opaque_source_is_only_in_setup() -> None:
    candidate = authored("emit('v1', '${literal}')")
    tree, _ = _attach(_layout(candidate))
    setup, = tree.iter("JSR223Sampler")
    assert config(setup)["extensions"]["blocks"][0]["source"] == candidate.runtime.blocks[0][
        "source"]
    local = next(n for n in tree.iter("JSR223PreProcessor") if config(n)["event"] ==
                 "before_request")
    cfg = config(local)
    assert cfg["variables"][0]["native_fields"] == {"json": "H2L_field_json_token"}
    assert "source" not in cfg["extensions"]["blocks"][0]
    assert not list(tree.iter("JSR223PostProcessor"))
    assert "event('before_request')\n    extensionRun()" in prop(local, "script")


@pytest.mark.parametrize("bad", ["${nested}", "bad,name", "v}", "__groovy(1)", "a\\b"])
def test_native_export_names_cannot_introduce_a_nested_expression(bad: str) -> None:
    model = plan({**variable(), "name": bad}).runtime
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        native.prepare_native(model, MAX_GENERATED_BYTES)


def test_legacy_script_bytes_and_native_budget_boundary() -> None:
    assert sha256(runtime.SCRIPT.encode()).hexdigest() == (
        "f8aecb732d7883dd2298104eff5c180ce694de39f7baf7e4d58be4d796197ede")
    model = correlation().runtime
    configs = native.prepare_native(model, MAX_GENERATED_BYTES)
    budget = sum(len(escape(p.script).encode()) + len(p.parameters) for p in configs.values())
    assert native.prepare_native(model, budget) == configs
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_OUTPUT_LIMIT$"):
        native.prepare_native(model, budget - 1)


def test_pending_keys_match_final_configs_without_serializing_any_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = authored("emit('v1', '${private}')").runtime
    expected = native.prepare_native(model, MAX_GENERATED_BYTES)
    budget = native._SETUP_BYTES + (len(expected) - 1) * native._SCRIPT_BYTES

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("A deferred payload was materialized before native fields were installed")

    monkeypatch.setattr(extensions, "configuration", forbidden)
    monkeypatch.setattr(runtime, "_variables", forbidden)
    monkeypatch.setattr(runtime, "_encode_configuration", forbidden)
    pending = native.pending_configs(model, budget)
    assert list(pending) == list(expected)
    assert len(set(pending.values())) == len(pending)
    assert all(t.isdecimal() for t in pending.values())
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_OUTPUT_LIMIT$"):
        native.pending_configs(model, budget - 1)


def test_pending_rejects_dangling_placement_and_has_no_placeholders_for_idle_events() -> None:
    model = correlation().runtime
    absent = replace(model, extractors=({**model.extractors[0], "exchange_id": "absent"},))
    with pytest.raises(runtime.RuntimeRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        native.pending_configs(absent, MAX_GENERATED_BYTES)
    request, _ = model.requests
    assert native.pending_configs(RuntimePlan((), (), (request,)), 0) == {}
