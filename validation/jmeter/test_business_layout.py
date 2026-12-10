"""JMX-03..06: opt-in real engine, one synthetic user, one allowed loopback TCP port.

Set HAR2LOAD_NATIVE_VALIDATION=1, HAR2LOAD_BUSINESS_LOOPBACK=1, HAR2LOAD_JMETER_HOME
and HAR2LOAD_JAVA8_HOME (verified local tools). Use a NEW private pytest --basetemp.
The only edit in executed.jmx is DebugTG's main LoopController.loops: 1 -> 2.
"""

import csv
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from har2load.application import Application
from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.runtime_types import RuntimePlan, RuntimeRequest, RuntimeSlot, RuntimeTemplate
from tests.test_changes_application import write_change
from validation.support import SANDBOX

UC = "UC1.3-CreateBooking"
OUTER = "TC_" + UC
MEASURED = OUTER + "_1-Choose"
PATHS = ("login", "select", "save")
FIELDS = ("roomId", "deskId")
STEP = "SC_" + UC + "_1.1-SelectRoom"
LOGICAL = "SC_" + UC + "_2-SaveBooking"


def _declarations(login):
    variables = []
    extractors = []
    for name in FIELDS:
        eid = "ext_" + name
        extractors.append({"id": eid, "exchange_id": login, "area": "response_body",
                           "allow_empty": False, "cardinality": "exactly_one",
                           "on_failure": "mark_error_and_continue",
                           "selector": {"dialect": "json_path_subset_v1",
                                        "expression": "$." + name}})
        variables.append({
            "source": {"kind": "extracted", "extractor_id": eid}, "id": name, "name": name,
            "purpose": "Synthetic fixture", "sensitive": False, "value_type": "string",
            "scope": "iteration", "reset": "iteration_start",
            "initialize": {"event": "after_response", "exchange_id": login},
        })
    return variables, extractors


def _layout(ids):
    login, select, save = ids
    return {"uc_id": "UC1.3", "name": "CreateBooking", "prerequisites": [login], "steps": [
        {"id": "choose", "name": "Choose", "controller": "TC", "exchange_ids": [select],
         "substeps": [{"id": "selectRoom", "name": "SelectRoom", "exchange_ids": [select]}]},
        {"id": "saveBooking", "name": "SaveBooking", "controller": "SC", "exchange_ids": [save],
         "substeps": []},
    ]}


def _query(path):
    return [] if path == "login" else [{"name": f, "value": "recorded-" + f} for f in FIELDS]


def _url(path, port):
    base = f"http://127.0.0.1:{port}/{path}"
    return base if path == "login" else base + "?" + "&".join(
        row["name"] + "=" + row["value"] for row in _query(path))


def _direct(out, port):
    variables, extractors = _declarations("login")
    requests, runtime = [], []
    for path in PATHS:
        url = _url(path, port)
        requests.append(NativeRequest(path, "g1", "GET", url))
        parts = [url.split("?")[0]]
        for index, row in enumerate(_query(path)):
            field = row["name"]
            parts.extend((("?" if index == 0 else "&") + field + "=",
                          RuntimeSlot(path + field, field, "form")))
        runtime.append(RuntimeRequest(path, RuntimeTemplate(tuple(parts)), (), None))
    plan = RequestPlan(tuple(requests), (NativeGroup("g1", "Captured", PATHS),),
                       runtime=RuntimePlan(tuple(variables), tuple(extractors), tuple(runtime)),
                       jmeter_layout=_layout(PATHS))
    result = JMeterGenerator(environment_aliases={}).generate(plan)
    assert result.status == "generated", result.diagnostics
    original = out / "generated.jmx"
    original.write_bytes(result.files[ARTIFACT])
    return original


def _application(out, port):
    """Public import -> validate/apply revision -> pinned generate; no host layout override."""
    app, ws, bundle = Application(), out / "ws", out / "bundle"
    entries = []
    for i, path in enumerate(PATHS):
        body = {"roomId": "recorded-roomId", "deskId": "recorded-deskId"} if i == 0 else {}
        entries.append({
            "startedDateTime": f"2026-01-01T00:00:0{i}Z", "time": 1,
            "request": {"method": "GET", "url": _url(path, port), "headers": [],
                        "queryString": _query(path)},
            "response": {"status": 200, "content": {
                "mimeType": "application/json", "text": json.dumps(body)}},
        })
    har = out / "synthetic.har"
    _write_json(har, {"log": {"version": "1.2", "entries": entries}})
    app.import_capture(har, ws)
    ids = [row["id"] for row in app.summary(ws)["data"]["entries"]]
    layout = _layout(ids)
    variables, extractors = _declarations(ids[0])
    operations = [
        {"op": "upgrade_jmeter_layout"}, {"op": "set_jmeter_layout", "layout": layout},
        *({"op": "upsert_extractor", "extractor": e} for e in extractors),
        *({"op": "upsert_variable", "variable": v} for v in variables),
    ]
    for path, eid in zip(PATHS, ids, strict=True):
        for i, row in enumerate(_query(path)):
            vid = row["name"]
            operations.append({"op": "upsert_binding", "binding": {
                "id": path + vid, "variable_id": vid, "exchange_id": eid,
                "location": {"area": "request_query", "index": i}}})
    change = write_change(out, ids[0], operations)
    assert app.changes_validate(ws, change)["data"]["proposed_revision"] == 2
    assert app.changes_apply(ws, change)["scenario_revision"] == 2
    published = app.generate(ws, revision=2, output=bundle, targets=("jmeter",))
    assert published["status"] == "ok", published["diagnostics"]
    assert published["scenario_revision"] == 2
    target = published["data"]["targets"]["jmeter"]
    assert target["host_layout_requested"] == target["host_layout"] == "grouped_udv"
    original = bundle / ARTIFACT
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    assert manifest["files"][ARTIFACT] == _digest(original)
    return original


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _fixture(events):
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            events.append({"path": self.path, "cookie": self.headers.get("Cookie")})
            iteration = sum(call["path"] == "/login" for call in events)
            data = json.dumps({"roomId": "room-" + str(iteration),
                               "deskId": "desk-" + str(iteration)}).encode()
            self.send_response(200 if self.path.partition("?")[0] in {"/" + p for p in PATHS}
                               else 404)
            if self.path == "/login":
                self.send_header("Set-Cookie", f"fixture={iteration}; Path=/")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return HTTPServer(("127.0.0.1", 0), Fixture)


def _prepare(out, original):
    data = original.read_bytes()
    executed = out / "executed.jmx"
    root = ET.fromstring(data)
    groups = root.findall(".//ThreadGroup")
    assert [g.get("testname") for g in groups] == ["DebugTG"]
    assert groups[0].findtext("stringProp[@name='ThreadGroup.num_threads']") == "1"
    loop = groups[0].find("elementProp[@name='ThreadGroup.main_controller']/"
                          "intProp[@name='LoopController.loops']")
    assert loop is not None and loop.text == "1"
    old = b'<intProp name="LoopController.loops">1</intProp>'
    assert data.count(old) == 1
    executed.write_bytes(data.replace(old, old.replace(b">1<", b">2<")))
    assert sum(a != b for a, b in zip(data, executed.read_bytes(), strict=True)) == 1
    return root, executed


def _structure(root):
    pairs = {node: tree for h in root.iter("hashTree")
             for node, tree in zip(h[::2], h[1::2], strict=True)}
    by_name = {el.get("testname"): el for el in pairs}
    for parent, child in (("TF_" + UC, OUTER), (OUTER, MEASURED), (OUTER, LOGICAL),
                          (MEASURED, STEP), (STEP, "select"), (LOGICAL, "save")):
        assert by_name[child] in pairs[by_name[parent]]
    for name in (OUTER, MEASURED):
        tc = by_name[name]
        assert tc.tag == "TransactionController"
        for prop in ("parent", "includeTimers"):
            assert tc.findtext(f"boolProp[@name='TransactionController.{prop}']") == "false"
    for name in (STEP, LOGICAL):
        assert by_name[name].tag == "GenericController"
    assert not any(node.tag.startswith("JSR223") or node.tag == "TestAction"
                   for node in root.iter())
    writers = pairs[by_name["login"]].findall("JSONPostProcessor")
    assert sorted(node.findtext("stringProp[@name='JSONPostProcessor.referenceNames']")
                  for node in writers) == sorted(FIELDS)
    assert list(root.iter("JSONPostProcessor")) == writers


def _run(out, port, executed):
    java = Path(os.environ["HAR2LOAD_JAVA8_HOME"]).resolve(strict=True) / "bin/java"
    home = Path(os.environ["HAR2LOAD_JMETER_HOME"]).resolve(strict=True)
    jar = home / "bin/ApacheJMeter.jar"
    policy = ('(version 1)(allow default)(deny network*)'
              f'(allow network-outbound (remote tcp "localhost:{port}"))')
    prefix = [str(SANDBOX), "-p", policy]
    env = {"HOME": str(out), "TMPDIR": str(out), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    # A listening second socket distinguishes sandbox denial from an unavailable host/port.
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        subprocess.run(prefix + [sys.executable, "-I", "-S", "-c",
            "import errno,socket,sys\n"
            "socket.create_connection(('127.0.0.1',int(sys.argv[1])),2).close()\n"
            "with socket.socket() as s: rc=s.connect_ex(('127.0.0.1',int(sys.argv[2])))\n"
            "sys.exit(0 if rc in (errno.EPERM,errno.EACCES) else 1)",
            str(port), str(other.getsockname()[1])], cwd=out, env=env, check=True, timeout=10)
    cmd = prefix + [str(java), "-XX:-UsePerfData", "-Xms64m", "-Xmx256m",
                    f"-Duser.home={out}", f"-Djava.io.tmpdir={out}", "-Djava.awt.headless=true",
                    "-Duser.language=en", "-Duser.country=US", "-jar", str(jar), "-d", str(home),
                    "-n", "-t", str(executed), "-l", str(out / "results.jtl"),
                    "-j", str(out / "jmeter.log"), "-Jjmeterengine.nongui.port=0",
                    "-Jjmeter.save.saveservice.url=true", "-Jjmeter.save.saveservice.bytes=true",
                    "-Jjmeter.save.saveservice.sent_bytes=true"]
    _write_json(out / "command.json", cmd)
    with (out / "console.log").open("x") as console:
        subprocess.run(cmd, env=env, cwd=out, stdout=console, stderr=subprocess.STDOUT,
                       check=True, timeout=90)
    log = (out / "jmeter.log").read_text()
    assert re.search(r"Version 5\.5\b", log) and "java.version=1.8." in log
    assert " ERROR " not in log
    return {"java_sha256": _digest(java), "jmeter_launcher_sha256": _digest(jar)}


def _verify(out, port, events):
    with (out / "results.jtl").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    expected = ["login", "select", MEASURED, "save", OUTER, "Debug Sampler"]
    assert [r["label"] for r in rows] == expected * 2
    assert all(r["success"] == "true" for r in rows)
    assert len({r["threadName"] for r in rows}) == 1
    assert len(events) == 6
    timings = []
    for index in range(2):
        login, select, measured, save, outer, _debug = rows[index * 6:][:6]
        calls = events[index * 3:][:3]
        uid = str(index + 1)
        query = "?roomId=room-" + uid + "&deskId=desk-" + uid
        assert [e["path"] for e in calls] == ["/login", "/select" + query, "/save" + query]
        assert calls[0]["cookie"] is None
        for row, event in zip((login, select, save), calls, strict=True):
            assert row["URL"] == f"http://127.0.0.1:{port}{event['path']}"
            assert row["responseCode"] == "200"
        for call in calls[1:]:
            assert call["cookie"] == "fixture=" + uid
        # JMeter 5.5's non-parent TC reports controller traversal calls, not wire count.
        # This tree emits two HTTP results and one inner TC during the outer transaction.
        for tc, children, count in ((measured, [select], 1), (outer, [select, save], 3)):
            assert tc["responseMessage"] == (
                f"Number of samples in transaction : {count}, number of failing samples : 0")
            for prop in ("bytes", "sentBytes"):
                assert int(tc[prop]) == sum(int(r[prop]) for r in children)
        # Compare boundaries, not sums of independently rounded elapsed times. Use wire
        # order, exact TC byte accounting and tree membership for sub-millisecond samples.
        first_business_start = int(outer["timeStamp"])
        assert int(login["timeStamp"]) + int(login["elapsed"]) <= first_business_start + 1
        assert first_business_start <= int(select["timeStamp"]) + 1
        timings.append({r["label"]: int(r["elapsed"]) for r in (login, select, measured, save,
                                                                 outer)})
    return timings


@pytest.mark.skipif(os.environ.get("HAR2LOAD_BUSINESS_LOOPBACK") != "1",
                    reason="Requires separate explicit sandbox loopback fixture opt-in")
@pytest.mark.parametrize("generate", [_direct, _application], ids=["direct-native", "public-udv"])
def test_business_layout_two_iterations(tmp_path, generate):
    out = tmp_path.resolve()
    events = []
    with _fixture(events) as server:
        port = server.server_port
        original = generate(out, port)
        root, executed = _prepare(out, original)
        _structure(root)
        defaults = root.findall(".//ConfigTestElement[@guiclass='HttpDefaultsGui']")
        assert len(defaults) == 1
        before = [_digest(p) for p in (original, executed)]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            versions = _run(out, port, executed)
        finally:
            server.shutdown()
            thread.join(timeout=5)
            _write_json(out / "wire.json", events)
    assert before == [_digest(p) for p in (original, executed)]
    timings = _verify(out, port, events)
    _write_json(out / "verification.json", {
        "status": "pass", "fixture": "one synthetic user; one allowed loopback port",
        "generation": "public revision 2; grouped UDV" if generate is _application
                      else "direct RequestPlan; native fields",
        "original": str(original.relative_to(out)),
        "native_login_exports": list(FIELDS),
        "plan_change": "DebugTG/ThreadGroup.main_controller/LoopController.loops: 1 -> 2 only",
        "elapsed_ms": timings, "requests": len(events), "other_loopback_port_denied": True,
        "per_iteration": {"wire_prerequisites": 1, "wire_business_requests": 2,
                          "measured_step_native_count": 1, "outer_native_count": 3,
                          "jtl_results": 6, "init_results": 0, "simple_controller_results": 0},
        "digests": {p.name: _digest(p) for p in (original, executed, out / "results.jtl",
                                                 out / "wire.json", out / "jmeter.log",
                                                 out / "command.json")},
        **versions,
    })
