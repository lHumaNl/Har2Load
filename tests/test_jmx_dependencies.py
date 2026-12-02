"""Synthetic manual donor profiles. No JMeter, file dependencies or donor code executed."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast
from xml.sax.saxutils import escape

import pytest

from har2load.domain import Har2LoadError
from har2load.jmx_dependencies import analyze, portable_pair
from har2load.jmx_donor import Donor, read_donor

_TF = "0.0"
_HOST = {"authHost": "login.example.invalid"}


def _prop(name: str, text: str, kind: str = "stringProp") -> str:
    return f'<{kind} name="{name}">{escape(text)}</{kind}>'


def _pair(tag: str, props: str = "", children: str = "", attrs: str = "") -> str:
    return f"<{tag} {attrs}>{props}</{tag}><hashTree>{children}</hashTree>"


def _sampler(extra: str = "", headers: str = "", method: str = "GET", attrs: str = "") -> str:
    endpoint = {"domain": "${authHost}", "protocol": "https", "method": method, "path": "/login"}
    props = "".join(_prop("HTTPSampler." + key, value) for key, value in endpoint.items())
    return _pair("HTTPSamplerProxy", props + extra, headers,
                 'testname="Login" guiclass="HttpTestSampleGui" ' + attrs)


def _donor(path: Path, children: str, *, plan_props: str = "", outside: str = "") -> Donor:
    tf = _pair("TestFragmentController", "", children, 'testname="TF" enabled="false"')
    plan = _pair("TestPlan", plan_props, tf + outside, 'testname="Synthetic"')
    path.write_text(f"<jmeterTestPlan><hashTree>{plan}</hashTree></jmeterTestPlan>")
    return read_donor(path)


def _arguments(rows: str) -> str:
    return ('<elementProp name="HTTPsampler.Arguments" elementType="Arguments" '
            'guiclass="HTTPArgumentsPanel" testclass="Arguments" testname="User Defined Variables">'
            f'<collectionProp name="Arguments.arguments">{rows}</collectionProp></elementProp>')


def _row(kind: str, props: str, name: str = "") -> str:
    return f'<elementProp name="{name}" elementType="{kind}">{props}</elementProp>'


def _header(media: str, *, name: str = "Content-Type", attrs: str = "") -> str:
    row = _row("Header", _prop("Header.name", name) + _prop("Header.value", media))
    return _pair("HeaderManager", f'<collectionProp name="HeaderManager.headers">{row}'
                 '</collectionProp>', attrs=attrs)


def _udv() -> str:
    props = _prop("Argument.name", "authHost") + _prop("Argument.value", "PRIVATE_DONOR_VALUE")
    return ('<elementProp name="TestPlan.user_defined_variables" elementType="Arguments">'
            '<collectionProp name="Arguments.arguments">' + _row("Argument", props, "authHost")
            + '</collectionProp></elementProp>')


def _codes(donor: Donor) -> set[str]:
    return {item["code"] for item in cast(list[dict[str, str]], analyze(donor, _TF)["blockers"])}


def test_positive_tree_and_value_free_inventory(tmp_path: Path) -> None:
    args = _row("HTTPArgument", _prop("Argument.name", "state") + _prop("Argument.value", "${id}")
                + _prop("HTTPArgument.always_encode", "true", "boolProp"), "state")
    branch = _pair("GenericController", "", _sampler(_arguments(args)) +
                   _sampler(attrs='enabled="false"'), 'guiclass="LogicControllerGui"')
    donor = _donor(tmp_path / "donor.jmx", _pair("TransactionController", children=branch),
                   plan_props=_udv())
    report = analyze(donor, _TF)
    assert not report["blockers"] and report["required_variables"] == ["authHost", "id"]
    assert report["test_plan_udv_inputs"] == ["authHost"] and report["enable_selected_root"]
    assert report["copied_node_ids"] == [_TF, "0.0.0", "0.0.0.0", "0.0.0.0.0", "0.0.0.0.1"]
    assert "PRIVATE_DONOR_VALUE" not in json.dumps(report)
    root, tree = portable_pair(donor, _TF, {**_HOST, "id": "<&>"})
    assert root.get("enabled") == "true" and donor.nodes[_TF].element.get("enabled") == "false"
    assert [s.get("enabled") for s in tree.iter("HTTPSamplerProxy")] == [None, "false"]
    assert tree.findtext(".//stringProp[@name='Argument.value']") == "<&>"
    assert "PRIVATE_DONOR_VALUE" not in ET.tostring(tree, encoding="unicode")


@pytest.mark.parametrize("bindings", [{}, {**_HOST, "unused": "PRIVATE_VALUE"},
                                      {"authHost": "not/a/host"}, {"authHost": "${__time}"},
                                      {"authHost": "value\nx"}, {"authHost": "\\x"}])
def test_exact_bindings_and_final_field_grammar(tmp_path: Path, bindings: dict[str, str]) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler())
    with pytest.raises(Har2LoadError) as error:
        portable_pair(donor, _TF, bindings)
    assert error.value.exit_code == 3 and "PRIVATE" not in str(error.value)


@pytest.mark.parametrize("old,new", [
    ("HttpTestSampleGui", "OtherGui"), ("HTTPSamplerProxy ", 'HTTPSamplerProxy reference="x" '),
    ("HTTPSamplerProxy ", 'HTTPSamplerProxy testclass="unknown" '),
    ('name="HTTPSampler.domain"', 'name="HTTPSampler.domain" class="opaque"'),
    ("${authHost}", "${__time}"), ("${authHost}", "${outer${inner}}"),
    ("${authHost}", r"\${authHost}"), ("${authHost}", ""),
    ("HTTPSampler.domain", "alien.domain"), ("/login", "https://other.invalid/"),
    ("/login", "//other.invalid/"), ("<hashTree/>", "<hashTree class='other'/>"),
])
def test_rejects_nonportable_shape_and_expression(tmp_path: Path, old: str, new: str) -> None:
    fixture = _sampler().replace("<hashTree></hashTree>", "<hashTree/>")
    assert old in fixture
    donor = _donor(tmp_path / "donor.jmx", fixture.replace(old, new))
    assert _codes(donor)
    with pytest.raises(Har2LoadError):
        portable_pair(donor, _TF, _HOST)


@pytest.mark.parametrize("extra", [
    _prop("HTTPSampler.path", "/duplicate"), _prop("HTTPSampler.port", "65536"),
    _prop("HTTPSampler.follow_redirects", "true", "boolProp"),
    _prop("HTTPSampler.auto_redirects", "true", "boolProp"),
    _prop("HTTPSampler.image_parser", "true", "boolProp"),
    _prop("HTTPSampler.DO_MULTIPART_POST", "true", "boolProp"), _prop("HTTPSampler.FILE_NAME", "x"),
    _prop("HTTPSampler.implementation", "other.client"), _prop("HTTPSampler.proxyHost", "proxy"),
    _prop("HTTPSampler.use_keepalive", "true"), _arguments(_row("Plugin", "", "unexpected")),
    _arguments(_row("HTTPArgument", _prop("Argument.value", "orphan"))),
    _arguments(_row("HTTPArgument", _prop("Argument.name", "arg") + _prop("Secret.key", "x"))),
])
def test_http_options_fail_closed(tmp_path: Path, extra: str) -> None:
    assert _codes(_donor(tmp_path / "donor.jmx", _sampler(extra)))


@pytest.mark.parametrize("component,code", [
    ("ConfigTestElement", "JMX_DEFAULTS_DEPENDENCY"), ("JSR223PreProcessor", "JMX_OPAQUE_SCRIPT"),
    ("CSVDataSet", "JMX_FILE_DEPENDENCY"), ("CookieManager", "JMX_COOKIE_MANAGER"),
    ("AuthManager", "JMX_AUTH_MANAGER"), ("org.example.Plugin", "JMX_UNSUPPORTED_CLASS"),
    ("HeaderManager", "JMX_MANAGER_DEPENDENCY"), ("Arguments", "JMX_SCOPE_CONFLICT"),
])
def test_invoking_thread_scopes_are_never_silently_discarded(
    tmp_path: Path, component: str, code: str,
) -> None:
    caller = _pair("ThreadGroup", children=_pair(component) + _module("TF"))
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=caller)
    assert code in _codes(donor)
    assert analyze(donor, _TF)["module_links"] == [{"node_id": "0.1.1", "target_node_id": _TF}]


def _module(target: str) -> str:
    labels = ("Test Plan", "Synthetic", target)
    path = "".join(_prop(str(i), label) for i, label in enumerate(labels))
    return _pair("ModuleController", f'<collectionProp name="ModuleController.node_path">{path}'
                 '</collectionProp>')


def test_module_resolution_cycle_ambiguity_and_missing_without_following(tmp_path: Path) -> None:
    other = _pair("TestFragmentController", children=_module("TF"), attrs='testname="Other"')
    donor = _donor(tmp_path / "donor.jmx", _sampler() + _module("Other") + _module("missing"),
                   outside=other)
    assert {"JMX_MODULE_DEPENDENCY", "JMX_MODULE_UNRESOLVED", "JMX_MODULE_CYCLE"} <= _codes(donor)
    donor = _donor(tmp_path / "donor.jmx", _sampler() + _module("Other"), outside=other * 2)
    assert "JMX_MODULE_AMBIGUOUS" in _codes(donor)


def test_global_classpath_and_setup_scope(tmp_path: Path) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler(),
                   plan_props=_prop("TestPlan.user_define_classpath", "secret.jar"),
                   outside=_pair("SetupThreadGroup", children=_module("TF")))
    assert {"JMX_CLASSPATH_DEPENDENCY", "JMX_EXTERNAL_LIFECYCLE"} <= _codes(donor)
    assert "secret.jar" not in json.dumps(analyze(donor, _TF))


def _raw(body: str, media: str, *, method: str = "POST", encode: str = "false",
         name: str = "", copies: int = 1, header: str = "Content-Type") -> str:
    fields = (_prop("HTTPArgument.always_encode", encode, "boolProp")
              + _prop("Argument.value", body)
              + _prop("Argument.metadata", "="))
    props = _arguments(_row("HTTPArgument", fields, name) * copies)
    props += _prop("HTTPSampler.postBodyRaw", "true", "boolProp")
    return _sampler(props, _header(media, name=header), method=method)


@pytest.mark.parametrize("media,body", [
    ("application/json; charset=UTF-8", '{ "user":"synthetic", "msg":"<&>" }'),
    ("application/x-www-form-urlencoded", "user=a%2Bb&space=two+words&empty=&again=%2b"),
])
def test_raw_post_preserves_static_ascii_body(tmp_path: Path, media: str, body: str) -> None:
    donor = _donor(tmp_path / "donor.jmx", _raw(body, media))
    assert not _codes(donor)
    _, tree = portable_pair(donor, _TF, _HOST)
    reloaded = ET.fromstring(ET.tostring(tree))
    assert reloaded.findtext(".//stringProp[@name='Argument.value']", "").encode() == body.encode()
    assert reloaded.findtext(".//stringProp[@name='Header.value']") == media
    assert reloaded.findtext(".//boolProp[@name='HTTPArgument.always_encode']") == "false"


@pytest.mark.parametrize("sampler", [
    _raw("{}", "text/plain"), _raw("{}", "application/json", encode="true"),
    _raw("{}", "application/json", method="GET"), _raw("{}", "application/json", name="named"),
    _raw("{}", "application/json", copies=2), _raw("{}", "application/json", copies=0),
    _raw("{}", "application/json", header="other"), _raw("{bad}", "application/json"),
    _raw('{"id":"${user}"}', "application/json"), _raw(r'{"id":"\t"}', "application/json"),
    _raw("a=%zz", "application/x-www-form-urlencoded"), _raw("{}", "${media}"),
])
def test_raw_post_refuses_mixed_or_dynamic_encodings(tmp_path: Path, sampler: str) -> None:
    donor = _donor(tmp_path / "donor.jmx", sampler)
    assert _codes(donor)
    with pytest.raises(Har2LoadError):
        portable_pair(donor, _TF, {**_HOST, "media": "application/json"})


def test_nested_overlapping_header_managers_are_not_merged(tmp_path: Path) -> None:
    tree = _header("abc", name="X-Another") + _raw("{}", "application/json")
    assert "JMX_SCOPE_CONFLICT" in _codes(_donor(tmp_path / "donor.jmx", tree))


def test_materialization_is_bounded_even_for_repeated_small_variable(tmp_path: Path) -> None:
    prop = _prop("Argument.name", "x") + _prop("Argument.value", "${id}" * 100)
    donor = _donor(tmp_path / "donor.jmx", _sampler(_arguments(_row("HTTPArgument", prop))))
    assert not _codes(donor)
    with pytest.raises(Har2LoadError) as error:
        portable_pair(donor, _TF, {**_HOST, "id": "a" * 1000})
    assert error.value.code == "JMX_PORTABLE_LIMIT"
    assert "0.0.0 " in str(error.value)


_COOKIE = ('<collectionProp name="CookieManager.cookies"/>'
           + _prop("CookieManager.clearEachIteration", "true", "boolProp")
           + _prop("CookieManager.controlledByThreadGroup", "false", "boolProp")
           + _prop("CookieManager.policy", "standard")
           + _prop("CookieManager.implementation",
                   "org.apache.jmeter.protocol.http.control.HC4CookieHandler"))
_JAR = _pair("CookieManager", _COOKIE, attrs='testclass="CookieManager" guiclass="CookiePanel"')


def test_identical_empty_plan_jar_needs_pinned_explicit_mapping(tmp_path: Path) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=_JAR)
    assert not _codes(donor) and analyze(donor, _TF)["required_target_cookie_manager"] == "0.1"
    for wrong in (None, "0.0"):
        with pytest.raises(Har2LoadError, match="jar mapping"):
            portable_pair(donor, _TF, _HOST, target_cookie_manager=wrong)
    _, tree = portable_pair(donor, _TF, _HOST, target_cookie_manager="0.1")
    assert not list(tree.iter("CookieManager"))
    assert analyze(donor, _TF)["copied_node_ids"] == [_TF, "0.0.0"]


@pytest.mark.parametrize("jar", [
    _JAR + _JAR, _JAR.replace("standard", "other"), _JAR.replace(">false<", ">true<"),
    _JAR.replace(">true<", ">false<"), _JAR.replace("CookiePanel", "PluginGui"),
    _JAR.replace("<CookieManager ", '<CookieManager enabled="false" '),
    _JAR.replace('<collectionProp name="CookieManager.cookies"/>', ""),
    _JAR.replace('cookies"/>', 'cookies"><elementProp/></collectionProp>'),
    _JAR.replace("</CookieManager>", _prop("filename", "x") + "</CookieManager>"),
    _JAR.replace("HC4CookieHandler", "OtherHandler"), _pair("CookieManager", _COOKIE, _sampler()),
])
def test_inexact_or_ambiguous_plan_jar_blocks(tmp_path: Path, jar: str) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=jar)
    assert _codes(donor)
    with pytest.raises(Har2LoadError):
        portable_pair(donor, _TF, _HOST, target_cookie_manager="0.1")


def test_never_copy_selected_jar_or_accept_mapping_to_missing_jar(tmp_path: Path) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler() + _JAR)
    assert "JMX_COOKIE_MANAGER" in _codes(donor)
    donor = _donor(tmp_path / "donor.jmx", _sampler())
    with pytest.raises(Har2LoadError):
        portable_pair(donor, _TF, _HOST, target_cookie_manager="0.1")


def test_unrelated_local_dependencies_ignored_and_plan_listener_explicitly_omitted(
    tmp_path: Path,
) -> None:
    other = _pair("TestFragmentController", children=_sampler(headers=_header("text/plain")))
    unrelated = _pair("ThreadGroup", children=_pair("JSR223Sampler") + _pair("ConfigTestElement"))
    listener = _pair("ResultCollector", attrs='guiclass="ViewResultsFullVisualizer"')
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=other + unrelated + listener)
    report = analyze(donor, _TF)
    assert not report["blockers"] and report["omitted_output_listeners"] == ["0.3"]
    assert report["ignored_outside_context_ids"] == ["0.1", "0.1.0", "0.1.0.0",
                                                     "0.2", "0.2.0", "0.2.1"]


_CALLER_PROPS = (_prop("ThreadGroup.num_threads", "1")
                 + '<elementProp name="ThreadGroup.main_controller" elementType="LoopController" '
                 'guiclass="LoopControlPanel" testclass="LoopController" enabled="true">'
                 + _prop("LoopController.loops", "1", "intProp") + '</elementProp>')


def test_static_transitive_caller_chain_checked_but_not_copied(tmp_path: Path) -> None:
    wrapper = _pair("TestFragmentController", children=_module("TF"), attrs='testname="Wrap"')
    tg = _pair("ThreadGroup", _CALLER_PROPS, _module("Wrap"))
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=wrapper + tg)
    assert not _codes(donor)
    assert analyze(donor, _TF)["copied_node_ids"] == [_TF, "0.0.0"]
    bad = tg.replace("<ModuleController ", _pair("ConfigTestElement") + "<ModuleController ")
    assert "JMX_DEFAULTS_DEPENDENCY" in _codes(_donor(tmp_path / "donor.jmx", _sampler(),
                                                     outside=wrapper + bad))


@pytest.mark.parametrize("old,new", [
    ("LoopControlPanel", "OtherGUI"), ('elementType="LoopController"', 'elementType="Plugin"'),
    ('name="LoopController.loops"', 'name="Unknown"'), ("</elementProp>", "<p/></elementProp>"),
    ('name="ThreadGroup.num_threads"', 'reference="1" name="ThreadGroup.num_threads"'),
    ("</ModuleController>", "<bad/></ModuleController>"), ('name="2"', 'extra="a" name="2"'),
    ("name=\"2\">TF", "name=\"2\">Login"), ("name=\"2\">TF", "name=\"2\">"),
    ('<stringProp name="2">TF</stringProp>', ""),
])
def test_unclassified_incoming_loop_or_path_blocks(tmp_path: Path, old: str, new: str) -> None:
    tg = _pair("ThreadGroup", _CALLER_PROPS, _module("TF"))
    assert old in tg
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=tg.replace(old, new))
    assert _codes(donor)


def test_cycle_in_incoming_caller_even_without_outbound_link_in_selected_tf(tmp_path: Path) -> None:
    other = _pair("TestFragmentController", children=_module("TF") + _module("Other"),
                  attrs='testname="Other"')
    assert "JMX_MODULE_CYCLE" in _codes(_donor(tmp_path / "donor.jmx", _sampler(), outside=other))


def test_noncontroller_link_target_and_nonstandard_document_envelope_block(tmp_path: Path) -> None:
    path = tmp_path / "donor.jmx"
    target_sampler = _module("TF").replace("</collectionProp>", _prop("3", "Login")
                                           + "</collectionProp>")
    tg = _pair("ThreadGroup", _CALLER_PROPS, target_sampler)
    assert "JMX_MODULE_TARGET" in _codes(_donor(path, _sampler(), outside=tg))
    path.write_text(path.read_text().replace("<jmeterTestPlan>", '<jmeterTestPlan custom="x">'))
    assert "JMX_UNSUPPORTED_ENVELOPE" in _codes(read_donor(path))


def test_unknown_include_cannot_prove_absence_of_module_caller(tmp_path: Path) -> None:
    outer = _pair("ThreadGroup", children=_pair("IncludeController", _prop("filename", "private")))
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=outer)
    assert "JMX_UNRESOLVED_INCLUDE" in _codes(donor)
    assert "private" not in json.dumps(analyze(donor, _TF))


def test_ambiguous_global_jar_id_not_suggested(tmp_path: Path) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=_JAR * 2)
    assert _codes(donor)
    assert analyze(donor, _TF)["required_target_cookie_manager"] is None


def test_over_budget_donor_is_not_partially_accepted(tmp_path: Path) -> None:
    donor = _donor(tmp_path / "donor.jmx", _sampler(), outside=_pair("ThreadGroup") * 2048)
    report = analyze(donor, _TF)
    assert report["blockers"] == [{"code": "JMX_PORTABLE_LIMIT", "node_id": "0"}]
    assert report["copied_node_ids"] == []
