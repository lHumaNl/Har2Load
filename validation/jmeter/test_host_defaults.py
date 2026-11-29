"""Opt-in JMeter 5.5 object acceptance: edit plan UDV before native compilation."""

import hashlib
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.jmeter_composition import compose_jmx
from har2load.runtime_types import RuntimeSlot, RuntimeTemplate
from har2load.shared_steps import SharedBlock, StepUse
from validation.jmeter.test_runtime import correlated
from validation.support import run_isolated

P = "primary.invalid"
S = "cdn.invalid"
STATIC = {
    "entry": f"https://{P}:8443/entry/{S}?keep=%2F+z",
    "asset": f"http://{S}:8081/asset/{P}%2f?peer={S}",
    "return": f"http://{P}:8082/return/{P}",
}
PRODUCER = f"https://{P}:9443/producer/{S}"
PREFIX = f"http://{S}:8181/lookup/{P}%2f/"
QUERY = f"?literal={S}%2B+&q="


def static_plan() -> RequestPlan:
    req = tuple(NativeRequest(rid, "static", "GET", url) for rid, url in STATIC.items())
    return RequestPlan(req, (NativeGroup("static", "Browse", tuple(STATIC)),))


def scalar_plan(binding_suffix: str = "") -> RequestPlan:
    fixture = correlated()
    rt = fixture.runtime
    assert rt is not None
    first, second = rt.requests
    req = (NativeRequest(first.id, "scalar", "GET", PRODUCER),
           NativeRequest(second.id, "scalar", "GET", PREFIX + "recorded" + QUERY + "recorded"))
    url = RuntimeTemplate((PREFIX, RuntimeSlot("p" + binding_suffix, "v", "path"), QUERY,
                           RuntimeSlot("q" + binding_suffix, "v", "form")))
    runtime = replace(rt, requests=(replace(first, url=RuntimeTemplate((PRODUCER,))),
                                    replace(second, url=url, body=None, headers=())))
    return RequestPlan(req, (NativeGroup("scalar", "Lookup", (first.id, second.id)),),
                       runtime=runtime)


def render(plan: RequestPlan, *, defaults: bool) -> bytes:
    result = JMeterGenerator(host_defaults=defaults).generate(plan)
    assert result.status == "generated", result.diagnostics
    return result.files[ARTIFACT]


@pytest.mark.parametrize("case", ["static", "scalar", "composed", "shared"])
def test_native_host_edit(tmp_path: Path, case: str) -> None:
    if case == "composed":
        # Compose mixed source layouts and execution profiles into one new global host scope.
        jmx = compose_jmx([("TF_Static", render(static_plan(), defaults=True)),
                           ("TF_Scalar", render(scalar_plan(), defaults=False))],
                          host_defaults=True)
    elif case == "shared":
        # Identical exported semantics but the second caller owns different binding IDs.
        # Reusing the first caller's processor configuration gives the wrong marker logs.
        labels = ("TF_First", "TF_Second")
        block = SharedBlock("TF_Common", tuple(StepUse(s, "0" * 64, ("scalar",)) for s in labels))
        jmx = compose_jmx([(labels[0], render(scalar_plan(), defaults=False)),
                           (labels[1], render(scalar_plan("-local"), defaults=True))],
                          shared_steps=(block,), host_defaults=True)
    else:
        jmx = render(static_plan() if case == "static" else scalar_plan(), defaults=True)
    (tmp_path / "synthetic.jmx").write_bytes(jmx)
    digest = hashlib.sha256(jmx).hexdigest()
    home = Path(os.environ["HAR2LOAD_JMETER_HOME"])
    java = Path(os.environ["HAR2LOAD_JAVA8_HOME"]) / "bin/java"
    jars = sorted((home / "lib").glob("*.jar")) + sorted((home / "lib/ext").glob("*.jar"))
    command = [str(java), "-Xmx512m", "-Djava.awt.headless=true", "-Dfile.encoding=UTF-8",
               "-cp", os.pathsep.join(map(str, jars)), "groovy.ui.GroovyMain",
               str(Path(__file__).with_name("HostDefaultsHarness.groovy")), str(home), case, digest]
    try:
        result = run_isolated(command, tmp_path, timeout=120)
    except subprocess.CalledProcessError as error:
        pytest.fail(f"Host defaults harness exited {error.returncode}:\n"
                    f"{error.stdout}\n{error.stderr}")
    evidence = json.loads(result.stdout.strip().splitlines()[-1])
    (tmp_path / "execution-evidence.json").write_text(json.dumps(evidence, indent=2))
    assert evidence["sha256"] == digest and evidence["case"] == case
    assert evidence["jmeter"] == "5.5" and evidence["java"].startswith("1.8.")
    assert evidence["status"] == "passed"
