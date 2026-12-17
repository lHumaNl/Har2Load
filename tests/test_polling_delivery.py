"""Synthetic asynchronous operations. No target execution or captured code."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from har2load.application import Application
from har2load.delivery_verify import verify_delivery
from har2load.domain import Har2LoadError
from har2load.exchange_review import review_exchanges
from har2load.saz_export import export_saz
from tests.test_delivery_verify import _capture, _entry
from tests.test_exchange_review_fields import _repin
from tests.test_full_exports import invoke

DONE = {"source": "response_json", "path": "$.state", "operator": "equals", "value": "ready"}
BAD = {"source": "response_json", "path": "$.state", "operator": "in",
       "value": ["failed", "cancelled"]}


def _case(tmp_path, capsys, states=(None, None, "ready"), *, width=1, codes=None, change=None):
    create = _entry(0)
    create["response"]["content"]["text"] = '{"id":"T123"}'
    entries = [create]
    for i, state in enumerate(states):
        for slot in range(width):
            entry = _entry(len(entries))
            entry["comment"] = "Wait"
            req = entry["request"]
            del req["postData"]
            req.update(method="GET", url=f"https://example.invalid/job{slot}?id=T123",
                       queryString=[{"name": "id", "value": "T123"}])
            if slot == width - 1:
                entry["response"]["content"]["text"] = json.dumps({"state": state})
                if codes:
                    entry["response"]["status"] = codes[i]
            entries.append(entry)
    end = len(entries) - 1
    entries.append(_entry(len(entries)))
    if change:
        change(entries)
    src, ws, path = _capture(tmp_path, entries), tmp_path / "ws", tmp_path / "draft"
    Application().import_capture(src, ws)
    invoke(capsys, "author", "init", "--workspace", ws, "--revision", 1, "--output", path)
    loop = {"name": "WaitForTask", "counter": "pollCount", "start": 1, "end": end,
            "delay_ms": 2000, "requests_per_attempt": width, "until": DONE, "fail_when": BAD}
    doc = json.loads(path.read_bytes())
    doc.update(author="engineer", rationale="Wait for a single task",
               evidence=[{"exchange": 0, "location": "/response/content"}],
               layout={"uc_id": "UC1", "name": "Export", "auth": [],
                       "steps": [{"name": "Create", "end": 0}, {"name": "Wait", "end": end},
                                 {"name": "Result", "end": end + 1}],
                       "polling_loops": [loop]},
               variables=[{"name": "taskId", "from": {"exchange": 0, "json_path": "$.id"},
                           "to": [{"exchange": list(range(1, end + 1)), "area": "request_query",
                                   "index": 0, "url_encoding": "unreserved_v1"}]}])
    return src, ws, path, doc, loop


def _build(tmp_path, capsys, case):
    src, ws, path, doc, _ = case
    path.write_text(json.dumps(doc))
    out, preview = tmp_path / "proposal", tmp_path / "preview"
    args = (path, "--workspace", ws)
    check = invoke(capsys, "author", "check", *args, "--report", preview)["data"]
    expected = len(doc["layout"]["polling_loops"])
    assert check["jmeter_preview"] == "generated" and check["polling_loop_count"] == expected
    invoke(capsys, "author", "prepare", *args, "--plan-sha256", check["plan_sha256"],
           "--output", out)
    app = Application()
    for change in check["changes"]:
        app.changes_apply(ws, out / change["file"])
    bundle, saz, verified = tmp_path / "bundle", tmp_path / "copy.saz", tmp_path / "verified"
    result = app.generate(ws, targets=("jmeter",), output=bundle)
    assert result["data"]["generation_status"] == "generated"
    export_saz(src, saz)
    verify_delivery(app, ws, bundle, saz, revision=check["proposed_revision"], output=verified)
    data = json.loads(verified.read_bytes())
    assert data["polling_checks"] == json.loads(preview.read_bytes())["polling_checks"]
    assert data["polling_loop_count"] == expected
    return ET.parse(bundle / "jmeter/scenario.jmx"), data


def _prop(node, name):
    return node.findtext(f"*[@name='{name}']")


@pytest.mark.parametrize("width", [1, 2, 3])
def test_native_poll_and_full_logical_map(tmp_path, capsys, width):
    case = _case(tmp_path, capsys, width=width)
    case[-1]["assert_outcome"] = True
    root, data = _build(tmp_path, capsys, case)
    assert len(root.findall(".//HTTPSamplerProxy")) == width + 2
    assert data["comment_count"] == 3 * width + 2
    assert data["audit"]["counts"]["equal"] == 3 * width
    assert data["xml_counts"]["JSR223"] == 0
    assert data["polling_checks"][0]["states"] == ["pending", "pending", "complete"]
    assert [r["polling_loop"]["ordinal"] for r in data["rows"][1:-1]] == [
        n for n in range(1, 4) for _ in range(width)]
    assert [r["polling_loop"]["request_slot"] for r in data["rows"][1:-1]] == [
        n for _ in range(3) for n in range(1, width + 1)]
    loop, = root.findall(".//WhileController")
    assert loop.get("testname") == "WC_WaitForTask"
    condition = _prop(loop, "WhileController.condition")
    assert "WaitForTaskState" in condition and "JMeterThread.last_sample_ok" in condition
    assert not root.findall(".//CounterConfig")
    for row in data["rows"][1:-1]:
        assert row["polling_loop"]["index_variable"] == "__jm__WC_WaitForTask__idx"
        assert "counter" not in row["polling_loop"]
    args, = root.findall(".//Arguments[@testname='UDV Inputs']")
    values = {a.get("name"): _prop(a, "Argument.value") for a in args.findall(
        "collectionProp/elementProp")}
    assert values == {"WaitForTaskDelayMs": "2000", "WaitForTaskMaxAttempts": "30"}
    timer, = root.findall(".//ConstantTimer")
    assert _prop(timer, "ConstantTimer.delay") == "${WaitForTaskDelayMs}"
    assertion, = root.findall(".//ResponseAssertion")
    assert _prop(assertion, "Assertion.assume_success") == "false"
    assert _prop(assertion, "Scope.variable") == "WaitForTaskState"
    assert _prop(assertion, "Assertion.scope") == "variable"
    pattern = assertion.findtext("collectionProp[@name='Asserion.test_strings']/stringProp")
    assert "pending" in pattern and "complete" in pattern and "timeout" not in pattern
    assert len(root.findall(".//IfController")) == width - 1
    loop_tree, = [t[i + 1] for t in root.iter("hashTree") for i, n in enumerate(t) if n is loop]
    assert [n.tag for n in loop_tree[::2]] == [
        "HTTPSamplerProxy", *(["IfController"] * (width - 1))]
    assert loop_tree[1].find("ConstantTimer") is not None
    for i in range(2, len(loop_tree), 2):
        guard = loop_tree[i]
        assert _prop(guard, "IfController.useExpression") == "true"
        assert _prop(guard, "IfController.condition") == "${JMeterThread.last_sample_ok}"
        assert [n.tag for n in loop_tree[i + 1][::2]] == ["HTTPSamplerProxy"]
    decision = loop_tree[1] if width == 1 else loop_tree[-1][1]
    assert [n.tag for n in decision[-8::2]] == ["JMESPathExtractor"] * 3 + ["ResponseAssertion"]
    assert [_prop(n, "JMESExtractor.referenceName") for n in decision[-8:-2:2]] == [
        "WaitForTaskDone", "WaitForTaskFailed", "WaitForTaskState"]
    state = decision[-4]
    assert _prop(state, "Sample.scope") == "variable"
    assert _prop(state, "Scope.variable") == "__jm__WC_WaitForTask__idx"
    assert _prop(state, "JMESExtractor.jmesPathExpr") == (
        "'${WaitForTaskFailed}' == 'true' && 'failed' || "
        "'${WaitForTaskFailed}' != 'false' && 'invalid' || "
        "'${WaitForTaskDone}' == 'true' && 'complete' || "
        "'${WaitForTaskDone}' != 'false' && 'invalid' || "
        "@ < `${__intSum(${WaitForTaskMaxAttempts},-1)}` && 'pending' || 'timeout'")
    assert condition == ("${__jexl3(${JMeterThread.last_sample_ok} && "
                         "${__jm__WC_WaitForTask__idx} < ${WaitForTaskMaxAttempts} && "
                         "(${__jm__WC_WaitForTask__idx} == 0 || "
                         "vars.get('WaitForTaskState') == 'pending'))}")
    jmx = (tmp_path / "bundle/jmeter/scenario.jmx").read_text()
    assert all(s not in jmx for s in ("__groovy", "__regexFunction", "__javaScript", "T123",
                                      "pollCount", "Reset WaitForTask"))
    assert jmx.count("${taskId}") == width
    assert "${WaitForTaskMaxAttempts}" in jmx
    assert not root.findall(".//UserParameters")


@pytest.mark.parametrize("states,limit,expected", [
    (["ready"], 1, "complete"), ([None, "ready"], 2, "complete"),
    ([None, None], 2, "timeout"), ([None, "failed"], 30, "failed"),
])
def test_terminal_precedence(tmp_path, capsys, states, limit, expected):
    case = _case(tmp_path, capsys, states)
    case[-1]["max_attempts"] = limit
    case[-1]["until"] = {**DONE, "operator": "in", "value": ["ready", "failed"]}
    _, data = _build(tmp_path, capsys, case)
    assert data["polling_checks"][0]["states"][-1] == expected


@pytest.mark.parametrize("codes,expected", [([202, 200], "complete"), ([202, 503], "http_error")])
def test_http_polling_without_json(tmp_path, capsys, codes, expected):
    case = _case(tmp_path, capsys, ("busy", "busy"), codes=codes)
    loop = case[-1]
    loop.pop("fail_when")
    loop["until"] = {"source": "response_code", "operator": "equals", "value": 200}
    root, data = _build(tmp_path, capsys, case)
    assert data["polling_checks"][0]["states"] == ["pending", expected]
    assert _prop(root.find(".//RegexExtractor"), "RegexExtractor.useHeaders") == "code"


def test_discovery_to_structure_and_issues(tmp_path, capsys):
    case = _case(tmp_path, capsys)
    _, ws, _, doc, _ = case
    proposals = tmp_path / "candidates"
    summary = invoke(capsys, "suggest", "polling", "--workspace", ws, "--revision", 1,
                     "--index", 1, "--output", proposals)
    assert summary["data"]["candidate_count"] == 1 and "ready" not in json.dumps(summary)
    proposal = json.loads(proposals.read_bytes())["candidates"][0]["hypothesis"]
    assert proposal["until"] == DONE and proposal["delay_ms"] == 995
    doc["layout"]["polling_loops"] = [proposal]
    root, _ = _build(tmp_path, capsys, case)
    assert not root.findall(".//CounterConfig")
    view = tmp_path / "structure"
    structure = invoke(capsys, "jmx", "structure", tmp_path / "bundle/jmeter/scenario.jmx",
                       "--output", view)["data"]
    assert structure["counts"]["possible_unresolved"] == 0
    assert structure["xml_counts"]["WhileController"] == 1
    assert structure["xml_counts"]["ConstantTimer"] == 1
    tree = json.loads(view.read_bytes())
    assert any(r["name"] == "poll1Status" and r["kind"] == "poll" for r in tree["references"])
    assert structure["counts"]["unrecognized_expressions"] == 0
    assert structure["xml_counts"]["ResponseAssertion"] == 0
    assert structure["xml_counts"]["JMESPathExtractor"] == 0
    assert structure["xml_counts"]["JSONPostProcessor"] == 2
    status = root.findall(".//JSONPostProcessor")[-1]
    assert _prop(status, "JSONPostProcessor.referenceNames") == "poll1Status"
    assert _prop(status, "JSONPostProcessor.defaultValues") == "ERROR_poll1Status"
    assert _prop(status, "JSONPostProcessor.jsonPathExprs") == "$.state"
    condition = _prop(root.find(".//WhileController"), "WhileController.condition")
    assert condition == ("${__jexl3(${JMeterThread.last_sample_ok} && "
                         "${__jm__WC_poll1__idx} < ${poll1MaxAttempts} && "
                         "(${__jm__WC_poll1__idx} == 0 || vars.get('poll1Status') != 'ready'))}")
    assert not root.findall(".//UserParameters")
    latest = Application().summary(ws)["scenario_revision"]
    issues = invoke(capsys, "review", "issues", "--workspace", ws, "--revision", latest,
                    "--bundle", tmp_path / "bundle")["data"]
    assert issues["counts"]["polling_timeout"] == 0


def test_multiple_independent_loops_and_text_condition(tmp_path, capsys):
    case = _case(tmp_path, capsys, (None, "ready", "another", "busy", "done."))
    _, ws, _, doc, loop = case
    loop["end"] = 2
    doc["layout"]["polling_loops"].append({
        "name": "Second", "start": 4, "end": 5, "delay_ms": 400, "max_attempts": 2,
        "until": {"source": "response_text", "operator": "contains", "value": "done."}})
    root, data = _build(tmp_path, capsys, case)
    assert len(root.findall(".//WhileController")) == 2
    assert not root.findall(".//UserParameters") and not root.findall(".//CounterConfig")
    first, second = [_prop(n, "WhileController.condition") for n in root.iter("WhileController")]
    assert "vars.get('WaitForTaskFailed') == 'false'" in first
    assert "vars.get('WaitForTaskDone') == 'false'" in first
    assert "vars.get('SecondDone') == 'false'" in second and "WaitForTask" not in second
    assert len(root.findall(".//Arguments[@testname='UDV Inputs']")) == 1
    settings = root.find(".//Arguments[@testname='UDV Inputs']")
    assert {a.get("name"): _prop(a, "Argument.value") for a in settings.findall(
        "collectionProp/elementProp")} == {"WaitForTaskDelayMs": "2000",
                                          "WaitForTaskMaxAttempts": "30",
                                          "SecondDelayMs": "400", "SecondMaxAttempts": "2"}
    assert [_prop(n, "ConstantTimer.delay") for n in root.iter("ConstantTimer")] == [
        "${WaitForTaskDelayMs}", "${SecondDelayMs}"]
    assert not root.findall(".//ResponseAssertion")
    assert _prop(root.find(".//RegexExtractor"), "RegexExtractor.regex") == r"done\."
    assert [r["states"] for r in data["polling_checks"]] == [["pending", "complete"]] * 2
    assert len(root.findall(".//HTTPSamplerProxy")) == 5
    assert data["audit"]["counts"]["equal"] == 5
    assert Application().summary(ws)["scenario_revision"] == 3


@pytest.mark.parametrize("outcome", ["failed", "timeout"])
def test_unsuccessful_terminal_is_a_finding(tmp_path, capsys, outcome):
    case = _case(tmp_path, capsys, (None, None if outcome == "timeout" else "failed"))
    case[-1]["max_attempts"] = 2
    _, data = _build(tmp_path, capsys, case)
    assert "POLLING_NOT_COMPLETED" in data["warnings"]
    issues = invoke(capsys, "review", "issues", "--workspace", case[1], "--revision", 3)["data"]
    assert [(r["kind"], r["import_index"]) for r in issues["rows"]] == [("polling_" + outcome, 2)]


@pytest.mark.parametrize("update", [
    {"allowed_http_codes": ["2xx", 404]}, {"allowed_http_codes": ["2xx", "4xx"]},
    {"allowed_http_codes": []}, {"allowed_http_codes": ["2xx", 500]},
    {"allowed_http_codes": ["2xx", 404, 404]}, {"allowed_http_codes": ["2xx", True]},
    {"allowed_http_codes": [404, 200]}, {"allowed_http_codes": [200, 200]},
    {"allowed_http_codes": [200, 500]}, {"allowed_http_codes": [True, 404]},
    {"assert_outcome": 1},
    {"start": 0}, {"start": True}, {"name": "bad value"}, {"counter": "taskId"},
    {"max_attempts": 0}, {"max_attempts": False}, {"max_attempts": 2},
    {"delay_ms": 0}, {"delay_ms": -1}, {"delay_ms": "2000"},
    {"requests_per_attempt": 2}, {"requests_per_attempt": 0}, {"extra": True},
    {"until": {"source": "groovy"}}, {"until": {**DONE, "value": "missing"}},
    {"end": 99}, {"counter": "WaitForTaskState"},
])
def test_invalid_plans_fail_without_publication(tmp_path, capsys, update):
    _, ws, path, doc, loop = _case(tmp_path, capsys)
    loop.update(update)
    path.write_text(json.dumps(doc))
    out = tmp_path / "proposal"
    invoke(capsys, "author", "prepare", path, "--workspace", ws, "--plan-sha256",
           hashlib.sha256(path.read_bytes()).hexdigest(), "--output", out, code=3)
    assert not out.exists() and Application().summary(ws)["scenario_revision"] == 1


def test_template_drift_blocks_generation(tmp_path, capsys):
    def alter(entries):
        entries[2]["request"]["url"] = "https://example.invalid/other?id=T123"
    _, ws, path, doc, _ = _case(tmp_path, capsys, change=alter)
    path.write_text(json.dumps(doc))
    check = invoke(capsys, "author", "check", path, "--workspace", ws)["data"]
    assert "JMETER_POLLING_TEMPLATE_MISMATCH" in check["diagnostic_codes"]


@pytest.mark.parametrize("approved", [[404, 200], ["2xx", 404], ["2xx", "4xx"],
                                      ["2xx", 409, 404]])
def test_approved_intermediate_http_status(tmp_path, capsys, approved):
    codes = [409 if 409 in approved else 404, 404, 200]
    case = _case(tmp_path, capsys, codes=codes)
    _, ws, _, _, loop = case
    candidates = tmp_path / "candidates"
    invoke(capsys, "suggest", "polling", "--workspace", ws, "--revision", 1,
           "--output", candidates)
    suggestion, = json.loads(candidates.read_bytes())["candidates"]
    assert suggestion["decision_http_codes"] == codes
    assert "confirm_http_codes" in suggestion["uncertainty"]
    assert "allowed_http_codes" not in suggestion["hypothesis"]
    assert "fail_when" not in suggestion["hypothesis"]
    loop.pop("fail_when")
    loop["allowed_http_codes"] = approved
    root, data = _build(tmp_path, capsys, case)
    assert data["polling_checks"][0]["states"] == ["pending", "pending", "complete"]
    assertion, = root.findall(".//ResponseAssertion")
    assert _prop(assertion, "Assertion.assume_success") == "true"
    assert _prop(assertion, "Assertion.test_field") == "Assertion.response_code"
    assert _prop(assertion, "Assertion.test_type") == "34"  # Contains + Or
    assert _prop(assertion, "Assertion.scope") in (None, "parent")
    patterns = [p.text for p in assertion.findall(
        "collectionProp[@name='Asserion.test_strings']/stringProp")]
    assert len(patterns) == len(approved)
    if approved == [404, 200]:
        assert patterns == ["404", "200"]
    for code in (200, 201, 202, 204, 299, 302, 403, 404, 409, 500):
        expected = code in approved or f"{code // 100}xx" in approved
        assert any(re.search(p, str(code)) for p in patterns) == expected
    issues = invoke(capsys, "review", "issues", "--workspace", ws, "--revision", 3)["data"]
    assert issues["counts"]["http_error"] == 0


def test_unconfirmed_404_stops_instead_of_masking_it(tmp_path, capsys):
    case = _case(tmp_path, capsys, (None, "ready"), codes=[404, 200])
    case[-1].pop("fail_when")
    case[2].write_text(json.dumps(case[3]))
    result = invoke(capsys, "author", "check", case[2], "--workspace", case[1], code=3)
    assert result["diagnostics"][0]["code"] == "POLLING_EVIDENCE"


def test_http_exception_is_local_and_precedes_explicit_outcome(tmp_path, capsys):
    case = _case(tmp_path, capsys, (None, "ready"), codes=[404, 200], width=2)
    case[-1].update(allowed_http_codes=["2xx", 404], assert_outcome=True)
    root, _ = _build(tmp_path, capsys, case)
    decisions = [n for n in root.iter("hashTree") if n.find("ResponseAssertion") is not None]
    decision, = decisions
    assert decision.find("ConstantTimer") is None
    assert [_prop(n, "Assertion.assume_success") for n in decision.findall("ResponseAssertion")
            ] == ["true", "false"]
    assert _prop(decision[-4], "Assertion.test_field") == "Assertion.response_code"
    assert _prop(decision[-2], "Scope.variable") == "WaitForTaskState"


def test_authored_http_override_cannot_hide_500(tmp_path, capsys):
    case = _case(tmp_path, capsys, (None, "ready"), codes=[404, 500])
    case[-1].update(allowed_http_codes=["2xx", "4xx"])
    _, data = _build(tmp_path, capsys, case)
    assert data["polling_checks"][0]["states"] == ["pending", "http_error"]
    issues = invoke(capsys, "review", "issues", "--workspace", case[1], "--revision", 3)["data"]
    assert [(r["kind"], r["import_index"]) for r in issues["rows"]] == [
        ("polling_http_error", 2), ("http_error", 2)]


@pytest.mark.parametrize("name,ref", [("Export", "exportStatus"), ("Import", "importStatus"),
                                      ("WaitForTask", "waitForTaskStatus")])
def test_plain_status_reference_and_error_marker(tmp_path, capsys, name, ref):
    case = _case(tmp_path, capsys)
    case[-1].pop("fail_when")
    case[-1]["name"] = name
    root, _ = _build(tmp_path, capsys, case)
    status = root.findall(".//JSONPostProcessor")[-1]
    assert status.get("testname") == ref + " <<< JSON Extractor"
    assert _prop(status, "JSONPostProcessor.referenceNames") == ref
    assert _prop(status, "JSONPostProcessor.defaultValues") == "ERROR_" + ref
    condition = _prop(root.find(".//WhileController"), "WhileController.condition")
    assert f"vars.get('{ref}') != 'ready'" in condition
    assert "${" + name + "MaxAttempts}" in condition
    assert "_NO_MATCH_" not in ET.tostring(root.getroot(), encoding="unicode")


@pytest.mark.parametrize("collision", ["variable", "marker"])
def test_plain_status_never_shadows_a_binding_or_matches_its_error(tmp_path, capsys, collision):
    terminal = "ready" if collision == "variable" else "ERROR_exportStatus"
    case = _case(tmp_path, capsys, (None, terminal))
    case[-1].pop("fail_when")
    case[-1].update(name="Export", until={**DONE, "value": terminal})
    if collision == "variable":
        case[3]["variables"][0]["name"] = "exportStatus"
    root, _ = _build(tmp_path, capsys, case)
    assert len(root.findall(".//JSONPostProcessor")) == 1
    assert "vars.get('ExportDone')" in _prop(root.find(".//WhileController"),
                                             "WhileController.condition")


@pytest.mark.parametrize("version", ["0.30.0a1", "0.30.0a2", "0.30.0a3"])
@pytest.mark.parametrize("counter", ["pollCount", "WaitForTaskStatus", "WaitForTaskLimit"])
def test_original_asserted_renderer_only_for_historical_review(tmp_path, capsys, monkeypatch,
                                                              counter, version):
    from har2load.jmeter import ARTIFACT, JMeterGenerator

    case = _case(tmp_path, capsys)
    case[-1].pop("fail_when")
    case[-1]["counter"] = counter
    current, _ = _build(tmp_path, capsys, case)
    assert not current.findall(".//ResponseAssertion")
    assert not current.findall(".//CounterConfig")
    app, ws = Application(), case[1]
    legacy = tmp_path / "old"
    original = JMeterGenerator.generate
    with monkeypatch.context() as m:
        m.setattr(JMeterGenerator, "generate", lambda self, plan: original(
            self, replace(plan, review_poll_version=version)))
        app.generate(ws, targets=("jmeter",), output=legacy)
    root = ET.parse(legacy / ARTIFACT).getroot()
    assert len(root.findall(".//ResponseAssertion")) == (version == "0.30.0a1")
    assert len(root.findall(".//UserParameters")) == len(root.findall(".//CounterConfig")) == (
        version != "0.30.0a3")
    if version == "0.30.0a3" and counter == "pollCount":
        old = root.findall(".//JSONPostProcessor")[-1]
        assert _prop(old, "JSONPostProcessor.referenceNames") == "WaitForTaskStatus"
        assert _prop(old, "JSONPostProcessor.defaultValues") == "_NO_MATCH_"
    _repin(legacy, root, version)
    assert review_exchanges(app, ws, legacy, source=None, selection=None, offset=0,
                            limit=10, review_pin=None)["status"] == "ok"
    _repin(tmp_path / "bundle", current.getroot(), version)
    with pytest.raises(Har2LoadError):
        review_exchanges(app, ws, tmp_path / "bundle", source=None, selection=None,
                         offset=0, limit=10, review_pin=None)


@pytest.mark.parametrize("token", [True, 123, "true", "null", "42", "not.ready"])
def test_typed_or_unsafe_token_does_not_use_plain_status(tmp_path, capsys, token):
    case = _case(tmp_path, capsys, (None, token))
    case[-1].pop("fail_when")
    case[-1]["until"] = {**DONE, "value": token}
    root, _ = _build(tmp_path, capsys, case)
    assert root.findall(".//JMESPathExtractor")
    assert not root.findall(".//ResponseAssertion")


@pytest.mark.parametrize("kind", ["aborted", "earlier_slot", "anchor"])
def test_unusable_attempts_are_not_candidates_for_success(tmp_path, capsys, kind):
    def alter(entries):
        if kind == "aborted":
            entries[6]["response"]["_wasAborted"] = True
        else:
            entries[0 if kind == "anchor" else 3]["response"]["status"] = 503
    _, ws, path, doc, _ = _case(tmp_path, capsys, width=2, change=alter)
    path.write_text(json.dumps(doc))
    invoke(capsys, "author", "check", path, "--workspace", ws, code=3)
    out = tmp_path / "candidates"
    invoke(capsys, "suggest", "polling", "--workspace", ws, "--revision", 1, "--output", out)
    row, = json.loads(out.read_bytes())["candidates"]
    assert row["hypothesis"]["until"] is None


def test_mixed_failure_wins_over_unreadable_success(tmp_path, capsys):
    def alter(entries):
        entries[3]["response"]["content"]["text"] = "Broken"
    case = _case(tmp_path, capsys, change=alter)
    case[-1]["fail_when"] = {"source": "response_text", "operator": "contains", "value": "Broken"}
    root, data = _build(tmp_path, capsys, case)
    assert data["polling_checks"][0]["outcome"] == "failed"
    assert "vars.get('WaitForTaskFailed')" in _prop(
        root.find(".//WhileController"), "WhileController.condition")


@pytest.mark.parametrize("code", [False, True])
def test_empty_text_is_a_valid_negative_match(tmp_path, capsys, code):
    def alter(entries):
        entries[1]["response"]["content"]["text"] = ""
        entries[2]["response"]["content"]["text"] = "done"
    case = _case(tmp_path, capsys, (None, None), codes=[202, 200], change=alter)
    case[-1]["until"] = ({"source": "response_code", "operator": "equals", "value": 200} if code
                         else {"source": "response_text", "operator": "contains", "value": "done"})
    case[-1]["fail_when"] = {"source": "response_text", "operator": "contains", "value": "error"}
    root, data = _build(tmp_path, capsys, case)
    assert data["polling_checks"][0]["states"] == ["pending", "complete"]
    assert all(_prop(n, "RegexExtractor.default") == "false" for n in root.iter("RegexExtractor"))


def test_missing_correlation_requires_review_without_guessing_bindings(tmp_path, capsys):
    case = _case(tmp_path, capsys, width=2)
    case[3]["variables"][0]["to"][0]["exchange"] = [1, 3, 5]
    _, data = _build(tmp_path, capsys, case)
    preview = json.loads((tmp_path / "preview").read_bytes())
    assert preview["polling_review_count"] == 1
    assert data["polling_checks"][0]["review_slots"] == [2]
    assert "POLLING_CORRELATION_REVIEW" in data["warnings"]
    assert data["audit"]["counts"]["equal"] == 3
    issues = invoke(capsys, "review", "issues", "--workspace", case[1], "--revision", 3)["data"]
    assert [(r["kind"], r["request_slot"]) for r in issues["rows"]] == [
        ("polling_correlation_review", 2)]


def test_rehashed_polling_map_cannot_relabel_an_attempt(tmp_path, capsys):
    case = _case(tmp_path, capsys)
    root, _ = _build(tmp_path, capsys, case)
    bundle = tmp_path / "bundle"
    report = bundle / "report.json"
    doc = json.loads(report.read_bytes())
    changed = next(row for row in doc["source_map"] if row["kind"] == "request"
                   and row["locator"].get("polling_loop", {}).get("ordinal") == 3)
    changed["locator"]["polling_loop"]["ordinal"] = 2
    report.write_text(json.dumps(doc))
    _repin(bundle, root.getroot())
    with pytest.raises(Har2LoadError):
        review_exchanges(Application(), case[1], bundle, source=None, selection=None,
                         offset=0, limit=1, review_pin=None)
