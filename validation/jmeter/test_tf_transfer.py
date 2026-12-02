"""JMX-07: public, offline transfer CLI followed by an unedited native loopback run.

Use the same opt-ins and verified Java 8/JMeter 5.5 homes as test_business_layout.
Use a NEW --basetemp in ignored workspaces/tf-transfer-*/ to retain the proof.
The only donor contents are the synthetic manual fixture authored below.
"""

import csv
import json
import os
import secrets
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests.test_changes_application import write_change
from validation.jmeter.test_business_layout import _digest, _run, _write_json
from validation.support import run_isolated

AFTER_LOGIN = ("/prerequisite", "/business")
PREFIX = {"replace": "/captured-login", "add": "/welcome"}
WIRE = {"replace": ("/session", *AFTER_LOGIN), "add": ("/welcome", "/session", *AFTER_LOGIN)}
SENTINEL = "/donor-thread-must-not-run"
JMX = "jmeter/scenario.jmx"
HANDLER_CLASS = "org.apache.jmeter.protocol.http.control.HC4CookieHandler"
COOKIE_MANAGER = f"""<CookieManager guiclass="CookiePanel" testclass="CookieManager"
    testname="HTTP Cookie Manager" enabled="true">
    <collectionProp name="CookieManager.cookies"/>
    <boolProp name="CookieManager.clearEachIteration">true</boolProp>
    <boolProp name="CookieManager.controlledByThreadGroup">false</boolProp>
    <stringProp name="CookieManager.policy">standard</stringProp>
    <stringProp name="CookieManager.implementation">{HANDLER_CLASS}</stringProp>
</CookieManager>"""


def _capture(path, port, mode):
    entries = [{
        "startedDateTime": f"2026-01-01T00:00:0{i}Z", "time": 1,
        "request": {"method": "GET", "url": f"http://127.0.0.1:{port}{route}", "headers": []},
        "response": {"status": 200, "content": {"mimeType": "text/plain", "text": "recorded"}},
    } for i, route in enumerate((PREFIX[mode], *AFTER_LOGIN))]
    _write_json(path, {"log": {"version": "1.2", "entries": entries}})


def _donor(path, port, mode):
    def sampler(name, host, route):
        return f"""
        <HTTPSamplerProxy guiclass="HttpTestSampleGui" testclass="HTTPSamplerProxy"
                          testname="{name}" enabled="true">
          <elementProp name="HTTPsampler.Arguments" elementType="Arguments">
            <collectionProp name="Arguments.arguments"/>
          </elementProp>
          <stringProp name="HTTPSampler.domain">{host}</stringProp>
          <stringProp name="HTTPSampler.port">{port}</stringProp>
          <stringProp name="HTTPSampler.protocol">http</stringProp>
          <stringProp name="HTTPSampler.path">{route}</stringProp>
          <stringProp name="HTTPSampler.method">GET</stringProp>
        </HTTPSamplerProxy><hashTree/>
        """

    path.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<jmeterTestPlan version="1.2" properties="5.0" jmeter="5.5"><hashTree>
  <TestPlan guiclass="TestPlanGui" testclass="TestPlan" testname="DonorPlan" enabled="true"/>
  <hashTree>
    <TestFragmentController guiclass="TestFragmentControllerGui"
      testclass="TestFragmentController" testname="TF_DonorLogin" enabled="true"/>
    <hashTree>{sampler("Donor login", "${authHost}", "/session")}</hashTree>
    <ThreadGroup guiclass="ThreadGroupGui" testclass="ThreadGroup"
                 testname="UnusedDonorTG" enabled="true">
      <stringProp name="ThreadGroup.num_threads">1</stringProp>
      <stringProp name="ThreadGroup.ramp_time">0</stringProp>
      <elementProp name="ThreadGroup.main_controller" elementType="LoopController">
        <boolProp name="LoopController.continue_forever">false</boolProp>
        <intProp name="LoopController.loops">1</intProp>
      </elementProp>
    </ThreadGroup>
    <hashTree>{sampler("Sentinel", "127.0.0.1", SENTINEL)}</hashTree>
    {COOKIE_MANAGER + "<hashTree/>" if mode == "add" else ""}
  </hashTree>
</hashTree></jmeterTestPlan>
""", encoding="utf-8")


def _server(wire, cookie):
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            received = self.headers.get_all("Cookie", [])
            wire.append({"path": self.path, "cookies": received})
            login = self.path == "/session" and received == []
            welcome = self.path == "/welcome" and received == []
            authorized = self.path in AFTER_LOGIN and received == [cookie]
            self.send_response(200 if welcome or login or authorized else 403)
            if login:
                self.send_header("Set-Cookie", cookie + "; Path=/")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return HTTPServer(("127.0.0.1", 0), Fixture)


def _files(root):
    return {p.relative_to(root).as_posix(): _digest(p) for p in root.rglob("*") if p.is_file()}


def _workflow(out, port, commands, mode):
    def cli(*args):
        argv = [sys.executable, "-IB", "-m", "har2load", *map(str, args)]
        try:
            result = run_isolated(argv, out)
        except subprocess.CalledProcessError as exc:
            commands.append({"argv": argv, "exit": exc.returncode, "stdout": exc.stdout,
                             "stderr": exc.stderr})
            pytest.fail(f"{argv[4:]} exit {exc.returncode}: {exc.stdout} {exc.stderr}")
        response = json.loads(result.stdout)
        commands.append({"argv": argv, "exit": result.returncode, "json": response})
        assert response["status"] in {"ok", "completed_with_diagnostics"}, response
        assert all(d["severity"] != "error" for d in response["diagnostics"]), response
        return response

    ws, har, donor = out / "ws", out / "synthetic.har", out / "manual.jmx"
    _capture(har, port, mode)
    _donor(donor, port, mode)
    inputs = {p.name: _digest(p) for p in (har, donor)}
    cli("import", har, "--workspace", ws)
    rows = cli("summary", "--workspace", ws, "--revision", 1)["data"]["entries"]
    prefix, prereq, business = (row["id"] for row in rows)
    change = write_change(out, prefix, [
        {"op": "upgrade_jmeter_layout"},
        {"op": "set_jmeter_layout", "layout": {
            "uc_id": "UC1.3", "name": "TransferDemo", "prerequisites": [prefix, prereq],
            "steps": [{"id": "book", "name": "Book", "controller": "SC",
                       "exchange_ids": [business], "substeps": []}],
        }},
    ])
    assert cli("changes", "validate", change, "--workspace", ws)["data"]["proposed_revision"] == 2
    assert cli("changes", "apply", change, "--workspace", ws)["scenario_revision"] == 2
    cli("report", "--workspace", ws, "--revision", 2, "--output", out / "model-report")
    report = json.loads((out / "model-report/report.json").read_bytes())
    assert report["capture_sha256"] == inputs[har.name] == _digest(ws / "capture.har")
    tree = cli("jmx", "tree", donor)["data"]
    assert tree["donor_sha256"] == inputs[donor.name]
    fragment, = [n for n in tree["nodes"] if n["type"] == "TestFragmentController"]
    assert (fragment["id"], fragment["name"]) == ("0.0", "TF_DonorLogin")
    assert [(n["id"], n["name"]) for n in tree["nodes"] if n["type"] == "ThreadGroup"] == [
        ("0.1", "UnusedDonorTG")]
    dependencies = cli("jmx", "dependencies", donor, "--fragment", fragment["id"],
                       "--donor-sha256", tree["donor_sha256"])["data"]
    assert dependencies["blockers"] == [], dependencies["blockers"]
    assert dependencies["required_variables"] == ["authHost"]
    assert dependencies["copied_node_ids"] == ["0.0", "0.0.0"]
    jars = [(n["parent_id"], n["id"]) for n in tree["nodes"] if n["type"] == "CookieManager"]
    assert jars == ([("0", "0.2")] if mode == "add" else [])
    jar_id = jars[0][1] if jars else None
    assert dependencies.get("required_target_cookie_manager") == jar_id
    plan = out / "plan.json"
    _write_json(plan, {
        "schema_version": "1.0", "revision": 2, "model_sha256": report["model_sha256"],
        "capture_sha256": inputs[har.name], "donor_sha256": inputs[donor.name],
        "fragment_id": fragment["id"], "mode": mode,
        "exchange_ids": [prefix] if mode == "replace" else [],
        "before_exchange_id": prereq if mode == "add" else None,
        "literals": {"authHost": "127.0.0.1"},
        **({"target_cookie_manager": jar_id} if jars else {}),
    })
    transfer = ("jmx", "transfer", "--workspace", ws, "--donor", donor, "--plan", plan)
    before = _files(out)
    paths = set(out.rglob("*"))
    check = cli(*transfer, "--check")["data"]
    assert set(out.rglob("*")) == paths and _files(out) == before
    bundle = out / "bundle"
    published = cli(*transfer, "--output", bundle)["data"]
    assert check["write_performed"] is False and published["write_performed"] is True
    assert check["preview"] == published["preview"]
    assert published["preview"]["mapped_donor_cookie_manager"] == jar_id
    assert published["preview"]["cookie_policy"] == "share_target_jar"
    schedule = json.loads((bundle / "transfer.json").read_bytes())["effective_prerequisites"]
    retained = [{"exchange_id": prefix}] if mode == "add" else []
    assert schedule == [*retained, {"donor_fragment_id": fragment["id"]}, {"exchange_id": prereq}]
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    expected = {p: _digest(bundle / p) for p in ("transfer.json", JMX)}
    assert check["files"] == published["files"] == manifest["files"] == expected
    assert all(_digest(out / rel) == digest for rel, digest in before.items())
    assert {p.name: _digest(p) for p in (har, donor)} == inputs
    return bundle / JMX, before, expected


def _structure(path, mode):
    root = ET.parse(path)
    assert [g.get("testname") for g in root.iter("ThreadGroup")] == ["DebugTG"]
    manager, = root.iter("CookieManager")
    expected_jar = ET.canonicalize(COOKIE_MANAGER, strip_text=True)
    assert ET.canonicalize(ET.tostring(manager), strip_text=True) == expected_jar
    assert sorted(s.findtext("stringProp[@name='HTTPSampler.path']")
                  for s in root.iter("HTTPSamplerProxy")) == sorted(WIRE[mode])
    # The donor sampler must be reached through a ModuleController, not inlined.
    pairs = {node: tree for h in root.iter("hashTree")
             for node, tree in zip(h[::2], h[1::2], strict=True)}
    fragment, = [f for f in root.iter("TestFragmentController")
                 if any(s.get("testname") == "Donor login"
                        for s in pairs[f].iter("HTTPSamplerProxy"))]
    target_paths = [m.findall("collectionProp[@name='ModuleController.node_path']/stringProp")
                    for m in root.iter("ModuleController")]
    assert sum(bool(p) and p[-1].text == fragment.get("testname") for p in target_paths) == 1


@pytest.mark.skipif(os.environ.get("HAR2LOAD_BUSINESS_LOOPBACK") != "1",
                    reason="Requires separate explicit sandbox loopback fixture opt-in")
@pytest.mark.parametrize("mode", ["replace", "add"])
def test_tf_transfer_cli_loopback(tmp_path, mode):
    out = tmp_path.resolve()
    wire, commands = [], []
    cookie = "synthetic=" + secrets.token_hex(16)  # Not present in donor, HAR or transfer plan.
    with _server(wire, cookie) as server:
        port = server.server_port
        try:
            path, before, expected = _workflow(out, port, commands, mode)
        finally:
            _write_json(out / "cli.json", commands)
        _structure(path, mode)
        immutable = {**before, **{"bundle/" + k: v for k, v in _files(out / "bundle").items()}}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            versions = _run(out, port, path)
        finally:
            server.shutdown()
            thread.join(timeout=5)
            _write_json(out / "wire.json", wire)
    assert all(_digest(out / rel) == digest for rel, digest in immutable.items())
    routes = WIRE[mode]
    assert wire == [{"path": p, "cookies": [cookie] if p in AFTER_LOGIN else []} for p in routes]
    with (out / "results.jtl").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    labels = ["Donor login" if p == "/session" else p[1:] for p in routes]
    assert [r["label"] for r in rows] == [*labels, "TC_UC1.3-TransferDemo", "Debug Sampler"]
    assert all((r["threadName"], r["success"], r["responseCode"]) == ("DebugTG 1-1", "true", "200")
               for r in rows)
    assert [r["URL"] for r in rows[:len(routes)]] == [f"http://127.0.0.1:{port}{p}" for p in routes]
    assert rows[-2]["responseMessage"] == (
        "Number of samples in transaction : 1, number of failing samples : 0")
    _write_json(out / "verification.json", {
        "status": "pass", "mode": mode, "wire_order": list(routes),
        "http_codes": [200] * len(routes),
        "cookies": "fresh server-only cookie received by remaining prerequisite and business",
        "execution": "unmodified published JMX; one thread; one allowed loopback TCP port",
        "replaced_path": PREFIX[mode] if mode == "replace" else None,
        "mapped_donor_cookie_manager": "0.2" if mode == "add" else None,
        "donor_thread_sentinel": SENTINEL,
        "no_write_check": True, "immutable_input_and_workspace_files": before,
        "verified_manifest_files": expected, "digests": _files(out), **versions,
    })
