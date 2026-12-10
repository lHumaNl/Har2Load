"""Opt-in JMeter 5.5 object acceptance: edit plan UDV before native compilation."""

import hashlib
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from copy import deepcopy
from pathlib import Path

import pytest

from har2load.generation_types import NativeGroup, NativeRequest, RequestPlan
from har2load.jmeter import ARTIFACT, JMeterGenerator
from har2load.jmeter_composition import compose_jmx
from har2load.shared_steps import SharedBlock, StepUse
from validation.support import run_isolated

P = "primary.invalid"
S = "cdn.invalid"
STATIC = {
    "entry": f"https://{P}:8443/entry/{S}?keep=%2F+z",
    "asset": f"http://{S}:8081/asset/{P}%2f?peer={S}",
    "return": f"http://{P}:8082/return/{P}",
}


def static_plan(caller: str = "") -> RequestPlan:
    req = tuple(NativeRequest(rid, "enter" if rid == "entry" else "browse", "GET",
                              url.replace("/entry/", f"/{caller}/") if caller and rid == "entry"
                              else url)
                for rid, url in STATIC.items())
    return RequestPlan(req, (NativeGroup("enter", "A & 雪", ("entry",)),
                             NativeGroup("browse", "Renamed second fragment", ("asset", "return"))))


def render(plan: RequestPlan, *, defaults: bool) -> bytes:
    result = JMeterGenerator(host_defaults=defaults).generate(plan)
    assert result.status == "generated", result.diagnostics
    return result.files[ARTIFACT]


def make_case(case: str) -> bytes:
    if case in {"composed", "shared"}:
        labels = ("TF_First", "TF_Second")
        block = SharedBlock("TF_Common", tuple(StepUse(s, "0" * 64, ("browse",)) for s in labels))
        return compose_jmx([(labels[0], render(static_plan("first"), defaults=False)),
                            (labels[1], render(static_plan("second"), defaults=True))],
                           shared_steps=(block,) if case == "shared" else (), host_defaults=True)
    jmx = render(static_plan(), defaults=True)
    if case == "duplicate":
        root = ET.fromstring(jmx)
        first, second = root.findall(".//ModuleController/collectionProp")
        second[:] = deepcopy(list(first))
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return jmx


@pytest.mark.parametrize("case", ["static", "duplicate", "composed", "shared"])
def test_native_host_edit(tmp_path: Path, case: str) -> None:
    jmx = make_case(case)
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
    assert evidence["status"] == ("duplicate target rejected" if case == "duplicate" else "passed")
