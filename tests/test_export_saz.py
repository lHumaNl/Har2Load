"""Offline contract of the private, decoded Fiddler review copy; no native viewer."""

import base64
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from email.parser import BytesHeaderParser
from zipfile import ZipFile

import pytest

from har2load.cli import main

HOST = "private-room.invalid"
LABELS = ("Открыть <зал> & этаж", "Choisir été", "招待", "إرسال", "Δοκιμή", "確認 ✓", "끝")
PATHS = ("/room", "/api/room", "/ping", "/asset.js", "/invite", "/join", "/poll",
         "/save", "/analytics", "/done")
JSON_BODY = '{"private-body":"зал ✓"}'.encode()
# Standalone 1x1 PNG; archive bytes must match the image, not its HAR text.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQSTkBAAHQAUHAZ3dk"
    "AAAAAElFTkSuQmCC"
)
TIMERS = set("""
    ClientConnected ClientBeginRequest GotRequestHeaders ClientDoneRequest
    GatewayTime DNSTime TCPConnectTime HTTPSHandshakeTime ServerConnected FiddlerBeginRequest
    ServerGotRequest ServerBeginResponse GotResponseHeaders ServerDoneResponse
    ClientBeginResponse ClientDoneResponse
""".split())


def entry(index, scheme="http"):
    # Reverse chronological ordering so a timestamp sort would be observable.
    return {
        "startedDateTime": f"2026-03-01T10:00:{59 - index:02d}.000Z", "time": 9,
        "timings": {"send": 1, "wait": 5, "receive": 3},
        "request": {
            "httpVersion": "HTTP/1.1", "method": "GET",
            "url": f"{scheme}://{HOST}{PATHS[index]}?ticket=private-query",
            "headers": [{"name": "X-Review", "value": "private-header"}],
            "queryString": [{"name": "ticket", "value": "private-query"}], "cookies": [],
            "headersSize": -1, "bodySize": 0,
        },
        "response": {
            "httpVersion": "HTTP/1.1", "status": 200, "statusText": "OK",
            "headers": [{"name": "Content-Type", "value": "text/plain"}],
            "content": {"mimeType": "text/plain", "size": 0, "text": ""},
            "cookies": [], "headersSize": -1, "bodySize": 0, "redirectURL": "",
        }, "cache": {},
    }


def save(tmp_path, rows):
    source = tmp_path / "private-file-room.har"
    value = {"log": {"version": "1.2", "creator": {"name": "fixture", "version": "1"},
                     "entries": rows}}
    source.write_bytes((json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode())
    return source


def run(capsys, source, *mode, ok=True, usage=False):
    rc = main(["export", "saz", str(source), *map(str, mode)])
    stdout, stderr = capsys.readouterr()
    result = json.loads(stdout)
    # Check decoded JSON too: ASCII escaping is not redaction.
    visible = stderr + stdout + json.dumps(result, ensure_ascii=False)
    for private in (str(source.parent), "private-file", HOST, "private-query",
                    "private-header", "private-body", "private-invalid", *LABELS):
        assert private not in visible
    assert stderr == ""
    assert (rc == 0) is ok, result
    if not usage:
        assert result["operation"] == "export.saz"
    if not ok:
        assert result["status"] == "error" and result["diagnostics"]
    return result["data"] if ok else result


def message(raw):
    head, body = raw.split(b"\r\n\r\n", 1)
    line, _, fields = head.partition(b"\r\n")
    return line.decode("ascii"), BytesHeaderParser().parsebytes(fields), body


def sessions(archive, count):
    names = archive.namelist()
    assert len(set(names)) == len(names)
    requests = sorted(n for n in names if n.startswith("raw/") and n.endswith("_c.txt"))
    assert len(requests) == count
    expected = {name.removesuffix("_c.txt") + suffix for name in requests
                for suffix in ("_c.txt", "_s.txt", "_m.xml")}
    assert {n for n in names if n.startswith("raw/") and not n.endswith("/")} == expected
    rows = []
    for index, name in enumerate(requests, 1):
        match = re.fullmatch(r"raw/([0-9]{2,})_c\.txt", name)
        assert match and int(match[1]) == index
        prefix = name.removesuffix("_c.txt")
        rows.append((message(archive.read(name)), message(archive.read(prefix + "_s.txt")),
                     ET.fromstring(archive.read(prefix + "_m.xml"))))
    return rows


def test_params_only_opt_in_marks_custom_not_comment_or_http(tmp_path, capsys):
    rows = [entry(0), entry(1)]
    rows[0]["comment"] = rows[1]["comment"] = LABELS[0]
    fields = [{"name": "a", "value": "a +"}, {"name": "a", "value": "é"}, {"name": "z",
              "value": ""}]
    body = b"a=a+%2B&a=%C3%A9&z="
    req = rows[1]["request"]
    req.update(method="POST", bodySize=len(body),
               postData={"mimeType": "application/x-www-form-urlencoded", "params": fields})
    source = save(tmp_path, rows)
    original = source.read_bytes()
    dest = tmp_path / "marked.saz"
    run(capsys, source, "--check", ok=False)
    flag = "--reconstruct-forms"
    check = run(capsys, source, flag, "--check")
    result = run(capsys, source, flag, "--output", dest)
    assert check["output_sha256"] == result["output_sha256"] and source.read_bytes() == original
    with ZipFile(dest) as z:
        assert json.loads(z.read("har2load-review.json"))["reconstructed_form_indices"] == [1]
        for i, (request, _, meta) in enumerate(sessions(z, 2)):
            flags = {f.get("N"): f.get("V") for f in meta.iter("SessionFlag")}
            assert flags["ui-comments"] == LABELS[0] and flags["ui-color"] == "Red"
            if i:
                assert flags["ui-customcolumn"] == "Request body reconstructed from HAR form fields"
                assert request[2] == body and "ui-customcolumn" not in request[1]
            else:
                assert "ui-customcolumn" not in flags


def test_capture_review_marks_gaps_without_changing_har_or_dropping_sessions(tmp_path, capsys):
    rows = [entry(i) for i in range(3)]
    for row in rows:
        row["comment"] = LABELS[0]
    rows[0]["response"].update(status=302, statusText="Found", bodySize=120,
                               content={"size": -1}, headers=[
                                   {"name": "Location", "value": "/next"},
                                   {"name": "Content-Length", "value": "120"},
                               ])
    rows[1]["response"].update(status=-1, statusText="", bodySize=-1, headers=[],
                               _failureText="private-body", content={"size": -1,
                                                                     "mimeType": "x-unknown"})
    source = save(tmp_path, rows)
    original = source.read_bytes()
    dest = tmp_path / "review.saz"
    assert run(capsys, source, "--check", ok=False)["diagnostics"][0]["code"] == "SAZ_RESPONSE_BODY"
    flag = "--capture-review"
    data = run(capsys, source, flag, "--check")
    assert not dest.exists() and data["missing_response_count"] == 1
    written = run(capsys, source, flag, "--output", dest)
    assert written["output_sha256"] == data["output_sha256"] == hashlib.sha256(
        dest.read_bytes()).hexdigest()
    assert source.read_bytes() == original
    assert written["entry_count"] == 3 and written["missing_response_body_count"] == 1
    with ZipFile(dest) as z:
        review = json.loads(z.read("har2load-review.json"))
        assert review["representation"] == "capture_review_v1"
        assert review["missing_response_indices"] == [1]
        assert review["missing_response_body_indices"] == [0]
        assert "response_unavailable" in review["issues_by_entry"][1]["codes"]
        assert review["issues_by_entry"][1]["index"] == 1
        assert b"Location: /next\r\n" in z.read("raw/01_s.txt")
        assert z.read("raw/02_s.txt") == b""
        metadata = ET.fromstring(z.read("raw/02_m.xml"))
        flags = {f.get("N"): f.get("V") for f in metadata.iter("SessionFlag")}
        assert flags["ui-comments"] == LABELS[0] and flags["ui-color"] == "Red"
        assert flags["har2load.response-status"] == "unavailable"
        assert "response" in flags["ui-customcolumn"].lower()
        timers = metadata.find("SessionTimers").attrib
        assert timers["ClientBeginRequest"].startswith(rows[1]["startedDateTime"][:19])
        for field in ("ServerBeginResponse", "GotResponseHeaders", "ServerDoneResponse",
                      "ClientBeginResponse", "ClientDoneResponse"):
            assert timers[field] == "0001-01-01T00:00:00.0000000"
        assert message(z.read("raw/03_s.txt"))[0] == "HTTP/1.1 200 OK"


def test_capture_review_does_not_opt_in_to_request_reconstruction(tmp_path, capsys):
    row = entry(0)
    row["request"].update(method="POST", bodySize=3, postData={
        "mimeType": "application/x-www-form-urlencoded", "params": [{"name": "a", "value": "b"}],
    })
    source = save(tmp_path, [row])
    assert run(capsys, source, "--capture-review", "--check", ok=False)[
        "diagnostics"][0]["code"] == "SAZ_REQUEST_BODY"
    data = run(capsys, source, "--capture-review", "--reconstruct-forms", "--check")
    assert data["reconstructed_form_count"] == 1 and data["review_issue_entry_count"] == 0


def test_unknown_mime_body_gap_and_zero_transfer_nonempty_chunked_are_indexed(tmp_path, capsys):
    a, b = entry(0), entry(1)
    a["response"].update(content={"size": -1, "mimeType": "x-unknown"}, headers=[], bodySize=-1)
    b["response"].update(content={"size": 1, "mimeType": "text/plain", "text": "a"},
                         headers=[{"name": "Transfer-Encoding", "value": "chunked"}], bodySize=0)
    out = tmp_path / "gaps.saz"
    run(capsys, save(tmp_path, [a, b]), "--capture-review", "--output", out)
    with ZipFile(out) as z:
        report = json.loads(z.read("har2load-review.json"))
        assert report["missing_response_body_indices"] == [0]
        assert report["issues_by_entry"] == [
            {"index": 0, "codes": ["response_body_unavailable"]},
            {"index": 1, "codes": ["response_body_size_ignored"]},
        ]
        line, fields, body = message(z.read("raw/01_s.txt"))
        assert line == "HTTP/1.1 200 OK" and fields["X-Har2Load-Body-Status"] == "unavailable"
        assert "Content-Type" not in fields and body == b""
        assert message(z.read("raw/02_s.txt"))[2] == b"a"


@pytest.mark.parametrize("case", ["multipart", "file", "null", "size", "charset", "conflict",
                                  "empty_chunked"])
def test_form_reconstruction_fails_closed(tmp_path, capsys, case):
    row = entry(0)
    req = row["request"]
    post = {"mimeType": "application/x-www-form-urlencoded",
            "params": [{"name": "a", "value": "b"}]}
    req.update(method="POST", bodySize=3, postData=post)
    if case == "multipart":
        post["mimeType"] = "multipart/form-data; boundary=b"
    elif case == "file":
        post["params"][0]["fileName"] = "private-file"
    elif case == "null":
        post["text"] = None
    elif case == "size":
        req["bodySize"] = 4
    elif case == "charset":
        post["mimeType"] += ";charset=latin1"
    elif case == "empty_chunked":
        req["headers"].append({"name": "Transfer-Encoding", "value": "chunked"})
        req["bodySize"] = 0
    else:
        post["text"] = "x=y"
    source = save(tmp_path, [row])
    dest = tmp_path / "no.saz"
    for mode in [("--check",), ("--output", dest)]:
        err = run(capsys, source, "--reconstruct-forms", *mode, ok=False)
        assert "Entry #0" in err["diagnostics"][0]["message"] and not dest.exists()


def test_full_room_review_keeps_order_labels_and_unknown_body(tmp_path, capsys):
    # Unassigned, static, polling and third-party rows must not be dropped.
    labels = [LABELS[0], LABELS[1], LABELS[0], None, *LABELS[2:6], "  ", LABELS[6]]
    colors = ["Red", "Blue", "Red", None, "Gold", "Green", "Orange", "Purple", None, "Red"]
    entries = [entry(i) for i in range(len(labels))]
    for row, label in zip(entries, labels, strict=True):
        if label is not None:
            row["comment"] = label
    entries[1]["request"].update(method="POST", bodySize=len(JSON_BODY), postData={
        "mimeType": "application/json", "text": JSON_BODY.decode(),
    })
    entries[1]["request"]["headers"].append({"name": "Content-Type", "value": "application/json"})
    entries[8]["request"]["url"] = entries[8]["request"]["url"].replace(HOST, "stats.invalid")
    missing = 6
    entries[missing]["response"].update(
        bodySize=-1, content={"size": -1, "mimeType": "text/plain"},
    )
    source = save(tmp_path, entries)
    original = source.read_bytes()
    check = run(capsys, source, "--check")
    assert set(tmp_path.iterdir()) == {source}
    assert source.read_bytes() == original
    output = tmp_path / "private-file-review.saz"
    old_mask = os.umask(0)
    try:
        written = run(capsys, source, "--output", output)
    finally:
        os.umask(old_mask)
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0
    second = tmp_path / "private-file-second.saz"
    repeated = run(capsys, source, "--output", second)
    assert output.read_bytes() == second.read_bytes()
    assert source.read_bytes() == original
    for data, performed in ((check, False), (written, True), (repeated, True)):
        assert data["write_performed"] is performed
        assert data["capture_sha256"] == hashlib.sha256(original).hexdigest()
        assert data["output_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
        assert (data["entry_count"], data["step_count"], data["missing_response_body_count"]) == (
            10, 7, 1,
        )

    with ZipFile(output) as archive:
        report = json.loads(archive.read("har2load-review.json"))
        assert report["missing_response_body_indices"] == [missing]
        for i, (request, response, meta) in enumerate(sessions(archive, len(entries))):
            line, headers, body = request
            assert f"{PATHS[i]}?ticket=private-query " in line
            assert headers["X-Review"] == "private-header"
            if i == 1:
                assert line.startswith("POST ") and body == JSON_BODY
            assert response[0].startswith("HTTP/1.1 200")
            assert response[1].get("X-Har2Load-Body-Status") == (
                "unavailable" if i == missing else None
            )
            assert meta.tag == "Session"
            assert int(meta.attrib["SID"]) == i + 1
            assert not int(meta.attrib["BitFlags"], 16) & 1  # IsHTTPS
            timers = meta.find("SessionTimers")
            assert timers is not None and TIMERS <= timers.attrib.keys()
            assert all(timers.attrib[name] for name in TIMERS)
            flags = {f.attrib["N"]: f.attrib["V"] for f in meta.findall("SessionFlags/SessionFlag")}
            assert not any("strike" in key.lower() for key in flags)
            if colors[i] is None:
                assert "ui-color" not in flags and "ui-backcolor" not in flags
            else:
                assert flags["ui-comments"] == labels[i]
                assert flags["ui-color"].casefold() == colors[i].casefold()
                assert flags["ui-bold"] == "user-marked"


def test_https_review_has_decoded_json_and_image_with_matching_framing(tmp_path, capsys):
    rows = [entry(i, "https") for i in range(2)]
    for row, mime, body in zip(rows, ("application/json", "image/png"), (JSON_BODY, PNG),
                               strict=True):
        row["response"].update(bodySize=-1, headers=[{"name": "Content-Type", "value": mime}],
                               content={"size": len(body), "mimeType": mime})
    # This producer already decoded gzip and removed chunk framing before storing text.
    rows[0]["response"]["headers"] += [{"name": "Content-Encoding", "value": "gzip"},
                                       {"name": "Transfer-Encoding", "value": "chunked"}]
    rows[0]["response"]["content"]["text"] = JSON_BODY.decode()
    rows[1]["response"]["content"].update(text=base64.b64encode(PNG).decode(), encoding="base64")
    source = save(tmp_path, rows)
    original = source.read_bytes()
    output = tmp_path / "private-file-https.saz"
    assert run(capsys, source, "--output", output)["missing_response_body_count"] == 0
    assert source.read_bytes() == original
    with ZipFile(output) as archive:
        for i, (req, resp, meta) in enumerate(sessions(archive, 2)):
            assert int(meta.attrib["BitFlags"], 16) & 1
            assert rows[i]["request"]["url"] in req[0]
            _, headers, payload = resp
            assert payload == (JSON_BODY, PNG)[i]
            assert headers.get_content_type() == ("application/json", "image/png")[i]
            assert headers.get_all("Content-Length") == [str(len(payload))]
            for name in ("Content-Encoding", "Transfer-Encoding", "X-Har2Load-Body-Status"):
                assert name not in headers


@pytest.mark.parametrize(("path", "invalid"), [
    (("startedDateTime",), "private-invalid-date"),
    (("time",), "private-invalid-duration"),
    (("timings", "wait"), "private-invalid-timing"),
    (("comment",), "private-invalid\ufffe"),
    (("request", "headers", 0, "value"), "private-invalid\r\nInjected: yes"),
    (("response", "statusText"), "private-invalid\nInjected: yes"),
    (("request", "url"), "ftp://private-room.invalid/private-invalid"),
    (("response", "content"), {"mimeType": "image/png", "size": 1, "text": "!private-invalid!",
                               "encoding": "base64"}),
])
def test_incompatible_final_row_refuses_whole_archive(tmp_path, capsys, path, invalid):
    rows = [entry(0), entry(1)]
    obj = rows[-1]
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = invalid
    source = save(tmp_path, rows)
    original = source.read_bytes()
    output = tmp_path / "private-file-refused.saz"
    for mode in (("--check",), ("--output", output)):
        run(capsys, source, *mode, ok=False)
        assert set(tmp_path.iterdir()) == {source}
        assert source.read_bytes() == original


@pytest.mark.parametrize("raw", [b'{"private-invalid":', b'{"log":{"entries":"private-invalid"}}'])
def test_invalid_capture_never_creates_archive(tmp_path, capsys, raw):
    source = tmp_path / "private-file-invalid.har"
    source.write_bytes(raw)
    run(capsys, source, "--output", tmp_path / "private-file-refused.saz", ok=False)
    assert set(tmp_path.iterdir()) == {source}
    assert source.read_bytes() == raw


@pytest.mark.parametrize("kind", ["existing", "source", "dangling-link"])
def test_exclusive_destination_never_replaces_files(tmp_path, capsys, kind):
    source = save(tmp_path, [entry(0)])
    original = source.read_bytes()
    output = tmp_path / "private-file-review.saz"
    target = tmp_path / "private-file-target"
    if kind == "existing":
        output.write_bytes(b"retain this archive")
    elif kind == "source":
        output = source
    else:
        try:
            output.symlink_to(target)
        except OSError:
            pytest.skip("symlink creation unavailable")
    before = set(tmp_path.iterdir())
    run(capsys, source, "--output", output, ok=False)
    assert set(tmp_path.iterdir()) == before
    assert source.read_bytes() == original
    if kind == "existing":
        assert output.read_bytes() == b"retain this archive"
    if kind == "dangling-link":
        assert output.is_symlink() and output.readlink() == target and not target.exists()


@pytest.mark.parametrize("both", [False, True])
def test_exactly_one_mode_required(tmp_path, capsys, both):
    source = save(tmp_path, [entry(0)])
    mode = ("--output", tmp_path / "private-file-unused.saz", "--check") if both else ()
    result = run(capsys, source, *mode, ok=False, usage=True)
    assert result["diagnostics"][0]["code"] == "CLI_ARGUMENT_ERROR"
    assert set(tmp_path.iterdir()) == {source}


def test_all_missing_body_indices_available_but_console_summary_is_bounded(tmp_path, capsys):
    rows = [entry(0) for _ in range(40)]
    for row in rows:
        row["response"].update(bodySize=-1, content={"size": -1, "mimeType": "text/plain"})
    output = tmp_path / "gap.saz"
    result = run(capsys, save(tmp_path, rows), "--output", output)
    assert result["missing_response_body_count"] == 40
    assert result["first_missing_response_body_indices"] == list(range(32))
    with ZipFile(output) as z:
        assert json.loads(z.read("har2load-review.json"))["missing_response_body_indices"] == list(
            range(40))


@pytest.mark.parametrize("limit", ["MAX_ENTRIES", "MAX_MEMBER_TOTAL"])
@pytest.mark.parametrize("flags", [(), ("--capture-review",)])
def test_limits_never_publish_truncated_archive(tmp_path, capsys, monkeypatch, limit, flags):
    monkeypatch.setattr(f"har2load.saz_export.{limit}", 1)
    source = save(tmp_path, [entry(0), entry(1)])
    result = run(capsys, source, *flags, "--output", tmp_path/"no.saz", ok=False)
    assert result["diagnostics"][0]["code"] in ("SAZ_ENTRY_LIMIT", "SAZ_OUTPUT_LIMIT")
    assert set(tmp_path.iterdir()) == {source}


def test_saz_publication_cleanup_failure_is_not_a_retry_signal(tmp_path, capsys, monkeypatch):
    source, dest = save(tmp_path, [entry(0)]), tmp_path / "published.saz"
    expected = run(capsys, source, "--check")["output_sha256"]

    def fail(_):
        raise OSError("private-file")

    with monkeypatch.context() as patch:
        patch.setattr("har2load.private_output.os.unlink", fail)
        error = run(capsys, source, "--output", dest, ok=False)
    assert error["diagnostics"][0]["code"] == "SAZ_CLEANUP_INCOMPLETE"
    assert hashlib.sha256(dest.read_bytes()).hexdigest() == expected


def test_derived_timers_normalize_offset_cross_midnight_and_do_not_double_count_ssl(
    tmp_path, capsys,
):
    row = entry(0, "https")
    row.update(startedDateTime="2026-03-02T00:59:59.998+01:00", time=8,
               timings={"dns": 1, "connect": 4, "ssl": 3, "send": 1, "wait": 1, "receive": 1})
    dest = tmp_path / "time.saz"
    run(capsys, save(tmp_path, [row]), "--output", dest)
    with ZipFile(dest) as z:
        (session,) = sessions(z, 1)
        t = session[2].find("SessionTimers").attrib
        assert t["ClientBeginRequest"] == "2026-03-01T23:59:59.998+00:00"
        assert t["ClientDoneResponse"] == "2026-03-02T00:00:00.006+00:00"
        assert t["HTTPSHandshakeTime"] == "3"


def test_label_never_becomes_an_archive_path_or_index_markup(tmp_path, capsys):
    row = entry(0)
    row["comment"] = "../../<img src=x onerror=alert(1)>"
    dest = tmp_path / "index.saz"
    run(capsys, save(tmp_path, [row]), "--output", dest)
    with ZipFile(dest) as z:
        assert b"<img" not in z.read("_index.htm")
        assert all(".." not in n and "<" not in n for n in z.namelist())
        meta = sessions(z, 1)[0][2]
        assert meta.find("SessionFlags/SessionFlag[@N='ui-comments']").get("V") == row["comment"]


@pytest.mark.parametrize(("timing", "elapsed", "expected"), [
    ({}, 900, "2026-03-01T10:00:59.900+00:00"),
    ({"send": 0.4, "wait": 0.4, "receive": 0.4}, None, "2026-03-01T10:00:59.001+00:00"),
])
def test_missing_phases_or_submillisecond_offsets(tmp_path, capsys, timing, elapsed, expected):
    row = entry(0)
    row["timings"] = timing
    if elapsed is None:
        del row["time"]
    else:
        row["time"] = elapsed
    dest = tmp_path / "elapsed.saz"
    run(capsys, save(tmp_path, [row]), "--output", dest)
    with ZipFile(dest) as z:
        times = sessions(z, 1)[0][2].find("SessionTimers").attrib
        assert times["ClientDoneResponse"] == expected


def test_structure_limits_precede_har_materialization(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("har2load.saz_export.load_entries", lambda _: pytest.fail("parsed input"))
    source = tmp_path / "oversize.har"
    for raw in (b"["*129+b"]"*129, b"["+b"{},"*180000+b"{}]"):
        source.write_bytes(raw)
        err = run(capsys, source, "--check", ok=False)
        assert err["diagnostics"][0]["code"] == "SAZ_JSON_LIMIT"


def test_literal_json_punctuation_does_not_consume_structural_budget(tmp_path, capsys):
    row = entry(0)
    row["extension"] = 'a\\"{[,:\u00e9' * 60000
    run(capsys, save(tmp_path, [row]), "--check")


def test_link_and_cleanup_both_fail_without_claiming_publication(tmp_path, capsys, monkeypatch):
    source, dest = save(tmp_path, [entry(0)]), tmp_path / "new.saz"

    def fail(*args):
        raise OSError("private-file")

    with monkeypatch.context() as patch:
        patch.setattr("har2load.private_output.os.link", fail)
        patch.setattr("har2load.private_output.os.unlink", fail)
        err = run(capsys, source, "--output", dest, ok=False)
    assert err["diagnostics"][0]["code"] == "SAZ_STAGING_CLEANUP_INCOMPLETE"
    assert not dest.exists() and len(set(tmp_path.iterdir()) - {source}) == 1


def test_conflicting_form_in_last_row_never_publishes_first_row(tmp_path, capsys):
    rows = [entry(0), entry(1)]
    req = rows[-1]["request"]
    req.update(method="POST", bodySize=-1, postData={
        "mimeType": "application/x-www-form-urlencoded", "text": "",
        "params": [{"name": "private-body", "value": "private-invalid"}],
    })
    dest = tmp_path / "conflict.saz"
    result = run(capsys, save(tmp_path, rows), "--output", dest, ok=False)
    assert "Entry #1" in result["diagnostics"][0]["message"]
    assert not dest.exists()
