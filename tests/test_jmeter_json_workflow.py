"""Verify producer/consumer and report agree in an installed-style offline workflow."""

import json
import xml.etree.ElementTree as ET

import pytest

from har2load.cli import main
from tests.test_runtime_application import setup


@pytest.mark.parametrize(("kind", "value"), [("string", '"${token}"'), ("integer", "${token}")])
@pytest.mark.parametrize("flags", [[], ["--jmeter-json-extractor", "native"]])
def test_native_cli_selects_extractor_and_preserves_consumer(kind, value, flags, tmp_path, capsys):
    prefix = ' {\r\n  "text": "Москва", "escape": "\\u041f", "size": 0.2500, "id" : '
    suffix = " }\r\n"
    _, ws = setup(tmp_path, value_type=kind,
                  consumer_body=prefix + ('"recorded"' if kind == "string" else "7") + suffix)
    args = ["generate", "--workspace", str(ws), "--target", "jmeter", *flags]
    out = tmp_path / "out"
    assert main([*args, "--check"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert main([*args, "--output", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["files"] == preview["data"]["files"]
    report = json.loads((out / "report.json").read_bytes())
    assert report["targets"]["jmeter"]["native_json_extractor_count"] == 1
    root = ET.parse(out / "jmeter/scenario.jmx")
    extractor, = root.iter("JSONPostProcessor")
    assert extractor.findtext("*[@name='JSONPostProcessor.referenceNames']") == "token"
    assert extractor.findtext("*[@name='JSONPostProcessor.jsonPathExprs']") == "$.id"
    producer, consumer = root.iter("HTTPSamplerProxy")
    assert consumer.findtext(".//*[@name='Argument.value']") == prefix + value + suffix
    assert not any(n.tag.startswith("JSR223") or n.tag in ("UserParameters", "TestAction")
                   for n in root.iter())
    assert not root.findall(".//*[@name='TestPlan.comments']")
    _check_maps(report, producer, consumer, extractor)


def _check_maps(report, producer, consumer, extractor):
    maps = {r["kind"]: r for r in report["source_map"] if r["target"] == "jmeter"}
    exchange_id = "*[@name='Har2Load.exchange_id']"
    for kind in ("variable", "extractor", "initialize"):
        locator = maps[kind]["locator"]
        assert maps[kind]["status"] == "generated"
        assert locator["element_type"] == extractor.tag
        assert locator["component_path"][-1] == extractor.get("testname")
        assert locator["request_exchange_id"] == producer.findtext(exchange_id)
        assert locator["extraction_policy"] == "native_jsonpath_main_v2"
    assert maps["binding"]["locator"]["request_exchange_id"] == consumer.findtext(exchange_id)
    reset = maps["reset"]
    assert reset["status"] == "not_emitted"
    assert reset["artifact"] is None and reset["locator"] is None
    assert not reset.get("artifact_sha256")


@pytest.mark.parametrize("flags", [["--target", "loadrunner"], ["--host-layout", "literal"]])
def test_native_policy_is_not_silently_ignored(flags, tmp_path, capsys):
    _, ws = setup(tmp_path)
    assert main(["generate", "--workspace", str(ws), "--check", "--jmeter-json-extractor",
                 "native", *flags]) == 2
    assert json.loads(capsys.readouterr().out)["diagnostics"][0]["code"] == "JMETER_OPTIONS_INVALID"


def test_ineligible_selector_blocks_without_a_strict_fallback(tmp_path):
    app, ws = setup(tmp_path, selector={"dialect": "boundary_v1", "left": '"', "right": '"'})
    out = tmp_path / "out"
    result = app.generate(ws, targets=("jmeter",), output=out)
    assert result["data"]["generation_status"] == "blocked"
    assert not (out / "jmeter/scenario.jmx").exists()


def test_strict_generator_option_never_restores_a_script_backend(tmp_path):
    app, ws = setup(tmp_path)
    out = tmp_path / "strict"
    from har2load.domain import Har2LoadError

    with pytest.raises(Har2LoadError) as exc:
        app.generate(ws, targets=("jmeter",), json_extractor="strict", output=out)
    assert exc.value.code == "JMETER_OPTIONS_INVALID"
    assert not (out / "jmeter/scenario.jmx").exists()
