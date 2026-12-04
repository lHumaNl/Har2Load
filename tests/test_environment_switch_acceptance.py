"""ENV-01/02: inspect offline CLI output; never run JMeter or generated code."""

import base64
import json
import re
import xml.etree.ElementTree as ET

import pytest

from har2load.cli import main
from tests.test_extension_application import block, changes

HOST = "switch.invalid"
PRIMARY = f"https://{HOST}"
SIDE = f"{PRIMARY}:8443"
PLAIN = f"http://{HOST}:8443"
TAIL = f"/page%2Fview?return={SIDE}/stay&token=abc#frag"
UNCHANGED = {
    "X-Unknown": f"https://{HOST}:7443/not-recorded",
    "X-Credentials": f"https://user@{HOST}:8443/not-transport-authority",
    "X-Opaque": f"prefix_{HOST}_suffix",
    "Origin": "null",
}
SOURCE = f"// Leave this authored text untouched: {SIDE}/private\n"
BOUND = f"{SIDE}/a-value-not-an-endpoint"
REF = re.compile(r"\$\{([^{}]+)\}")


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline CLI preparation attempted network or process execution")

    monkeypatch.setattr("socket.socket", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)


def cli(capsys, *args):
    status = main([str(a) for a in args])
    stdout = capsys.readouterr().out
    assert status == 0, stdout
    return json.loads(stdout)


def capture(tmp_path, capsys):
    # First is not the primary; third differs from the first ONLY by scheme.
    cases = [
        (SIDE + "/first", {"User-Agent": "A", "X-Primary": PRIMARY, "Referer": PLAIN + "/plain",
                           "X-Links": f'<{SIDE}/a>; rel="next", <{PRIMARY}/b>; rel="up"'}),
        (PRIMARY + "/second", {"user-agent": "B", "Origin": SIDE,
                               "Referer": PRIMARY + ":443/explicit"}),
        (PLAIN + "/third", {"Origin": SIDE, "Host": HOST + ":8443"}),
        (PRIMARY + "/fourth?q=recorded",
         {"X-Portal": SIDE + TAIL, **UNCHANGED, "X-Bound": "recorded"}),
    ]
    return import_cases(tmp_path, capsys, cases)


def import_cases(tmp_path, capsys, cases):
    entries = [{"request": {"method": "GET", "url": url, "headers": [
        {"name": name, "value": value} for name, value in headers.items()
    ]}, "response": {"status": 200}} for url, headers in cases]
    har = tmp_path / "synthetic.har"
    har.write_text(json.dumps({"log": {"entries": entries}}))
    ws = tmp_path / "ws"
    cli(capsys, "import", har, "--workspace", ws)
    return ws


def generate(tmp_path, capsys, ws, layout="default", *options):
    output = tmp_path / layout
    flags = () if layout == "default" else ("--host-layout", layout)
    result = cli(capsys, "generate", "--workspace", ws, "--target", "jmeter",
                 *flags, "--output", output, *options)
    assert result["data"]["targets"]["jmeter"]["status"] == "generated"
    return ET.parse(output / "jmeter/scenario.jmx")


def prop(node, name):
    return node.findtext(f"stringProp[@name='{name}']", "")


def udvs(tree):
    rows = tree.findall(".//TestPlan/elementProp[@name='TestPlan.user_defined_variables']"
                        "/collectionProp/elementProp")
    rows += tree.findall("./hashTree/hashTree/Arguments/collectionProp/elementProp")
    values = {prop(row, "Argument.name"): prop(row, "Argument.value") for row in rows}
    assert len(values) == len(rows)
    return values


def sampler_children(tree):
    return [(node, parent[i + 1]) for parent in tree.iter("hashTree")
            for i, node in enumerate(parent) if node.tag == "HTTPSamplerProxy"]


def address(node):
    return tuple(prop(node, "HTTPSampler." + key) for key in ("protocol", "domain", "port"))


def variable(expression):
    match = REF.fullmatch(expression)
    assert match, f"Expected an editable UDV reference, got {expression!r}"
    return match[1]


def service_keys(tree):
    values = udvs(tree)
    defaults, = tree.iter("ConfigTestElement")
    assert values[variable(prop(defaults, "HTTPSampler.contentEncoding"))].upper() == "UTF-8"
    samplers = [address(s) for s, _ in sampler_children(tree)]
    side, primary, plain, again = samplers
    assert primary == again == ("", "", "")
    main = tuple(map(variable, address(defaults)))
    # A secondary may inherit an identical field (e.g. protocol). Resolve it first.
    sides = [tuple(variable(ref) if ref else inherited
                   for ref, inherited in zip(row, main, strict=True))
             for row in (side, plain)]
    for (scheme, host, port), protocol, number in zip(
        [main, *sides], ("https", "https", "http"), (443, 8443, 8443), strict=True,
    ):
        assert values[scheme] == protocol and values[host] == HOST
        assert int(values[port] or (443 if protocol == "https" else 80)) == number
    # Independent services must be able to move to three different machines/ports.
    assert len({k[1] for k in (main, *sides)}) == len({k[2] for k in (main, *sides)}) == 3
    return main, *sides


def static_headers(branch):
    return {prop(row, "Header.name"): prop(row, "Header.value") for row in
            branch.findall("HeaderManager/collectionProp/elementProp")}


def assert_coordinated_edit(tree):
    values = udvs(tree)
    primary, side, plain = service_keys(tree)
    first, second, third, fourth = [static_headers(b) for _, b in sampler_children(tree)]
    base = tree.find("./hashTree/hashTree/Arguments[@testname='UDV — Base']")
    assert base is not None
    assert {prop(r, "Argument.name"): prop(r, "Argument.value")
            for r in base.findall("collectionProp/elementProp")} == {
                "encoding": "UTF-8", "userAgent": "A", "userAgent2": "B"}
    assert first["User-Agent"] == "${userAgent}" and second["user-agent"] == "${userAgent2}"
    assert {name: fourth[name] for name in UNCHANGED} == UNCHANGED
    assert "${mainPortSuffix}" in first["X-Primary"]
    assert REF.sub(lambda m: values[m[1]], second["Referer"]) == PRIMARY + ":443/explicit"

    # Change only a local copy of the declared UDV values. Evaluate bare UDV references,
    # not functions, scripts or JMeter expressions. The nested query remains captured data.
    edits = dict(values)
    for header, keys, initial, target, number, suffix in [
        (first["X-Primary"], primary, PRIMARY, "web.invalid", "8444", ""),
        (second["Origin"], side, SIDE, "api.invalid", "8081", ""),
        (first["Referer"], plain, PLAIN, "plain.invalid", "9090", "/plain"),
    ]:
        assert REF.sub(lambda m: values[m[1]], header) == initial + suffix
        scheme, host, port = keys
        protocol = "https" if values[scheme] == "http" else "http"
        edits.update({scheme: protocol, host: target, port: number})
        # Identify the declared suffix by its position, not by guessing a secondary alias.
        authority = header.removesuffix(suffix) if suffix else header
        suffix_ref = REF.findall(authority)[-1]
        if suffix_ref != port:
            assert suffix_ref not in keys
            edits[suffix_ref] = ":" + number
    for header, expected in [
        (first["X-Primary"], "http://web.invalid:8444"),
        (second["Origin"], "http://api.invalid:8081"),
        (third["Origin"], "http://api.invalid:8081"),
        (third["Host"], "plain.invalid:9090"),
        (second["Referer"], "http://web.invalid:8444/explicit"),
        (first["Referer"], "https://plain.invalid:9090/plain"),
        (first["X-Links"], '<http://api.invalid:8081/a>; rel="next", '
                           '<http://web.invalid:8444/b>; rel="up"'),
        (fourth["X-Portal"], "http://api.invalid:8081" + TAIL),
    ]:
        assert REF.sub(lambda m: edits[m[1]], header) == expected


def test_static_headers_follow_their_own_service_after_a_coordinated_edit(tmp_path, capsys):
    ws = capture(tmp_path, capsys)
    assert_coordinated_edit(generate(tmp_path, capsys, ws))


def test_implicit_and_explicit_default_ports_count_as_one_service_in_tie(tmp_path, capsys):
    # Counting raw authorities would incorrectly give the secondary the highest frequency.
    cases = [(origin + "/item", {}) for origin in (PRIMARY, SIDE, SIDE, PRIMARY + ":443")]
    ws = import_cases(tmp_path, capsys, cases)
    tree = generate(tmp_path, capsys, ws)
    first, second, third, fourth = [address(s) for s, _ in sampler_children(tree)]
    assert first == fourth == ("", "", "")
    assert second == third
    assert udvs(tree)[variable(second[2])] == "8443"


def config(node):
    return json.loads(base64.b64decode(prop(node, "parameters"), validate=True))


@pytest.mark.parametrize("authored", [False, True], ids=["scalar", "authored"])
def test_runtime_bindings_and_authored_source_survive_switch(tmp_path, capsys, authored):
    ws = capture(tmp_path, capsys)
    summary = cli(capsys, "summary", "--workspace", ws)
    entity = summary["data"]["entries"][-1]["id"]
    ops = [{"op": "upsert_variable", "variable": {
        "id": "token", "name": "token", "value_type": "string", "scope": "iteration",
        "reset": "iteration_start", "initialize": {"event": "iteration_start"},
        "source": {"kind": "external", "key": "INPUT", "initial_value": BOUND,
                   "allow_empty": False}, "purpose": "Synthetic", "sensitive": False,
    }}, {"op": "upsert_binding", "binding": {"id": "use", "variable_id": "token",
        "exchange_id": entity, "location": {"area": "request_header", "index": 1 + len(UNCHANGED)},
    }}, {"op": "upsert_binding", "binding": {"id": "use_query", "variable_id": "token",
        "exchange_id": entity, "location": {"area": "request_query", "index": 0},
    }}]
    if authored:
        declaration = {**block(entity), "runtime_abi": "scalar_body_v1",
                       "source": SOURCE, "outputs": []}
        ops.append({"op": "upsert_code_block", "block": declaration})
    cli(capsys, "changes", "apply", changes(tmp_path, entity, ops), "--workspace", ws)
    literal = generate(tmp_path, capsys, ws, "literal")
    alias_file = tmp_path / "names.json"
    alias_file.write_text(json.dumps({"schema_version": "1.0", "aliases": {SIDE: "visor"}}))
    tree = generate(tmp_path, capsys, ws, "default", "--udv-config", alias_file)
    assert_coordinated_edit(tree)
    side, _ = sampler_children(tree)[0]
    assert "visor" in variable(address(side)[1]).lower()

    def before_request(plan):
        _, branch = sampler_children(plan)[-1]
        pre, = branch.findall("JSR223PreProcessor")
        return config(pre)

    baseline, current = before_request(literal), before_request(tree)
    previous_headers = dict(baseline["request"]["headers"])
    current_headers = dict(current["request"]["headers"])
    assert current_headers["X-Bound"] == previous_headers["X-Bound"]
    assert "use" in json.dumps(current_headers["X-Bound"])
    assert udvs(tree)["INPUT"] == BOUND
    assert [prop(r, "Argument.name") for r in tree.findall(
        ".//TestPlan/elementProp[@name='TestPlan.user_defined_variables']/collectionProp/elementProp"
    )] == ["INPUT"]
    # The preparer must not restore captured literals over the switched Header Manager.
    # Each pair links a before-request config row to its final HeaderManager position.
    sampler, branch = sampler_children(tree)[-1]
    bound_rows = [tuple(map(int, pair.split(":"))) for pair in
                  prop(sampler, "Har2Load.runtime_header_rows").split(",")]
    manager = [node.text for node in branch.iterfind(".//stringProp[@name='Header.name']")]
    assert [(current["request"]["headers"][i][0], manager[j]) for i, j in bound_rows] == [
        ("X-Bound", "X-Bound")]
    # A stale full captured URL in the runtime path could override the native sampler
    # fields despite their correct XML. The unswitched query binding still belongs here.
    path = current["request"]["url"]["parts"]
    assert path[0] == "/fourth?q=" and path[1]["binding_id"] == "use_query"
    if authored:
        blocks = [b for node in tree.iter("JSR223Sampler")
                  for b in config(node).get("extensions", {}).get("blocks", [])]
        assert any(b.get("source") == SOURCE for b in blocks)
