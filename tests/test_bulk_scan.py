import json

import pytest

from har2load import bulk_scan
from har2load.binding_locations import SourceViews
from har2load.bulk_scan import scan_exchange
from har2load.domain import Har2LoadError, JSONValue
from har2load.importer import HarImporter

type _Row = dict[str, JSONValue]
type _Result = tuple[_Row, str]
_HOST = "https://needle.invalid"
_FORM = "application/x-www-form-urlencoded"


def _scan(request: _Row, literal: str = "needle", kind: str = "string",
          choice: tuple[str, str] | None = None) -> list[_Result]:
    entry = {"request": {"method": "POST", "url": _HOST, **request},
             "response": {"status": 200, "content": {"text": "needle"}}}
    capture = HarImporter().parse(json.dumps({"log": {"entries": [entry]}}).encode())
    entity = capture.exchanges[0].id
    selections: list[JSONValue] = [] if choice is None else [
        {"exchange_id": entity, "location": choice[0], "representation": choice[1]}]
    return scan_exchange(SourceViews(capture, selections), entity, literal, kind)


def _body(mime: str, text: str) -> _Row:
    return {"postData": {"mimeType": mime, "text": text}}


def _at(area: str, reason: str = "eligible", **fields: JSONValue) -> _Result:
    return ({"area": f"request_{area}", **fields}, reason)


def test_json_escapes_pointers_and_never_promotes_partial_strings() -> None:
    request = _body("application/vnd.test+json", '{"needle": 3, "~/": ["needle", "needles"]}')
    assert _scan(request) == [_at("json", pointer="/~0~1/0"),
                              _at("json", "partial_value", pointer="/~0~1/1")]


def test_numbers_compare_exactly_without_coercing_strings() -> None:
    num = "9007199254740993"
    request = _body("application/json", f'[{num}.0,{num},"{num}",9007199254740992]')
    assert _scan(request, num, "integer") == [
        _at("json", pointer="/0"), _at("json", pointer="/1"),
        _at("json", "incompatible_type", pointer="/2")]


def test_wrong_type_compares_original_number_token_spelling() -> None:
    request = _body("application/json", '["1e2",100,1e2,1E+2]')
    assert _scan(request, "1e2") == [_at("json", pointer="/0"),
                                     _at("json", "incompatible_type", pointer="/2")]


def test_root_pointer_and_nonnative_types() -> None:
    assert _scan(_body("application/json", '"needle"')) == [_at("json", pointer="")]
    assert _scan(_body("application/json", '[true,"true",1]'), "true", "boolean") == [
        _at("json", "incompatible_type", pointer="/0"), _at("json", "incompatible_type",
                                                             pointer="/1")]


def test_request_only_no_names_hosts_or_fragments() -> None:
    request: _Row = {"method": "GET", "url": _HOST + "/a/n%65edle?q=needles&needle=x#needle",
                     "cookies": [{"name": "x", "value": "needle"}], "comment": "needle",
                     "headers": [{"name": "needle", "value": "x"},
                                 {"name": "X-Token", "value": "Bearer needle"},
                                 {"name": "Host", "value": "needle.invalid"}]}
    assert _scan(request) == [_at("header", "unsupported_header", index=1),
                              _at("path", index=1),
                              _at("query", "partial_value", index=0)]


@pytest.mark.parametrize("area", ["query", "form"])
def test_decoded_ordered_parameter_values_only(area: str) -> None:
    source = "named=ab+cd&named=ab+cd&extra=ab+cdx&ab+cd=x"
    request: _Row = ({"method": "GET", "url": _HOST + "/?" + source} if area == "query"
                     else _body(_FORM, source))
    assert _scan(request, "ab cd") == [
        _at(area, index=0), _at(area, index=1), _at(area, "partial_value", index=2)]


def test_layouts_do_not_mix_post_query_and_body_or_get_with_body() -> None:
    raw: _Row = {"url": _HOST + "/?q=needle", **_body(_FORM, "q=needle")}
    assert _scan(raw) == [_at("query", index=0), _at("form", index=0)]
    assert _scan({"method": "GET", **raw}) == [_at("query", "unsupported_layout", index=0),
                                              _at("form", "unsupported_layout", index=0)]
    assert _scan({"method": "GET", **_body("text/plain", "needle")}) == [
        _at("text", "unsupported_layout", start=0, end=6)]


def test_unsafe_path_does_not_hide_eligible_indexed_post_query() -> None:
    raw: _Row = {"url": _HOST + "/a%20b?id=a+b&&keep=x&id=a%20b", "bodySize": 0}
    assert _scan(raw, "a b") == [
        _at("path", "unsupported_layout", index=0), _at("query", index=0), _at("query", index=2)]


def test_selected_query_and_body_views_only() -> None:
    query: _Row = {"method": "GET", "url": _HOST + "/?q=other",
                   "queryString": [{"name": "q", "value": "needle"}]}
    assert _scan(query) == [_at("query", "unscanned_conflict")]
    assert _scan(query, choice=("/request/queryString", "url")) == []
    assert _scan(query, choice=("/request/queryString", "queryString")) == [_at("query", index=0)]
    form: _Row = {"postData": {"mimeType": _FORM, "text": "q=other",
                               "params": [{"name": "q", "value": "needle"}]}}
    assert _scan(form) == [_at("body", "unscanned_conflict")]
    assert _scan(form, choice=("/request/postData/params", "params")) == [_at("form", index=0)]
    assert _scan(form, choice=("/request/postData/params", "text")) == []


def test_text_offsets_are_characters_not_bytes() -> None:
    assert _scan(_body("text/plain", "éabab"), "ab") == [
        _at("text", start=1, end=3), _at("text", start=3, end=5)]


def test_expose_same_rule_self_overlap_to_conflict_planner() -> None:
    assert _scan(_body("text/plain", "aaa"), "aa") == [
        _at("text", start=0, end=2), _at("text", start=1, end=3)]


def test_repetitive_text_keeps_only_bounded_overlapping_rows(monkeypatch: pytest.MonkeyPatch
                                                             ) -> None:
    monkeypatch.setattr(bulk_scan, "MAX_BINDINGS", 3)
    pattern = "ab" * 24_000
    result = _scan(_body("text/plain", pattern * 2), pattern)
    assert result == [*[_at("text", start=i, end=i + len(pattern)) for i in (0, 2, 4)],
                      ({"area": "request"}, "unscanned_limit")]


@pytest.mark.parametrize("request_data", [None, "private marker", []])
def test_malformed_request_shape_yields_a_fixed_coverage_gap(request_data: JSONValue) -> None:
    capture = HarImporter().parse(json.dumps({"log": {"entries": [
        {"request": request_data, "response": {"status": 200}}]}}).encode())
    assert scan_exchange(SourceViews(capture, []), capture.exchanges[0].id, "needle", "string") == [
        ({"area": "request"}, "unscanned_invalid")]


@pytest.mark.parametrize(("mime", "text", "kept", "area"), [
    ("text/plain", "ééneedle", 4, "text"), ("application/json", r'"\u006eeedle"', 2, "json"),
])
def test_slot_budget_excludes_the_original_encoded_token(monkeypatch: pytest.MonkeyPatch,
                                                         mime: str, text: str, kept: int,
                                                         area: str) -> None:
    limit = bulk_scan.MAX_RUNTIME_VALUE_BYTES + kept
    monkeypatch.setattr(bulk_scan, "MAX_RUNTIME_FIELD_BYTES", limit)
    where: _Row = {"start": 2, "end": 8} if area == "text" else {"pointer": ""}
    assert _scan(_body(mime, text)) == [_at(area, **where)]
    monkeypatch.setattr(bulk_scan, "MAX_RUNTIME_FIELD_BYTES", limit - 1)
    assert _scan(_body(mime, text)) == [_at(area, "unsupported_native_field", **where)]


def test_get_slot_budget_uses_surviving_query_and_relative_path(monkeypatch: pytest.MonkeyPatch
                                                               ) -> None:
    request: _Row = {"method": "GET", "url": _HOST + "/?q=ab+cd"}
    limit = 3 * bulk_scan.MAX_RUNTIME_VALUE_BYTES + len("/?q=")
    monkeypatch.setattr(bulk_scan, "MAX_RUNTIME_FIELD_BYTES", limit)
    assert _scan(request, "ab cd") == [_at("query", index=0)]
    monkeypatch.setattr(bulk_scan, "MAX_RUNTIME_FIELD_BYTES", limit - 1)
    assert _scan(request, "ab cd") == [_at("query", "unsupported_native_field", index=0)]


def test_decode_once_and_keep_path_plus_distinct_from_query_plus() -> None:
    request: _Row = {"method": "GET", "url": _HOST + "/a+b/x%2520y?q=a+b&q=a%2Bb"}
    assert _scan(request, "a+b") == [_at("path", index=0),
                                     _at("query", index=1)]
    assert _scan(request, "a b") == [_at("query", index=0)]
    assert _scan(request, "x y") == []


@pytest.mark.parametrize(("request_data", "gap"), [
    (_body("application/json", '{"k":"needle","k":"needle"}'), "unscanned_invalid"),
    (_body("application/json", '{"unterminated":"needle"'), "unscanned_invalid"),
    ({"bodySize": 12}, "unscanned_unavailable"),
    ({"postData": {"mimeType": "text/plain"}}, "unscanned_unavailable"),
    (_body("application/octet-stream", "needle"), "unscanned_opaque"),
    ({**_body("text/plain", "needle"), "headers": [
        {"name": "Content-Encoding", "value": "gzip"}]}, "unscanned_opaque"),
    ({"postData": {"mimeType": "text/plain", "encoding": "base64", "text": "bmVlZGxl"}},
     "unscanned_opaque"),
])
def test_unscanned_is_not_no_match(request_data: _Row, gap: str) -> None:
    assert _scan(request_data) == [_at("body", gap)]


@pytest.mark.parametrize("source", ["k=%6Eeedle", "not-a-row&k=needle",
                                    "&".join(["a=x"] * 128 + ["k=needle"])])
def test_native_auto_table_restrictions_apply_to_whole_table(source: str) -> None:
    assert _scan(_body(_FORM, source)) == [
        _at("form", "unsupported_native_field", index=source.count("&"))]


def test_unsafe_mixed_text_never_becomes_a_native_field() -> None:
    assert _scan(_body("text/plain", "\\needle")) == [
        _at("text", "unsupported_native_field", start=1, end=7)]


def test_scan_limits_signal_unknown_remainder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bulk_scan, "MAX_BINDINGS", 2)
    assert _scan(_body("text/plain", "needle" * 3)) == [
        _at("text", start=0, end=6), _at("text", start=6, end=12),
        ({"area": "request"}, "unscanned_limit")]
    deep = _body("application/json", json.dumps({"k" * 257: "needle", "ok": "needle"}))
    assert _scan(deep) == [_at("body", "unscanned_limit"), _at("json", pointer="/ok")]


@pytest.mark.parametrize(("size", "framing", "gap"), [
    (-1, [("Content-Length", "12")], "unscanned_unavailable"),
    (0, [("Transfer-Encoding", "chunked")], "unscanned_unavailable"),
    (0, [("Content-Length", "-1")], "unscanned_invalid"),
    (0, [("Content-Length", "x")], "unscanned_invalid"),
    (0, [("Content-Length", "0"), ("Content-Length", "12")], "unscanned_invalid"),
    (0, [("Content-Length", "0"), ("Transfer-Encoding", "chunked")], "unscanned_invalid"),
])
@pytest.mark.parametrize("placeholder", [True, False])
def test_missing_or_placeholder_get_with_body_framing_never_binds_query(
    size: int, framing: list[tuple[str, str]], gap: str, placeholder: bool,
) -> None:
    request: _Row = {"method": "GET", "url": _HOST + "/?q=needle", "bodySize": size,
                     "headers": [{"name": k, "value": v} for k, v in framing]}
    if placeholder:
        request["postData"] = {"mimeType": "", "text": ""}
    assert _scan(request) == [_at("query", "unsupported_layout", index=0), _at("body", gap)]


def test_supported_empty_get_placeholder_is_not_a_body() -> None:
    assert _scan({"method": "GET", "url": _HOST + "/?q=needle", "bodySize": 0,
                  "headers": [{"name": "Content-Length", "value": "0"}],
                  "postData": {"mimeType": "", "text": ""}}) == [_at("query", index=0)]


def test_selected_empty_params_cannot_clear_positive_body_framing() -> None:
    request: _Row = {"headers": [{"name": "Content-Length", "value": "12"}],
                     "postData": {"mimeType": _FORM, "params": [], "text": "q=other"}}
    assert _scan(request, choice=("/request/postData/params", "params")) == [
        _at("body", "unscanned_unavailable")]


def test_node_limit_without_any_matches_does_not_claim_absence() -> None:
    wide = _body("application/json", "[" + ",".join(["0"] * 21_000) + "]")
    assert _scan(wide) == [({"area": "request"}, "unscanned_limit")]


def test_literals_with_many_delimiters_do_not_exhaust_node_budget() -> None:
    assert _scan(_body("application/json", json.dumps([",:" * 21_000, "needle"]))) == [
        _at("json", pointer="/1")]


@pytest.mark.parametrize(("literal", "kind"), [("", "string"), ("secret label", "number"),
                                               ("false", "secret label")])
def test_invalid_input_never_echoes_private_values(literal: str, kind: str) -> None:
    with pytest.raises(Har2LoadError) as caught:
        _scan({"method": "GET"}, literal, kind)
    assert "secret label" not in str(caught.value)
