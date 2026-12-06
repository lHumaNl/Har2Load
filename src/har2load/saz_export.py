"""Offline Fiddler Classic review archives. Raw HAR is always authoritative."""

import hashlib
import io
import json
import re
import unicodedata
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import cast
from xml.etree import ElementTree as ET

from har2load.domain import Diagnostic, Har2LoadError, JSONValue
from har2load.importer import load_entries
from har2load.precision import timing_number
from har2load.presentation import envelope
from har2load.private_output import publish_new
from har2load.saz_http import encode_review_session, encode_session, reconstruct_form
from har2load.workspace import MAX_CAPTURE_BYTES, read_limited

PALETTE = ("Red", "Blue", "Gold", "Green", "Orange", "Purple")
MAX_ENTRIES = 10_000
MAX_MEMBER_TOTAL = 128 * 1024 * 1024
MAX_STRUCTURAL_TOKENS = 500_000
_OUTSIDE = re.compile(rb'["{}\[\],:]')
_IN_STRING = re.compile(rb'["\\]')
_TYPES = (b'<?xml version="1.0" encoding="utf-8"?>'
          b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          b'<Default Extension="htm" ContentType="text/html"/>'
          b'<Default Extension="xml" ContentType="application/xml"/>'
          b'<Default Extension="txt" ContentType="text/plain"/>'
          b'<Default Extension="json" ContentType="application/json"/></Types>')


def _check_json_budget(raw: bytes) -> None:
    """Bound structural allocations before json.loads. Let the HAR parser check syntax."""
    i = tokens = depth = 0
    while m := _OUTSIDE.search(raw, i):
        i = m.end()
        tokens += 1
        token = raw[i-1]
        if token in b"[{":
            depth += 1
        elif token in b"]}":
            depth -= 1
        if depth > 128 or tokens > MAX_STRUCTURAL_TOKENS:
            raise Har2LoadError("SAZ_JSON_LIMIT", "Input JSON exceeds structural limits.", 3)
        if depth < 0:
            raise Har2LoadError("HAR_INVALID_JSON", "Unbalanced input JSON.", 3)
        if token == ord('"'):
            while end := _IN_STRING.search(raw, i):
                i = end.end()
                if raw[i-1] == ord('"'):
                    break
                i += 1  # skip exactly one escaped byte; do not count literal delimiters
            else:
                raise Har2LoadError("HAR_INVALID_JSON", "Unterminated input JSON string.", 3)


def _timers(entry: dict[str, JSONValue], index: int) -> dict[str, str]:
    # Classic's Session.LoadMetadata parses all timestamp fields. These are
    # derived estimates, not Fiddler measurements. TLS is included in HAR connect.
    error = Har2LoadError("SAZ_TIMING_INVALID", f"Entry #{index}: invalid timestamp/timing.", 3)
    text, timing = entry.get("startedDateTime"), entry.get("timings")
    if not isinstance(text, str) or not isinstance(timing, dict):
        raise error
    elapsed = timing_number(entry.get("time"))
    if "time" in entry and (elapsed is None or not 0 <= elapsed <= 2**31 - 1):
        raise error
    try:
        start = datetime.fromisoformat(text)
        if start.utcoffset() is None or text[10:11] != "T":
            raise error
        start = start.astimezone(UTC)
        ms: dict[str, Decimal] = {}
        for field in ("dns", "connect", "ssl", "blocked", "send", "wait", "receive"):
            n = timing_number(timing.get(field, -1))
            if n is None or n < -1 or -1 < n < 0 or n > 2**31 - 1:
                raise error
            if elapsed is None and field in ("send", "wait", "receive") and n < 0:
                raise error
            ms[field] = max(Decimal(0), n)
        conn = ms["blocked"] + ms["dns"] + max(ms["connect"], ms["ssl"])
        sent = conn + ms["send"]
        response = sent + ms["wait"]
        end = elapsed if elapsed is not None else response + ms["receive"]
        phases = [
            (Decimal(0), "ClientConnected ClientBeginRequest GotRequestHeaders ClientDoneRequest"),
            (conn, "ServerConnected FiddlerBeginRequest"), (sent, "ServerGotRequest"),
            (response, "ServerBeginResponse GotResponseHeaders"),
            (end, "ServerDoneResponse ClientBeginResponse ClientDoneResponse"),
        ]
        # Retain measured overall duration even when subordinate phases are absent,
        # estimated or inconsistent. Round cumulative offsets, not individual phases.
        result = {k: (start + timedelta(milliseconds=_round_ms(min(t, end)))).isoformat(
                    timespec="milliseconds")
                  for t, names in phases for k in names.split()}
    except (ValueError, OverflowError):
        raise error from None
    return result | {"GatewayTime": "0", "DNSTime": str(_round_ms(ms["dns"])),
                     "TCPConnectTime": str(_round_ms(ms["connect"])),
                     "HTTPSHandshakeTime": str(_round_ms(ms["ssl"]))}


def _round_ms(n: Decimal) -> int:
    return int(n.to_integral_value(rounding=ROUND_HALF_UP))


def _label(entry: dict[str, JSONValue], i: int) -> str:
    label = entry.get("comment", "")
    if (not isinstance(label, str) or len(label) > 4096
            or any(unicodedata.category(c) in {"Cc", "Cs"} or c in "\ufffe\uffff" for c in label)):
        raise Har2LoadError("SAZ_COMMENT_INVALID", f"Entry #{i}: unsupported comment.", 3)
    return label if label.strip() else ""


def _meta(entry: dict[str, JSONValue], i: int, https: bool, label: str, colour: str,
          missing: bool, reconstructed: bool, issues: tuple[str, ...]) -> bytes:
    session = ET.Element("Session", SID=str(i+1), BitFlags="441" if https else "440")
    timers = _timers(entry, i)
    if "response_unavailable" in issues:
        # Keep the timestamp fields parseable without turning HAR's elapsed
        # failure duration into a fictional first/last HTTP response byte.
        for field in ("ServerBeginResponse", "GotResponseHeaders", "ServerDoneResponse",
                      "ClientBeginResponse", "ClientDoneResponse"):
            timers[field] = "0001-01-01T00:00:00.0000000"  # .NET DateTime.MinValue
    ET.SubElement(session, "SessionTimers", timers)
    ET.SubElement(session, "PipeInfo")
    flags = ET.SubElement(session, "SessionFlags")
    response = entry.get("response")
    assert isinstance(response, dict)  # encode_session validated it
    if label:
        # ui-oldcolor is the fallback colour used when unmarking a row in Classic.
        content = response.get("content")
        mime = content.get("mimeType") if isinstance(content, dict) else None
        media = mime.split(";", 1)[0].strip().lower() if isinstance(mime, str) else ""
        old = {"text/html": "Blue", "text/css": "Purple", "application/javascript": "ForestGreen"}
        for key, value in (("ui-comments", label), ("ui-color", colour), ("ui-bold", "user-marked"),
                           ("ui-oldcolor", old.get(media, "WindowText"))):
            ET.SubElement(flags, "SessionFlag", N=key, V=value)
    if missing:
        ET.SubElement(flags, "SessionFlag", N="har2load.body-status", V="unavailable")
    notes = ["Request body reconstructed from HAR form fields"] if reconstructed else []
    if issues:
        ET.SubElement(flags, "SessionFlag", N="har2load.review-issues", V=", ".join(issues))
    if "response_unavailable" in issues:
        ET.SubElement(flags, "SessionFlag", N="har2load.response-status", V="unavailable")
        notes.append("No HTTP response recorded")
    elif missing and issues:
        notes.append("Response body unavailable")
    if notes:
        ET.SubElement(flags, "SessionFlag", N="ui-customcolumn", V="; ".join(notes))
    size = response.get("_transferSize")
    if type(size) is int and 0 <= size <= 2**63 - 1:
        ET.SubElement(flags, "SessionFlag", N="x-transfer-size", V=str(size))
    return cast(bytes, ET.tostring(session, encoding="utf-8", xml_declaration=True))


def export_saz(source: Path, output: Path | None, *, reconstruct_forms: bool = False,
               capture_review: bool = False) -> dict[str, JSONValue]:
    raw = read_limited(source, MAX_CAPTURE_BYTES, private=True)
    capture_hash = hashlib.sha256(raw).hexdigest()
    _check_json_budget(raw)
    entries = load_entries(raw)
    if not 1 <= len(entries) <= MAX_ENTRIES:
        raise Har2LoadError("SAZ_ENTRY_LIMIT", "Expected 1 to 10000 entries.", 3)
    width = max(2, len(str(len(entries))))
    colours: dict[str, str] = {}
    missing: list[int] = []
    rebuilt: list[int] = []
    no_response: list[int] = []
    issues_by_entry: list[dict[str, object]] = []
    buf = io.BytesIO()
    total = 0
    with zipfile.ZipFile(buf, "w") as archive:
        def write(name: str, data: bytes) -> None:
            nonlocal total
            total += len(data)
            if total > MAX_MEMBER_TOTAL:
                raise Har2LoadError("SAZ_OUTPUT_LIMIT", "Expanded SAZ exceeds 128 MiB.", 3)
            info = zipfile.ZipInfo(name)  # fixed ZIP epoch; no host paths or wall clock
            info.create_system = 3
            info.external_attr = (0o40700 if name.endswith("/") else 0o100600) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)

        write("raw/", b"")
        items = []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise Har2LoadError("SAZ_ENTRY_INVALID", f"Entry #{i}: expected object.", 3)
            label = _label(entry, i)
            if label and label not in colours:
                colours[label] = PALETTE[len(colours) % len(PALETTE)]
            view = reconstruct_form(entry, i) if reconstruct_forms else entry
            issues: tuple[str, ...] = ()
            if capture_review:
                req, res, https, unavailable, issues = encode_review_session(view, i)
                if issues:
                    issues_by_entry.append({"index": i, "codes": issues})
                if "response_unavailable" in issues:
                    no_response.append(i)
            else:
                req, res, https, unavailable = encode_session(view, i)
            if view is not entry:
                rebuilt.append(i)
            if unavailable:
                missing.append(i)
            meta = _meta(entry, i, https, label, colours.get(label, ""), unavailable,
                          view is not entry, issues)
            prefix = f"raw/{i+1:0{width}d}_"
            for suffix, data in (("c.txt", req), ("s.txt", res), ("m.xml", meta)):
                write(prefix + suffix, data)
            # Captured paths, labels and bodies never become HTML or member names.
            response_link = ("No HTTP response recorded" if "response_unavailable" in issues
                             else f'<a href="{prefix}s.txt">Response</a>')
            items.append(f'<li><a href="{prefix}c.txt">Request</a> / {response_link}</li>')
        review: dict[str, object] = {
            "schema_version": "1.0", "capture_sha256": capture_hash,
            "representation": "decoded_review_v1", "entry_count": len(entries),
            "missing_response_body_indices": missing,
        }
        if capture_review:
            review.update(schema_version="1.1", representation="capture_review_v1",
                          missing_response_indices=no_response, issues_by_entry=issues_by_entry)
        if rebuilt:
            review["reconstructed_form_indices"] = rebuilt
        write("har2load-review.json", json.dumps(review, separators=(",", ":")).encode())
        write("_index.htm", ("<!doctype html><meta charset=utf-8><title>Har2Load review</title>"
                             "<ol>" + "".join(items) + "</ol>").encode())
        write("[Content_Types].xml", _TYPES)
    rendered = buf.getvalue()
    if output is not None:
        publish_new(output, rendered, prefix="SAZ")
    warnings: tuple[Diagnostic, ...]
    warnings = (Diagnostic("SAZ_RESPONSE_BODY_UNAVAILABLE", "warning",
                           "Missing response bodies: see original entry indices in "
                           "har2load-review.json. Do not treat this copy as complete."),
                ) if missing else ()
    if rebuilt:
        warnings += (Diagnostic("SAZ_FORM_RECONSTRUCTED", "warning",
                                "POST form reconstructed from postData.params for viewing only. "
                                "See Custom and indices in har2load-review.json."),)
    extra: dict[str, JSONValue] = {}
    if capture_review:
        extra.update(representation="capture_review_v1",
                     review_issue_entry_count=len(issues_by_entry),
                     missing_response_count=len(no_response),
                     first_missing_response_indices=[int(v) for v in no_response[:32]])
        if issues_by_entry:
            warnings += (Diagnostic("SAZ_CAPTURE_REVIEW", "warning",
                                    "See har2load-review.json for qualified session indices "
                                    "and capture review issue codes."),)
    return envelope("export.saz", {
        "capture_sha256": capture_hash, "output_sha256": hashlib.sha256(rendered).hexdigest(),
        "entry_count": len(entries), "step_count": len(colours),
        "reconstructed_form_count": len(rebuilt),
        "missing_response_body_count": len(missing),
        "first_missing_response_body_indices": [int(v) for v in missing[:32]],
        "write_performed": output is not None, "redaction": "off", "contains_sensitive_data": True,
        **extra,
    }, scenario_revision=None, diagnostics=warnings)
