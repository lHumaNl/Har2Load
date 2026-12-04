"""Offline CLI boundary: environment layout is independent of opt-in rule discovery."""

import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from har2load.cli import main
from tests.test_native_sources_application import setup as scalar_workspace


def invoke(capsys, *args, code=0):
    actual = main(list(map(str, args)))
    text = capsys.readouterr().out
    assert actual == code, text[:800]
    return json.loads(text)


def setup(tmp_path, capsys):
    har = tmp_path / "test.har"
    urls = ["http://b.invalid:81/b", "https://A.invalid:9443/a",
            "http://a.invalid:8123/c?return=https%3A%2F%2Fb.invalid%3A81%2Fnext"]
    har.write_text(json.dumps({"log": {"entries": [{
        "startedDateTime": f"2025-01-01T00:00:0{i}Z", "time": 1,
        "request": {"method": "GET", "url": url, "headers": [
            {"name": "Referer", "value": "https://a.invalid:9443/private-path"},
        ]}, "response": {"status": 200, "content": {"mimeType": "application/json",
                                                     "text": '{"part":"PRIVATE_DATA"}'}}
    } for i, url in enumerate(urls)]}}))
    ws = tmp_path / "workspace"
    invoke(capsys, "import", har, "--workspace", ws)
    return ws


def test_private_host_inventory_counts_hosts_not_origins(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    result = invoke(capsys, "inspect", "--workspace", ws, "--section", "host-plan")
    content = result["data"]["content"]
    assert "private-path" not in content and "PRIVATE_DATA" not in content
    data = json.loads(content)
    assert [(r["name"], r["hostname"], r["requests"]) for r in data["hosts"]] == [
        ("mainHost", "a.invalid", 2), ("host2", "b.invalid", 1)]
    assert data["references"]["referer"] == 3 and data["references"]["query_url"] == 1
    assert data["references_rewritten"] is False


def test_legacy_defaults_layout_uses_hostname_ranking(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    dest = tmp_path / "jmx"
    r = invoke(capsys, "generate", "--workspace", ws, "--target", "jmeter",
               "--host-layout", "defaults", "--output", dest)
    assert "a.invalid" not in json.dumps(r)
    x = ET.parse(dest / "jmeter/scenario.jmx")
    defaults = x.find(".//ConfigTestElement")
    assert defaults.findtext("stringProp[@name='HTTPSampler.domain']") == "${mainHost}"
    domains = [s.findtext("stringProp[@name='HTTPSampler.domain']") for s in
               x.iter("HTTPSamplerProxy")]
    assert domains[0] == "${host2}" and not any(domains[1:])
    plain = tmp_path / "plain"
    invoke(capsys, "generate", "--workspace", ws, "--target", "jmeter",
           "--host-layout", "literal", "--output", plain)
    assert ET.parse(plain / "jmeter/scenario.jmx").find(".//ConfigTestElement") is None


def test_opt_in_requires_rules_for_private_inspection_and_never_applies(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    baseline = invoke(capsys, "analyze", "--workspace", ws)
    assert baseline["data"]["profile"] == "scalar_candidates_v1"
    invoke(capsys, "inspect", "--workspace", ws, "--section", "correlation-rules", code=2)
    rules = tmp_path / "malformed"
    rules.write_text('{"PRIVATE_DATA":true}')
    refused = invoke(capsys, "analyze", "--workspace", ws, "--correlation-rules", rules, code=2)
    assert "PRIVATE_DATA" not in json.dumps(refused)
    assert invoke(capsys, "analyze", "--workspace", ws) == baseline


def test_rule_continuation_requires_immutable_snapshot(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    rules = tmp_path / "unread"
    rules.write_bytes(b"{}")
    before = hashlib.sha256(rules.read_bytes()).hexdigest()
    fail = invoke(capsys, "inspect", "--workspace", ws, "--section", "correlation-rules",
                  "--correlation-rules", rules, "--offset", "1", code=2)
    assert "RULE" in fail["diagnostics"][0]["code"]
    assert hashlib.sha256(rules.read_bytes()).hexdigest() == before


def test_rule_file_is_opt_in_digest_pinned_and_no_value_enters_stdout(tmp_path, capsys):
    ws = tmp_path / "w"
    source = tmp_path / "case.har"
    secret = "PRIVATE_SYNTHETIC"
    entries = [{"startedDateTime": f"2026-01-01T00:00:0{i}Z", "time": 10,
                "request": {"method": "POST", "url": "https://x.invalid/step", "postData": {
                    "mimeType": "application/json", "text": json.dumps({"use": secret})}},
                "response": {"status": 200, "content": {"mimeType": "application/json",
                                                        "text": json.dumps({"part": secret})}}}
               for i in range(3)]
    source.write_text(json.dumps({"log": {"entries": entries}}))
    invoke(capsys, "import", source, "--workspace", ws)
    s = invoke(capsys, "summary", "--workspace", ws)
    entity = s["data"]["entries"][0]["id"]
    rules = tmp_path / "rules"
    rules.write_text(json.dumps({"schema_version": "1.0", "rules": [
        {"id": "privateRule", "source_exchange_id": entity,
         "source_path": "$.part", "request_path": "$.use"}]}))
    args = ["--workspace", ws, "--correlation-rules", rules, "--revision", "1"]
    first = invoke(capsys, "analyze", *args, "--limit", "1")
    assert first["data"]["candidate_count"] == 2 and first["continuation"]["offset"] == 1
    assert "privateRule" not in json.dumps(first) and secret not in json.dumps(first)
    pin = first["continuation"]["rules_sha256"]
    page = invoke(capsys, "inspect", *args, "--section", "correlation-rules", "--rules-sha256", pin)
    assert secret not in page["data"]["content"]
    candidate = json.loads(page["data"]["content"])["candidates"][0]
    assert candidate["alternatives"][0]["rule_id"] == "privateRule" and not candidate["actionable"]
    rules.write_bytes(b"no longer valid JSON")
    refused = invoke(capsys, "analyze", *args, "--offset", "1", "--rules-sha256", pin, code=3)
    assert refused["diagnostics"][0]["code"] == "RULES_DIGEST_MISMATCH"


def test_host_preview_limits_do_not_publish_partial_aliases(tmp_path, capsys, monkeypatch):
    from har2load import host_inventory

    har = tmp_path / "hosts.har"
    headers = [{"name": "Referer", "value": f"https://unused{i}.invalid/"} for i in range(101)]
    har.write_text(json.dumps({"log": {"entries": [{"request": {
        "method": "GET", "url": "https://a.invalid/", "headers": headers},
        "response": {"status": 200}}]}}))
    ws = tmp_path / "ws"
    invoke(capsys, "import", har, "--workspace", ws)
    monkeypatch.setattr(host_inventory, "_MAX_FIELDS", 100)
    error = invoke(capsys, "inspect", "--workspace", ws, "--section", "host-plan",
                   "--limit", "1", code=3)
    assert error["diagnostics"][0]["code"] == "HOST_INVENTORY_LIMIT"
    assert "unused" not in json.dumps(error) and "mainHost" not in json.dumps(error)


def test_ipv6_preview_with_port_changes_and_untrusted_authorities(tmp_path, capsys):
    urls = ["http://[2001:db8::1]/", "https://[2001:0db8:0:0:0:0:0:1]:8443/a",
            "http://PRIVATE_USER@host.invalid/", "http://[2001:db8::1]trailing/"]
    src = tmp_path / "ipv6.har"
    src.write_text(json.dumps({"log": {"entries": [{"request": {"method": "GET", "url": url,
        "headers": [{"name": "Origin", "value": "https://[2001:db8::1]:8080"}]},
        "response": {"status": 200}} for url in urls]}}))
    ws = tmp_path / "ws"
    invoke(capsys, "import", src, "--workspace", ws)
    view = invoke(capsys, "inspect", "--workspace", ws, "--section", "host-plan")
    text = view["data"]["content"]
    assert "PRIVATE_USER" not in text and "trailing" not in text
    d = json.loads(text)
    assert len(d["hosts"]) == 1 and d["hosts"][0]["hostname"] == "[2001:db8::1]"
    assert d["hosts"][0]["requests"] == d["requests_skipped"] == d["references"]["origin"] == 2


def test_declared_source_layout_must_match_even_when_auto_can_fall_back(tmp_path, capsys):
    ws = setup(tmp_path, capsys)
    a, b = tmp_path / "a", tmp_path / "b"
    for dst in (a, b):
        invoke(capsys, "generate", "--workspace", ws, "--target", "jmeter",
               "--host-layout", "defaults", "--output", dst)
    # These are synthetic trusted-looking bundles, not an authenticity check:
    # reconcile the report/manifest digests, but deliberately lie about the stored JMX layout.
    report, manifest = (json.loads((a / f).read_bytes()) for f in ("report.json", "manifest.json"))
    for obj in (report, manifest):
        obj["targets"]["jmeter"]["host_layout"] = "literal"
    rb = json.dumps(report).encode()
    (a / "report.json").write_bytes(rb)
    manifest["report_sha256"] = manifest["files"]["report.json"] = hashlib.sha256(rb).hexdigest()
    (a / "manifest.json").write_text(json.dumps(manifest))
    out = tmp_path / "combined"
    result = invoke(capsys, "compose", "jmeter", "--uc", "TF_A", a, "--uc", "TF_B", b,
                    "--output", out, code=3)
    assert result["diagnostics"][0]["code"] == "COMPOSE_JMX_INVALID" and not out.exists()


def test_auto_fallback_is_visible_and_explicit_defaults_never_downgrade(tmp_path, capsys):
    src = tmp_path / "non_dns.har"
    src.write_text(json.dumps({"log": {"entries": [{"request": {
        "method": "GET", "url": "https://bad_host.invalid/path"}, "response": {"status": 200}}]}}))
    ws = tmp_path / "ws"
    invoke(capsys, "import", src, "--workspace", ws)
    base = ["generate", "--workspace", ws, "--target", "jmeter"]
    a, b = tmp_path / "a", tmp_path / "b"
    for dst in (a, b):
        data = invoke(capsys, *base, "--host-layout", "auto", "--output", dst)["data"]["targets"][
            "jmeter"]
        assert data["host_layout"] == "literal"
        assert data["host_layout_fallback"] == "JMETER_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED"
    strict = invoke(capsys, *base, "--host-layout", "defaults", "--check", code=3)
    assert strict["data"]["targets"]["jmeter"]["status"] == "blocked"
    combine = ["compose", "jmeter", "--uc", "TF_A", a, "--uc", "TF_B", b]
    auto = invoke(capsys, *combine, "--check")["data"]
    assert auto["host_layout_fallback"] == "COMPOSE_HOST_DEFAULTS_AUTHORITY_UNSUPPORTED"
    assert auto["host_layout"] == "literal"
    invoke(capsys, *combine, "--check", "--host-layout", "defaults", code=3)


@pytest.mark.parametrize("declared_scalar", [False, True])
def test_xml_must_match_reported_execution_profile(tmp_path, capsys, declared_scalar):
    static = setup(tmp_path, capsys)
    root = tmp_path / "scalar"
    root.mkdir()
    _, scalar = scalar_workspace(root)
    bundles = [tmp_path / "static-input", tmp_path / "scalar-input"]
    for ws, out in zip((static, scalar), bundles, strict=True):
        invoke(capsys, "generate", "--workspace", ws, "--target", "jmeter",
               "--host-layout", "defaults", "--output", out)
    target, other = bundles[declared_scalar], bundles[not declared_scalar]
    path = "jmeter/scenario.jmx"
    replaced = (other / path).read_bytes()
    (target / path).write_bytes(replaced)
    report = json.loads((target / "report.json").read_bytes())
    manifest = json.loads((target / "manifest.json").read_bytes())
    sha = hashlib.sha256(replaced).hexdigest()
    report["generation"]["native_artifact_digests"][path] = manifest["files"][path] = sha
    rb = json.dumps(report).encode()
    (target / "report.json").write_bytes(rb)
    manifest["files"]["report.json"] = manifest["report_sha256"] = hashlib.sha256(rb).hexdigest()
    (target / "manifest.json").write_text(json.dumps(manifest))
    out = tmp_path / "derived"
    error = invoke(capsys, "compose", "jmeter", "--uc", "TF_A", target,
                   "--uc", "TF_B", other, "--output", out, code=3)
    assert error["diagnostics"][0]["code"] == "COMPOSE_JMX_INVALID" and not out.exists()
