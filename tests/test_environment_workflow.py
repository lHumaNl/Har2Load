"""CLI boundaries for environment preparation; only synthetic offline captures."""

import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from tests.test_changes_application import setup_workspace, write_change
from tests.test_host_rule_cli import invoke, setup


def test_environment_cli_config_reaches_artifact_and_report(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    dest = tmp_path / "out"
    aliases = tmp_path / "aliases"
    aliases.write_text('{"schema_version":"1.0","aliases":{"https://a.invalid:9443":"visor"},'
                       '"groups":{"Monitoring":["visorHost","visorPort"]}}')
    args = ("generate", "--workspace", ws, "--target", "jmeter", "--udv-config", aliases)
    preview = invoke(capsys, *args, "--check")
    result = invoke(capsys, *args, "--output", dest)
    meta = result["data"]["targets"]["jmeter"]
    assert meta["host_layout"] == "grouped_udv" and meta["host_layout_fallback"] is None
    assert meta["udv_config_sha256"] == hashlib.sha256(aliases.read_bytes()).hexdigest()
    assert preview["data"]["files"] == result["data"]["files"]
    jmx = ET.parse(dest / "jmeter/scenario.jmx")
    group = jmx.find(".//Arguments[@testname='UDV Monitoring']")
    assert group is not None and group.find(".//elementProp[@name='visorHost']") is not None
    assert "a.invalid" not in json.dumps(preview)
    md = (dest / "report.md").read_text()
    assert md.index("## Preparation handoff") < md.index("## Scenario")
    assert "Native validation/execution: not run" in md and "host layout: grouped_udv" in md
    other = tmp_path / "second"
    invoke(capsys, "generate", "--workspace", ws, "--target", "jmeter", "--output", other)
    failed = invoke(capsys, "compose", "jmeter", "--uc", "TF_A", dest,
                    "--uc", "TF_B", other, "--check", code=3)
    assert failed["diagnostics"][0]["code"] == "COMPOSE_ENVIRONMENT_UNSUPPORTED"


@pytest.mark.parametrize("text", [
    '{}', '{"schema_version":"1.0","aliases":[]}',
    '{"schema_version":"1.0","aliases":{"x":"y","x":"z"}}',
    '{"schema_version":"1.0","aliases":{},"run":"untrusted"}',
])
def test_invalid_alias_file_cannot_publish(tmp_path, capsys, text):
    ws = setup(tmp_path, capsys)
    aliases = tmp_path / "aliases"
    aliases.write_text(text)
    dest = tmp_path / "out"
    ret = invoke(capsys, "generate", "--workspace", ws, "--target", "jmeter",
                 "--udv-config", aliases,
                 "--output", dest, code=2)
    assert ret["diagnostics"][0]["code"] == "UDV_CONFIG_INVALID"
    assert not dest.exists()


def test_legacy_layout_cannot_silently_ignore_an_explicit_config(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    ret = invoke(capsys, "generate", "--workspace", ws, "--host-layout", "literal",
                 "--udv-config", tmp_path/"absent",
                 "--check", code=2)
    assert ret["diagnostics"][0]["code"] == "HOST_LAYOUT_INVALID"


def test_unreleased_environment_mode_is_not_a_cli_option(tmp_path, capsys):
    ret = invoke(capsys, "generate", "--workspace", tmp_path, "--host-layout", "environment",
                 "--check", code=2)
    assert ret["diagnostics"][0]["code"] == "CLI_ARGUMENT_ERROR"


def test_group_only_config_and_builtin_group_noops(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    config = tmp_path / "groups.json"
    config.write_text('{"schema_version":"1.0","groups":{"Target":[],"Base":[],'
                      '"Text Settings":["encoding"]}}')
    out = tmp_path / "grouped"
    invoke(capsys, "generate", "--workspace", ws, "--udv-config", config, "--output", out)
    tree = ET.parse(out / "jmeter/scenario.jmx")
    group = tree.find("./hashTree/hashTree/Arguments[@testname='UDV Text Settings']")
    assert group is not None and group.find(".//elementProp[@name='encoding']") is not None


def test_converted_capture_enters_a_new_workspace_before_generation(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    har = tmp_path / "test.har"
    data = json.loads(har.read_bytes())
    for row in data["log"]["entries"]:
        row["request"]["httpVersion"] = row["response"]["httpVersion"] = "HTTP/2.0"
        row["response"]["headers"] = []
        row["request"]["headers"].append({"name": ":method", "value": "GET"})
    har.write_text(json.dumps(data))
    original = har.read_bytes()
    out = tmp_path / "http1.har"
    check = invoke(capsys, "convert", "http1", har, "--check")
    assert not out.exists() and check["operation"] == "convert.http1"
    write = invoke(capsys, "convert", "http1", har, "--output", out)
    assert check["data"]["output_sha256"] == write["data"]["output_sha256"]
    new = tmp_path / "converted"
    result = invoke(capsys, "import", out, "--workspace", new)
    assert result["workspace_id"] != invoke(capsys, "summary", "--workspace", ws)["workspace_id"]
    invoke(capsys, "generate", "--workspace", new, "--target", "jmeter", "--check")
    assert har.read_bytes() == original


@pytest.mark.parametrize("old_version", [
    "0.19.0a1", "0.20.0a1", "0.20.0a2", "0.20.0a3", "0.20.0a4", "0.20.0a5", "0.20.0a6",
    "0.21.0a1", "0.21.0a2", "0.21.0a3", "0.21.0a4", "0.22.0a1",
])
def test_prior_audited_workspace_reads_without_migration(tmp_path, monkeypatch, old_version):
    with monkeypatch.context() as patch:
        patch.setattr("har2load.workspace.__version__", old_version)
        app, _, ws, entity, group = setup_workspace(tmp_path)
        change = write_change(tmp_path, entity, [{"op": "rename_group", "name": "Reviewed",
                                                  "group_id": group}])
        app.changes_apply(ws, change)
    before = (ws / "manifest.json").read_bytes()
    assert app.summary(ws, revision=1)["scenario_revision"] == 1
    assert app.summary(ws)["scenario_revision"] == 2
    assert (ws / "manifest.json").read_bytes() == before


def test_managed_host_provenance_by_target_and_connection_scope(tmp_path, capsys):
    har = tmp_path / "host.har"
    host = {"name": "Host", "value": "same.example"}
    headers = [[host], [{"name": "Connection", "value": "keep-alive, HOST"}, host]]
    har.write_text(json.dumps({"log": {"entries": [
        {"request": {"method": "GET", "url": "https://same.example/", "headers": h},
         "response": {"status": 200}} for h in headers]}}))
    ws, out = tmp_path/"workspace", tmp_path/"out"
    invoke(capsys, "import", har, "--workspace", ws)
    invoke(capsys, "generate", "--workspace", ws, "--output", out)
    decisions = json.loads((out / "report.json").read_bytes())["generation"]["decisions"]
    hosts = [r for r in decisions if r["kind"] == "managed_header_omitted"
             and r["name"].lower() == "host"]
    assert [r["index"] for r in hosts] == [0, 1]
    assert [r["target_disposition"] for r in hosts] == [
        {"jmeter": "environment_header", "loadrunner": "native_managed"},
        {"jmeter": "connection_nominated_omitted", "loadrunner": "connection_nominated_omitted"}]
    jmx = ET.parse(out / "jmeter/scenario.jmx")
    assert [e.text for e in jmx.iterfind(".//stringProp[@name='Header.name']")] == ["Host"]
    assert "web_add_header(" not in (out / "loadrunner/Action.c").read_text()
