"""Offline CLI acceptance tests for materializing a digest-pinned HAR step map."""

import hashlib
import json
import os
from decimal import Decimal

import pytest

from har2load.cli import main

FIRST = "01 · private-label-first"
SECOND = "02 · private-label-second"
PRIVATE = ("private-label", "private-file", "private-body", "private-host", "private-existing")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\r\n").encode()


def entry(second):
    return {
        "startedDateTime": f"2026-01-01T00:00:0{second}Z", "time": 5,
        "request": {"method": "GET", "url": f"https://private-host.invalid/{second}"},
        "response": {"status": 200, "content": {
            "text": "private-body\nΩ", "mimeType": "text/plain",
        }},
    }


@pytest.fixture
def inputs(tmp_path):
    # Source indices differ from chronology (3, 0, 1, 2). Import must see A/B/A/unassigned.
    entries = [entry(i) for i in (1, 2, 3, 0)]
    entries[0]["comment"] = ""
    entries[1]["comment"] = FIRST
    entries[2]["comment"] = None
    entries[2]["_extension"] = [1, True, None, {"text": "01"}]
    source = tmp_path / "private-file-source.har"
    record = {"log": {"entries": entries, "version": "1.2"}, "_precision": "decimal-token"}
    source.write_bytes(
        encode(record).replace(b'"decimal-token"', b"0.12345678901234567890123456789")
    )
    steps = tmp_path / "private-file-map.json"
    steps.write_bytes(encode({
        "schema_version": "1.0", "capture_sha256": digest(source.read_bytes()),
        "steps": [{"label": SECOND, "entries": [0]}, {"label": FIRST, "entries": [3, 1]}],
    }))
    return source, steps


def cli(capsys, *args, ok=True):
    code = main([str(arg) for arg in args])
    captured = capsys.readouterr()
    assert captured.err == ""
    if args[0] == "annotate":
        for marker in PRIVATE:
            assert marker not in captured.out
        assert str(args[1].parent) not in captured.out
    assert (code == 0) == ok, captured.out
    result = json.loads(captured.out)
    if not ok:
        assert result["status"] == "error" and result["diagnostics"]
    return result


def test_check_matches_private_output_and_preserves_every_other_value(inputs, tmp_path, capsys):
    source, steps = inputs
    raw, sidecar = source.read_bytes(), steps.read_bytes()
    args = ["annotate", source, "--steps", steps]
    check = cli(capsys, *args, "--check")["data"]
    assert set(tmp_path.iterdir()) == {source, steps}
    assert (source.read_bytes(), steps.read_bytes()) == (raw, sidecar)
    output = tmp_path / "private-file-output.har"
    old_mask = os.umask(0)
    try:
        write = cli(capsys, *args, "--output", output)["data"]
    finally:
        os.umask(old_mask)
    result = output.read_bytes()
    for data, performed in ((check, False), (write, True)):
        assert data["write_performed"] is performed
        assert data["capture_sha256"] == digest(raw)
        assert data["steps_sha256"] == digest(sidecar)
        assert data["output_sha256"] == digest(result)
        assert (data["entry_count"], data["step_count"], data["assigned_count"],
                data["changed_count"]) == (4, 2, 3, 2)
    assert (source.read_bytes(), steps.read_bytes()) == (raw, sidecar)
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0

    # Tag JSON numbers so a bool cannot compare equal to 0/1; do not round through float.
    def number(text):
        return ("number", Decimal(text))

    expected = json.loads(raw, parse_float=number, parse_int=number)
    for index, label in ((0, SECOND), (1, FIRST), (3, FIRST)):
        expected["log"]["entries"][index]["comment"] = label
    assert json.loads(result, parse_float=number, parse_int=number) == expected

    workspace = tmp_path / "workspace"
    cli(capsys, "import", output, "--workspace", workspace)
    view = cli(capsys, "inspect", "--workspace", workspace, "--section", "groups")
    groups = json.loads(view["data"]["content"])
    assert [g["name"] for g in groups[:3]] == [FIRST, SECOND, FIRST]
    assert len(groups) == 4


def expect_refusal(inputs, capsys):
    source, steps = inputs
    raw, sidecar = source.read_bytes(), steps.read_bytes()
    output = source.parent / "private-file-output.har"
    cli(capsys, "annotate", source, "--steps", steps, "--output", output, ok=False)
    assert set(source.parent.iterdir()) == {source, steps}
    assert (source.read_bytes(), steps.read_bytes()) == (raw, sidecar)


def test_cleanup_failure_reports_completed_publication(inputs, tmp_path, capsys, monkeypatch):
    source, steps = inputs
    args = ["annotate", source, "--steps", steps]
    expected = cli(capsys, *args, "--check")["data"]["output_sha256"]
    dest = tmp_path / "annotated.har"

    def fail_unlink(*args, **kwargs):
        raise OSError("private-file-staging")

    with monkeypatch.context() as patch:
        patch.setattr("har2load.private_output.os.unlink", fail_unlink)
        response = cli(capsys, *args, "--output", dest, ok=False)
    assert response["diagnostics"][0]["code"] == "ANNOTATION_CLEANUP_INCOMPLETE"
    assert digest(dest.read_bytes()) == expected


@pytest.mark.parametrize(("key", "value"), [
    ("schema_version", 1.0), ("schema_version", "1.1"), ("private-body-extra-key", "private-body"),
    ("steps", []), ("steps", {}), ("steps", [None]), ("capture_sha256", 0),
])
def test_step_map_requires_exact_top_level_schema(inputs, capsys, key, value):
    _, steps = inputs
    document = json.loads(steps.read_bytes())
    document[key] = value
    steps.write_bytes(encode(document))
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("key", ["schema_version", "capture_sha256", "steps"])
def test_required_map_keys_cannot_be_omitted(inputs, capsys, key):
    _, steps = inputs
    document = json.loads(steps.read_bytes())
    del document[key]
    steps.write_bytes(encode(document))
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("row", [
    {"label": FIRST}, {"entries": [3]},
    {"label": FIRST, "entries": [3], "private-body-extra-key": True},
    {"label": "", "entries": [3]}, {"label": " \t\n", "entries": [3]},
    {"label": 7, "entries": [3]}, {"label": FIRST, "entries": "3"},
    {"label": FIRST, "entries": [-1]}, {"label": FIRST, "entries": [4]},
    {"label": FIRST, "entries": [False]}, {"label": FIRST, "entries": [True]},
    {"label": FIRST, "entries": [3.0]}, {"label": FIRST, "entries": ["3"]},
    {"label": FIRST, "entries": [3, 3]},
])
def test_row_shape_label_and_original_indices_are_strict(inputs, capsys, row):
    _, steps = inputs
    document = json.loads(steps.read_bytes())
    document["steps"] = [row]
    steps.write_bytes(encode(document))
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize(("other_label", "index"), [(FIRST, 0), (SECOND, 3)])
def test_labels_and_assignments_must_be_unique_across_rows(inputs, capsys, other_label, index):
    _, steps = inputs
    document = json.loads(steps.read_bytes())
    document["steps"] = [
        {"label": FIRST, "entries": [3]}, {"label": other_label, "entries": [index]},
    ]
    steps.write_bytes(encode(document))
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("comment", ["private-existing", " ", None, False, 0, [], {}])
def test_conflict_at_last_assignment_refuses_whole_map(inputs, capsys, comment):
    source, steps = inputs
    capture = json.loads(source.read_bytes())
    capture["log"]["entries"][1]["comment"] = comment
    source.write_bytes(encode(capture))
    document = json.loads(steps.read_bytes())
    document["capture_sha256"] = digest(source.read_bytes())
    steps.write_bytes(encode(document))
    cli(capsys, "annotate", source, "--steps", steps, "--check", ok=False)
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("case", ["stale-raw-bytes", "uppercase", "short", "nonhex"])
def test_pin_is_exact_lowercase_digest_of_raw_input(inputs, capsys, case):
    source, steps = inputs
    document = json.loads(steps.read_bytes())
    pin = document["capture_sha256"]
    if case == "stale-raw-bytes":
        source.write_bytes(source.read_bytes() + b"\n")
    else:
        document["capture_sha256"] = {"uppercase": pin.upper(), "short": pin[:-1],
                                      "nonhex": "z" + pin[1:]}[case]
        steps.write_bytes(encode(document))
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("case", ["utf16", "invalid-utf8", "malformed-json", "not-object"])
def test_step_map_requires_utf8_json_object(inputs, capsys, case):
    _, steps = inputs
    raw = steps.read_bytes()
    steps.write_bytes({
        "utf16": raw.decode().encode("utf-16"),
        "invalid-utf8": raw.replace(b"private-label", b"private-label\xff"),
        "malformed-json": raw[:-5],
        "not-object": b'["private-body"]',
    }[case])
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("raw", [
    b'{"private-body":', b'{"log":{"entries":"private-body"}}',
    b'{"log":{"entries":[{},{},{},"private-body"]}}',
])
def test_invalid_har_or_non_object_assignment_never_publishes(inputs, capsys, raw):
    source, steps = inputs
    source.write_bytes(raw)
    document = json.loads(steps.read_bytes())
    document["capture_sha256"] = digest(raw)
    steps.write_bytes(encode(document))
    expect_refusal(inputs, capsys)


@pytest.mark.parametrize("case", ["existing", "source", "map", "live-link", "dangling-link"])
def test_destination_must_be_new_and_cannot_be_a_symlink(inputs, tmp_path, capsys, case):
    source, steps = inputs
    original = source.read_bytes(), steps.read_bytes()
    output = tmp_path / "private-file-output.har"
    target = tmp_path / "private-file-target.har"
    sentinel = b"private-existing"
    if case == "existing":
        output.write_bytes(sentinel)
    elif case == "source":
        output = source
    elif case == "map":
        output = steps
    else:
        if case == "live-link":
            target.write_bytes(sentinel)
        output.symlink_to(target)
    cli(capsys, "annotate", source, "--steps", steps, "--output", output, ok=False)
    assert (source.read_bytes(), steps.read_bytes()) == original
    if case == "existing":
        assert output.read_bytes() == sentinel
    if case.endswith("-link"):
        assert output.readlink() == target
        if case == "live-link":
            assert target.read_bytes() == sentinel
        else:
            assert not target.exists()


@pytest.mark.parametrize("case", ["no-mode", "both-modes", "no-map"])
def test_step_map_and_exactly_one_mode_are_required(inputs, tmp_path, capsys, case):
    source, steps = inputs
    output = tmp_path / "private-file-output.har"
    options = {"no-mode": ["--steps", steps], "no-map": ["--output", output],
               "both-modes": ["--steps", steps, "--check", "--output", output]}
    cli(capsys, "annotate", source, *options[case], ok=False)
    assert set(tmp_path.iterdir()) == {source, steps}
