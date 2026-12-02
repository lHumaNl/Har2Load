"""Synthetic, display-only endpoint label contracts."""

from dataclasses import replace
from hashlib import sha256
from typing import cast

import pytest
from test_materialization import build, fixture, literal

from har2load.generation_types import NativeRequest
from har2load.jmeter_labels import (
    FOLDED_BINDINGS,
    FOLDED_QUERY_BINDINGS,
    LabelRejected,
    decode_bindings,
    encode_bindings,
    sampler_label,
)
from har2load.runtime_types import RuntimeRequest, RuntimeSlot, RuntimeTemplate
from har2load.values import MAX_TEXT_BYTES


def _native(url: str, method: str = "GET") -> NativeRequest:
    return NativeRequest("r1", "g1", method, url)


@pytest.mark.parametrize(("method", "url", "expected"), [
    ("GET", "http://example.invalid", "/"),
    ("HEAD", "https://[::1]:8443?q=/not-a-path", "HEAD /"),
    ("PATCH", "https://example.invalid////?x=3", "PATCH /"),
    ("POST", "https://example.invalid///a%2fb//b%3F%23/../;v=1/?q=/",
     "POST a%2fb//b%3F%23/../;v=1/"),
    ("GET", "https://example.invalid/${name}/%24%7Bname%7D#fragment", "%24{name}/%24%7Bname%7D"),
])
def test_static_label(method: str, url: str, expected: str) -> None:
    assert sampler_label(_native(url, method), None, {"name": "unrelated"}) == expected


@pytest.mark.parametrize("delimiter", ["?", "#"])
def test_runtime_uses_only_positional_path_slots(delimiter: str) -> None:
    raw = _native("https://dummy.invalid/recorded-value", "PUT")
    path = RuntimeSlot("b1", "var1", "path")
    ignored = RuntimeSlot("b2", "missing", "form")
    header = RuntimeTemplate((RuntimeSlot("b3", "missing", "header"),))
    template = RuntimeTemplate(("https:/", "/example.invalid///42/", path, "/$", "{var1}/",
                                path, delimiter + "q=/", ignored, "/", path))
    runtime = RuntimeRequest(raw.id, template, (("X-Name", header),), header)
    assert sampler_label(raw, runtime, {"var1": "ItemId"}) == "PUT 42/_ItemId_/%24{var1}/_ItemId_"


def test_slots_in_authority_are_not_rendered_or_resolved() -> None:
    raw = _native("https://dummy.invalid/")
    ignored = RuntimeSlot("authority", "missing", "path")
    runtime = RuntimeRequest(raw.id, RuntimeTemplate(("https://", ignored, "/users")), (), None)
    assert sampler_label(raw, runtime, {}) == "users"


@pytest.mark.parametrize("slot", [RuntimeSlot("unknown", "missing", "path"),
                                  RuntimeSlot("misplaced", "v", "form")])
def test_invalid_path_slot_never_falls_back_to_recorded_url(slot: RuntimeSlot) -> None:
    raw = _native("https://example.invalid/private")
    runtime = RuntimeRequest(raw.id, RuntimeTemplate(("https://example.invalid/", slot)), (), None)
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(raw, runtime, {"v": "Example"})


@pytest.mark.parametrize("length", [255, 256, 257, 2048])
def test_display_cap_hashes_full_label_not_url(length: int) -> None:
    path = "x" * (length - len("POST "))
    full = "POST " + path
    expected = full if length <= 256 else full[:243] + "~" + sha256(full.encode()).hexdigest()[:12]
    for host, query in [("one.invalid", "one"), ("two.invalid", "two")]:
        url = f"https://{host}/{path}?q={query}"
        request = _native(url, "POST")
        assert sampler_label(request, None, {}) == expected
        assert request.url == url


@pytest.mark.parametrize(("path", "pairs", "label"), [
    ("/x%2Fy/x%2Fy/", ((1, "Folded"),), "x%2Fy/_Folded_/"),
    ("//unchanged//", ((0, "First"), (2, "Interior"), (3, "Last")),
     "_First_/unchanged/_Interior_/_Last_"),
    ("///a%2fb", ((1, "_Second"),), "__Second_/a%2fb"),
    ("/", ((0, "Root"),), "_Root_"),
])
def test_static_bindings_use_original_positions(
    path: str, pairs: tuple[tuple[int, str], ...], label: str,
) -> None:
    request = replace(_native("https://one.invalid" + path + "?q=/private", "POST"),
                      label_path_bindings=pairs)
    assert sampler_label(request, None, {}) == "POST " + label
    assert request.url.endswith(path + "?q=/private")


@pytest.mark.parametrize(("path", "index"), [("?q=/private", 0), ("/", 1), ("/one?two=/three", 1)])
def test_missing_static_segment_is_not_taken_from_query(path: str, index: int) -> None:
    request = replace(_native("https://one.invalid" + path), label_path_bindings=((index, "V"),))
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(request, None, {})


def test_folded_binding_wire_format() -> None:
    assert FOLDED_BINDINGS == "Har2Load.label_path_bindings"
    pairs = ((0, "A"), (2, "_Key_1"))
    assert encode_bindings(pairs) == '[[0,"A"],[2,"_Key_1"]]'
    for collection in ((), pairs, tuple((i, "z" * 64) for i in range(1024))):
        assert decode_bindings(encode_bindings(collection)) == collection


@pytest.mark.parametrize("text", [
    "", "{}", '"_forged_"', "[null]", '[[0,"Upper"],[0,"Lower"]]', '[[1,"A"],[0,"B"]]',
    '[[true,"A"]]', '[[-1,"A"]]', '[[1.0,"A"]]', '[["0","A"]]', '[[0,"1A"]]', '[[0,""]]',
    '[[0,"${A}"]]', '[[0,"é"]]', '[[0,"x/y"]]', '[[0,"ok",null]]', "[[0]]", '[[0,null]]',
    '[[0,"' + "a" * 65 + '"]]', pytest.param("[" * 5000 + "]" * 5000, id="nested"),
    '[[Infinity,"A"]]',
    pytest.param("[" + ",".join(f'[{i},"A"]' for i in range(1025)) + "]", id="too-many-pairs"),
    pytest.param("[]" + " " * MAX_TEXT_BYTES, id="too-many-bytes"),
])
def test_decode_rejects_malformed_or_oversized_metadata(text: str) -> None:
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        decode_bindings(text)


@pytest.mark.parametrize("invalid", [
    "forged label", ((0, "${v}"),), ((False, "x"),), ((1, "a"), (0, "b")), ((0,),),
])
def test_native_metadata_is_checked_before_encoding_and_display(invalid: object) -> None:
    pairs = cast(tuple[tuple[int, str], ...], invalid)
    request = replace(_native("https://one.invalid/x/y"), label_path_bindings=pairs)
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        encode_bindings(pairs)
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(request, None, {})


def test_static_provenance_cannot_override_a_runtime_template() -> None:
    request = replace(_native("https://dummy.invalid/x"), label_path_bindings=((0, "Spoof"),))
    runtime = RuntimeRequest(request.id, RuntimeTemplate(("https://one.invalid/real",)), (), None)
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(request, runtime, {})


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def test_query_display_is_opt_in_and_only_reads_url(method: str) -> None:
    request = replace(_native("https://one.invalid/p%2Fq?n+m=%E9%9B%AA%2B+&n%20m=%252B"
                              "&&flag&=&end=&#ignored", method), body=b"private=form")
    endpoint = "p%2Fq" if method == "GET" else f"{method} p%2Fq"
    expected = endpoint + "?n m=雪+ &n m=%2B&&flag&=&end=&"
    assert sampler_label(request, None, {}) == endpoint
    assert sampler_label(request, None, {}, include_query=True) == expected


def test_query_display_escapes_metasyntax_controls_and_formatting() -> None:
    request = _native("https://one.invalid?%24%7Bx%7D=%00%0A%09%7F%C2%85%E2%80%AE%24%7By%7D")
    label = sampler_label(request, None, {}, include_query=True)
    assert label == "/?%24{x}=%00%0A%09%7F%C2%85%E2%80%AE%24{y}"


@pytest.mark.parametrize("query", ["bad=%ff", "%C0%80=v", "bad=%0", "bad=%xz"])
def test_unsupported_query_encoding_is_only_rejected_when_displayed(query: str) -> None:
    request = _native("https://one.invalid/ok?" + query)
    assert sampler_label(request, None, {}) == "ok"
    assert sampler_label(replace(request, method="DELETE"), None, {}) == "DELETE ok"
    with pytest.raises(LabelRejected, match="^JMETER_LABEL_QUERY_ENCODING_UNSUPPORTED$"):
        sampler_label(request, None, {}, include_query=True)


def test_static_folded_query_positions_come_from_materialization() -> None:
    values = fixture({"url": "https://one.invalid/a?&&key=public&&key=recorded&"})
    literal(values[2], values[0], "request_query", "private", index=1)
    request = build(values).requests[0]
    assert request.label_query_bindings == ((1, "value"),)
    assert request.url.endswith("?&&key=public&&key=private&")
    assert sampler_label(request, None, {}, include_query=True) == "a?&&key=public&&key=_value_&"


def test_query_provenance_codec_and_out_of_range_binding() -> None:
    assert FOLDED_QUERY_BINDINGS == "Har2Load.label_query_bindings"
    bindings = decode_bindings(encode_bindings(((1, "Unknown"),)))
    request = replace(_native("https://one.invalid/?&&key="), label_query_bindings=bindings)
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(request, None, {}, include_query=True)


def test_folded_metadata_cannot_bypass_display_encoding_validation() -> None:
    request = replace(_native("https://one.invalid/?s=%ff"), label_query_bindings=((0, "S"),))
    with pytest.raises(LabelRejected, match="^JMETER_LABEL_QUERY_ENCODING_UNSUPPORTED$"):
        sampler_label(request, None, {}, include_query=True)


@pytest.mark.parametrize(("tail", "label"), [
    ("", "x"), ("?", "x?"), ("#fragment?q=%ff", "x"), ("?q=#fragment?other", "x?q="),
])
def test_literal_query_boundaries(tail: str, label: str) -> None:
    assert sampler_label(_native("https://one.invalid/x" + tail), None, {},
                         include_query=True) == label


def test_runtime_query_display_only_uses_typed_slots_and_export_names() -> None:
    raw = _native("https://one.invalid/?private=recorded")
    path = RuntimeSlot("b1", "v1", "path")
    query = RuntimeSlot("b2", "v2", "form")
    template = RuntimeTemplate(("https://two.invalid/", path, "?q=%2", "B&q=", query,
                                "&q=%252B#frag=", RuntimeSlot("bad", "unknown", "header")))
    runtime = RuntimeRequest(raw.id, template, (), None)
    names = {"v1": "Path", "v2": "Query"}
    assert sampler_label(raw, runtime, names, include_query=True) == "_Path_?q=+&q=_Query_&q=%2B"
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(replace(raw, label_query_bindings=((0, "Spoof"),)), runtime, names,
                      include_query=True)


@pytest.mark.parametrize("slot", [RuntimeSlot("b1", "unknown", "form"),
                                  RuntimeSlot("b1", "v", "path")])
def test_query_slot_errors_never_fall_back_to_recorded_values(slot: RuntimeSlot) -> None:
    raw = _native("https://one.invalid/?s=recorded")
    runtime = RuntimeRequest(raw.id, RuntimeTemplate(("https://two.invalid/?s=", slot)), (), None)
    assert sampler_label(raw, runtime, {}) == "/"
    with pytest.raises(LabelRejected, match="^JMETER_RUNTIME_PLAN_INVALID$"):
        sampler_label(raw, runtime, {"v": "Example"}, include_query=True)


def test_query_label_cap_hashes_full_decoded_and_masked_display() -> None:
    request = replace(_native("https://one.invalid/a?key=private&q=" + "%C3%A9" * 280, "POST"),
                      label_query_bindings=((0, "Key"),))
    full = "POST a?key=_Key_&q=" + "é" * 280
    expected = full[:243] + "~" + sha256(full.encode()).hexdigest()[:12]
    assert sampler_label(request, None, {}, include_query=True) == expected
