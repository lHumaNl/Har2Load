"""Default offline differential tests; skipped only when Node is unavailable."""

import codecs
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "tests/fixtures/record_annotation_driver.mjs"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="annotation parity requires Node.js")

# Distinct synthetic canaries for file paths, body content, existing comments and labels.
PRIVATE = (b"secret-file", b"secret-body", b"secret-comment", b"secret-label")
BASE = b'{"log":{"entries":[{"body":"secret-body"},{}]}}'
ROW = b'{"label":"secret-label","entries":[0]}'


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def step_map(raw, rows=ROW):
    # Deliberately noncanonical field order, escaped member spellings and trailing whitespace.
    return (rb'{"st\u0065ps":[' + rows + b'],"capture_sha256":"' + sha256(raw).encode()
            + b'","schema_version":"1.0"}\r\n')


def run(runtime, directory, raw, sidecar, output, *, refuse=None):
    source, steps = directory / "secret-file.har", directory / "secret-file.map"
    if not source.exists():
        source.write_bytes(raw)
        steps.write_bytes(sidecar)
    assert (source.read_bytes(), steps.read_bytes()) == (raw, sidecar)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if runtime == "python":
        cmd = [sys.executable, "-m", "har2load", "annotate", source, "--steps", steps,
               "--output", output]
        env["PYTHONPATH"] = str(ROOT / "src")
    else:
        cmd = [NODE, DRIVER, source, steps, output]
    # A restrictive inherited mask must not hide a world-readable publication default.
    reply = subprocess.run(cmd, cwd=directory, env=env, capture_output=True, timeout=30,
                           umask=0 if os.name == "posix" else -1)
    assert (source.read_bytes(), steps.read_bytes()) == (raw, sidecar)
    for marker in (*PRIVATE, os.fsencode(directory)):
        assert marker not in reply.stdout + reply.stderr
    assert not reply.stderr, reply.stderr
    if runtime == "python":
        assert (reply.returncode != 0) == bool(refuse), reply.stdout
        payload = json.loads(reply.stdout)
        if refuse:
            assert payload["status"] == "error"
        else:
            return payload["data"]
    else:
        # A broken import or crashing driver is not a successful refusal.
        assert reply.returncode == 0, reply.stdout
        payload = json.loads(reply.stdout)
        if refuse:
            assert payload.get("refused") == refuse, payload
        else:
            return payload["metadata"]
    return None


def assert_success(directory, raw, sidecar, expected, *, counts):
    entries, steps, assigned, changed = counts
    metadata = {
        "capture_sha256": sha256(raw), "steps_sha256": sha256(sidecar),
        "output_sha256": sha256(expected), "entry_count": entries, "step_count": steps,
        "assigned_count": assigned, "changed_count": changed,
    }
    for runtime in ("python", "node"):
        output = directory / f"secret-file-{runtime}.har"
        actual = run(runtime, directory, raw, sidecar, output)
        assert {k: actual[k] for k in metadata} == metadata
        assert all(type(actual[k]) is int for k in metadata if k.endswith("_count"))
        assert output.read_bytes() == expected
        if os.name == "posix":
            assert output.stat().st_mode & 0o077 == 0
    assert len(list(directory.iterdir())) == 4  # only inputs and the two private derived HARs


def test_edits_only_assigned_entry_spans(tmp_path):
    # Real byte offsets differ from both Unicode code-point offsets and UTF-16 offsets.
    prefix = codecs.BOM_UTF8 + (
        r'{"before":{"log":{"entries":[{}]},"text":"🪶 \"entries\":[{\"comment\":1}] }"},'
        r'"l\u006fg":{"pre":[{"entri\u0065s":[]}],"entr\u0069es":['
    ).encode() + b"\r\n"
    tail = (b'],"huge":' + b"9" * 250 + b',"exp":-1.000000000000000001e+00999}}\r\n')
    first = rb'{ "request":{"body":"secret-body","comment":"nested"}, "v":-0 }'
    empty = rb'{"before":"} \"comment\": \"\"", "c\u006fmment" : "" }'
    unchanged = rb'{"comment":"\u0053ame\/\ud83e\udeb6"}'
    unassigned = b'{"comment":null,"tail":[{},[]]}'
    entries = [first, empty, unchanged, b"{ \t}", unassigned]
    raw = prefix + b",\r\n".join(entries) + tail
    rows = (rb'{"entries":[3,0],"l\u0061bel":"secret-label \"q\"\\ \u0412\u0445\u043e\u0434'
            rb'\ud83e\udeb6"},'
            rb'{"entries":[2],"label":"Same/\ud83e\udeb6"},'
            rb'{"entries":[1],"label":"Replace\/empty"}')
    # Explicit byte oracle, not a parsed-object comparison or either implementation's renderer.
    member = r'"comment":"secret-label \"q\"\\ Вход🪶"'.encode()
    edited = [
        b"{" + member + b"," + first[1:],
        rb'{"before":"} \"comment\": \"\"", "c\u006fmment" : "Replace/empty" }',
        unchanged, b"{" + member + b" \t}", unassigned,
    ]
    expected = prefix + b",\r\n".join(edited) + tail
    assert_success(tmp_path, raw, step_map(raw, rows), expected, counts=(5, 3, 4, 3))


def test_noop_preserves_escaped_value_and_digest(tmp_path):
    raw = codecs.BOM_UTF8 + rb'{"log":{"entries":[{"comment":"\u0073ecret-label"}]}}' + b"\r\n"
    assert_success(tmp_path, raw, step_map(raw), raw, counts=(1, 1, 1, 0))


def test_label_limit_counts_unicode_code_points(tmp_path):
    raw = b'{"log":{"entries":[{}]}}'
    label = "🪶".encode() * 256
    expected = raw.replace(b"[{}]", b'[{"comment":"' + label + b'"}]')
    rows = ROW.replace(b"secret-label", label).replace(b"[0]", b"[-0]")
    assert_success(tmp_path, raw, step_map(raw, rows), expected, counts=(1, 1, 1, 1))


@pytest.mark.parametrize(("raw", "rows"), [
    pytest.param(BASE, ROW.replace(b"[0]", token), id=name)
    for name, token in (
        ("duplicate-index", b"[0,0]"), ("out-of-range", b"[2]"), ("negative", b"[-1]"),
        ("bool", b"[false]"), ("string", b'["0"]'), ("decimal", b"[0.0]"),
        ("exponent", b"[1e0]"), ("underflow", b"[1e-9999]"),
    )
] + [
    pytest.param(BASE, ROW + b',{"label":"other","entries":[0]}', id="overlapping-steps"),
    pytest.param(BASE, ROW + rb',{"label":"secret-\u006cabel","entries":[1]}', id="repeat-label"),
    pytest.param(BASE, ROW.replace(b'"label":', rb'"la\u0062el":"a","label":'), id="map-dupe-key"),
    pytest.param(BASE, ROW.replace(b"secret-label", rb"\ud800"), id="surrogate-label"),
    pytest.param(BASE, ROW.replace(b"secret-label", "🪶".encode() * 257), id="overlong-label"),
    pytest.param(BASE.replace(b"{}]", rb'{"x":{"z":0,"\u007a":1}}]'), ROW, id="har-dupe-key"),
    pytest.param(BASE.replace(b"{}]", b'{"comment":"secret-comment"}]'),
                 ROW.replace(b"[0]", b"[0,1]"), id="late-conflict"),
    pytest.param(BASE.replace(b"{}]", b'{"comment":false}]'),
                 ROW.replace(b"[0]", b"[0,1]"), id="late-non-string"),
])
def test_invalid_input_never_publishes(tmp_path, raw, rows):
    assert_refused(tmp_path, raw, step_map(raw, rows))


def assert_refused(directory, raw, sidecar):
    for runtime in ("python", "node"):
        run(runtime, directory, raw, sidecar, directory / "secret-file-out.har", refuse="render")
        assert {p.name for p in directory.iterdir()} == {"secret-file.har", "secret-file.map"}


def test_digest_is_of_original_bytes_not_parsed_json(tmp_path):
    assert_refused(tmp_path, BASE + b"\n", step_map(BASE))


@pytest.mark.parametrize("kind", ["har-invalid-utf8", "map-invalid-utf8", "map-with-bom"])
def test_encoding_is_not_silently_repaired(tmp_path, kind):
    raw = BASE.replace(b"secret-body", b"secret-body\xff") if kind == "har-invalid-utf8" else BASE
    sidecar = step_map(raw)
    if kind == "map-invalid-utf8":
        sidecar = sidecar.replace(b"secret-label", b"secret-label\xff")
    elif kind == "map-with-bom":
        # The Python map reader takes UTF-8 JSON text, unlike the BOM-aware HAR reader.
        sidecar = codecs.BOM_UTF8 + sidecar
    assert_refused(tmp_path, raw, sidecar)


@pytest.mark.parametrize("kind", ["existing", "live-link", "dangling-link"])
def test_no_clobber_preserves_destination_and_target(tmp_path, kind):
    output = tmp_path / "secret-file-out.har"
    target = tmp_path / "secret-file-target.har"
    sentinel = b"secret-comment original"
    if kind == "existing":
        output.write_bytes(sentinel)
    else:
        if kind == "live-link":
            target.write_bytes(sentinel)
        output.symlink_to(target)
    original_names = set(tmp_path.iterdir())
    for runtime in ("python", "node"):
        run(runtime, tmp_path, BASE, step_map(BASE), output, refuse="publish")
        if kind != "existing":
            assert output.readlink() == target
        if kind == "dangling-link":
            assert not target.exists()
        else:
            assert output.read_bytes() == sentinel
        assert set(tmp_path.iterdir()) == original_names | {
            tmp_path / "secret-file.har", tmp_path / "secret-file.map",
        }
