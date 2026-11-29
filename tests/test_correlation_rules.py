"""Synthetic contract checks for named, read-only JSON correlation rules."""

import hashlib
import json
import os
import socket
import subprocess
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from har2load import correlation_rules as module
from har2load.candidates import CandidateAnalyzer
from har2load.correlation_rules import analyze_rules
from har2load.domain import Capture, Har2LoadError
from har2load.grouping import StepGrouper
from har2load.importer import HarImporter
from har2load.values import MAX_TEXT_BYTES

PRIVATE = "synthetic-private-scalar-do-not-print"
_NONE = object()


def entry(response: Any = _NONE, request: Any = _NONE) -> dict[str, Any]:
    item: dict[str, Any] = {"request": {"url": "https://example.invalid/", "method": "POST"},
                            "response": {"status": 200}}
    if response is not _NONE:
        item["response"]["content"] = {"mimeType": "application/json", "text": json.dumps(response)}
    if request is not _NONE:
        item["request"]["postData"] = {"mimeType": "application/json", "text": json.dumps(request)}
    return item


def capture(*items: Any) -> Capture:
    return HarImporter().parse(json.dumps({"log": {"entries": items}}).encode())


def rule(cap: Capture, index: int = 0, *, id_: str = "my_rule", src: str = "$.id",
         dst: str = "$.ref") -> dict[str, str]:
    return {"id": id_, "source_exchange_id": cap.exchanges[index].id, "source_path": src,
            "request_path": dst}


def write(path: Path, rules: Any) -> Path:
    path.write_bytes(json.dumps({"schema_version": "1.0", "rules": rules}).encode())
    return path


def analyze(cap: Capture, path: Path, *rules: Any, scenario: Any = None) -> Any:
    return analyze_rules(cap, StepGrouper().group(cap), scenario or {},
                         write(path, rules or [rule(cap)]))


def test_targets_pinned_response_and_only_later_named_request_occurrences(tmp_path: Path) -> None:
    cap = capture(entry(request={"ref": PRIVATE}), entry({"id": PRIVATE}, {"ref": PRIVATE}),
                  entry({"id": PRIVATE}, {"other": PRIVATE}), entry(request={"ref": PRIVATE}),
                  entry(request={"ref": "prefix" + PRIVATE}), entry(request={"ref": PRIVATE}))
    path = tmp_path / "rules"
    result = analyze(cap, path, rule(cap, 1))
    cs = result["candidates"]
    assert [c["consumer"]["exchange_id"] for c in cs] == [cap.exchanges[i].id for i in (3, 5)]
    assert all([a["exchange_id"] for a in c["alternatives"]] == [cap.exchanges[1].id] for c in cs)
    assert all(c["actionable"] is False and c["ambiguity"] is False for c in cs)
    assert PRIVATE not in json.dumps(result)
    assert result["rules_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["coverage"]["response_views"] == 1
    assert result["rule_count"] == 1


def test_canonical_consumer_groups_all_earlier_alternatives_atomically(tmp_path: Path) -> None:
    cap = capture(entry({"id": PRIVATE}), entry({"alt": PRIVATE}, {"ref": PRIVATE}),
                  entry(request={"ref": PRIVATE}))
    result = analyze(cap, tmp_path / "rules", rule(cap),
                     rule(cap, 1, id_="alternative", src="$.alt", dst='$["ref"]'))
    first, second = result["candidates"]
    assert not first["ambiguity"] and len(first["alternatives"]) == 1
    assert second["ambiguity"] and len(second["alternatives"]) == 2
    assert [a["rule_id"] for a in second["alternatives"]] == ["my_rule", "alternative"]
    assert result["coverage"]["links"] == 3


def test_quoted_keys_indices_and_distinct_occurrences(tmp_path: Path) -> None:
    cap = capture(entry({"a/b": [{}, {"~field": PRIVATE}]}),
                  entry(request={"_": [PRIVATE, PRIVATE]}))
    src = '$["a/b"][1]["~field"]'
    result = analyze(cap, tmp_path / "rules", *(rule(cap, src=src, dst=f"$._[{i}]", id_=f"r{i}")
                                                for i in range(2)))
    assert [c["consumer"]["location"] for c in result["candidates"]] == [
        {"area": "request_json", "pointer": f"/_/{i}"} for i in range(2)]
    assert all(c["alternatives"][0]["location"] == {
        "area": "response_json", "decoded_body_pointer": "/a~1b/1/~0field"}
               for c in result["candidates"])


@pytest.mark.parametrize("src,dst,matched", [
    (True, 1, False), (False, 0, False), ("1", 1, False), ("null", None, False),
    (1, 1.0, True), (True, True, True), (None, None, True), (0, "", False), ("", "", True),
    ([1], [1], False), ({"id": 1}, {"id": 1}, False),
    (9007199254740993, 9007199254740992, False)])
def test_root_scalars_are_type_strict(src: Any, dst: Any, matched: bool, tmp_path: Path) -> None:
    cap = capture(entry(src), entry(request=dst))
    result = analyze(cap, tmp_path / "rules", rule(cap, src="$", dst="$"))
    assert bool(result["candidates"]) == matched


@pytest.mark.parametrize("end,start,status,expected", [
    (2, 3, 200, "available_before_request"), (2, 2, 200, "available_before_request"),
    (3, 2, 200, "overlap"), (None, 2, 200, "unknown"), (1, None, 200, "unknown"),
    (1, 3, 0, "unknown"), (-1, 3, 200, "unknown")])
def test_timing_evidence_never_makes_a_match_actionable(
    end: Any, start: Any, status: int, expected: str, tmp_path: Path,
) -> None:
    producer = entry({"id": PRIVATE})
    producer["response"]["status"] = status
    cap = capture(producer, entry(request={"ref": PRIVATE}))
    order = StepGrouper().group(cap)
    cap = replace(cap, exchanges=(replace(cap.exchanges[0], start_time=0, end_time=end),
                                  replace(cap.exchanges[1], start_time=start)))
    result: Any = analyze_rules(cap, order, {}, write(tmp_path / "rules", [rule(cap)]))
    candidate, = result["candidates"]
    assert candidate["alternatives"][0]["temporal_status"] == expected
    assert candidate["actionable"] is False


def test_grouping_order_controls_discovery(tmp_path: Path) -> None:
    cap = capture(entry(request={"ref": PRIVATE}), entry({"id": PRIVATE}))
    path = write(tmp_path / "rules", [rule(cap, 1)])
    order = StepGrouper().group(cap)
    assert not analyze_rules(cap, order, {}, path)["candidates"]
    reverse = replace(order, ordered_exchange_ids=tuple(reversed(order.ordered_exchange_ids)))
    assert analyze_rules(cap, reverse, {}, path)["candidates"]


def test_irrelevant_large_responses_never_consume_rule_budget(tmp_path: Path) -> None:
    big = "x" * (MAX_TEXT_BYTES + 1)
    cap = capture(entry({"x": big}), entry({"id": PRIVATE}), entry({"x": big}, {}),
                  entry(request={"ref": PRIVATE}))
    result = analyze(cap, tmp_path / "rules", rule(cap, 1))
    assert len(result["candidates"]) == 1
    assert result["coverage"]["status"] == "complete"
    assert result["coverage"]["response_views"] == 1
    assert result["coverage"]["scan_bytes"] < 1024


@pytest.mark.parametrize("side", ["request", "response"])
@pytest.mark.parametrize("content,counter", [
    ({"mimeType": "application/json", "text": '{"id":1,"id":2}'}, "invalid"),
    ({"mimeType": "application/json", "text": "{bad"}, "invalid"),
    ({"mimeType": "application/json", "text": "{}", "encoding": "bogus"}, "unavailable"),
    ({"mimeType": "application/json; charset=iso-8859-1", "text": "{}"}, "unavailable"),
    ({"mimeType": "application/json", "text": "x" * (MAX_TEXT_BYTES + 1)}, "limited_views"),
    ({"mimeType": "application/json", "text": "[" * 65 + "]" * 65}, "limited_views"),
])
def test_malformed_and_oversize_selected_views_are_not_matches(
    content: Any, counter: str, side: str, tmp_path: Path,
) -> None:
    producer, consumer = entry({"id": PRIVATE}), entry(request={"ref": PRIVATE})
    item, key = (producer, "content") if side == "response" else (consumer, "postData")
    item[side][key] = content
    result = analyze(capture(producer, consumer), tmp_path / "rules")
    assert not result["candidates"]
    assert result["coverage"][counter] == 1 and result["coverage"]["status"] == "partial"
    assert PRIVATE not in json.dumps(result)


@pytest.mark.parametrize("side", ["request", "response"])
def test_conflicting_mime_requires_explicit_revision_selection(side: str, tmp_path: Path) -> None:
    p, c = entry({"id": PRIVATE}), entry(request={"ref": PRIVATE})
    item, idx, key = (p, 0, "content") if side == "response" else (c, 1, "postData")
    item[side]["headers"] = [{"name": "Content-Type", "value": "text/plain"}]
    cap = capture(p, c)
    result = analyze(cap, tmp_path / "rules")
    assert result["coverage"]["conflicts"] == 1 and not result["candidates"]
    selection = {"exchange_id": cap.exchanges[idx].id, "location": f"/{side}/{key}/mimeType",
                 "representation": "mimeType", "change_id": "fixture"}
    chosen = analyze(cap, tmp_path / "rules", scenario={"representation_selections": [selection]})
    assert chosen["coverage"]["status"] == "complete" and chosen["candidates"]


def test_non_body_areas_and_non_json_never_mined(tmp_path: Path) -> None:
    consumer = entry()
    consumer["request"].update(url=f"https://example.invalid/{PRIVATE}?ref={PRIVATE}",
                               headers=[{"name": "Authorization", "value": PRIVATE}],
                               cookies=[{"name": "ref", "value": PRIVATE}],
                               postData={"mimeType": "text/plain", "text": PRIVATE})
    result = analyze(capture(entry({"id": PRIVATE}), consumer), tmp_path / "rules")
    assert not result["candidates"]
    assert result["coverage"]["out_of_scope"] == 1


def test_unrecorded_request_is_not_proof_of_an_empty_body(tmp_path: Path) -> None:
    cap = capture(entry({"id": PRIVATE}), entry())
    result = analyze(cap, tmp_path / "rules")
    assert not result["candidates"]
    assert result["coverage"]["unrecorded_requests"] == 1
    assert result["coverage"]["status"] == "partial"


def test_irrelevant_large_plaintext_request_content_is_not_parsed(tmp_path: Path) -> None:
    consumer = entry(request={})
    consumer["request"]["postData"] = {"mimeType": "text/plain", "text": "x" * (MAX_TEXT_BYTES + 1)}
    cap = capture(entry({"id": PRIVATE}), consumer, entry(request={"ref": PRIVATE}))
    result = analyze(cap, tmp_path / "rules")
    assert len(result["candidates"]) == result["coverage"]["out_of_scope"] == 1
    assert result["coverage"]["status"] == "complete"


def test_malformed_header_list_cannot_hide_a_content_type_conflict(tmp_path: Path) -> None:
    consumer = entry(request={"ref": PRIVATE})
    consumer["request"]["headers"] = [None, {"name": "Content-Type", "value": "text/plain"}]
    cap = capture(entry({"id": PRIVATE}), consumer)
    result = analyze(cap, tmp_path / "rules")
    assert not result["candidates"] and result["coverage"]["invalid"] == 1


def test_projection_cap_is_visible_and_does_not_hide_other_consumers(tmp_path: Path) -> None:
    consumer = entry(request={"ref": PRIVATE})
    consumer["request"]["headers"] = [{"name": "X", "value": ""}] * 1025
    cap = capture(entry({"id": PRIVATE}), consumer, entry(request={"ref": PRIVATE}))
    selection = {"exchange_id": cap.exchanges[1].id, "location": "/request/postData/mimeType",
                 "representation": "mimeType", "change_id": "fixture"}
    result = analyze(cap, tmp_path / "rules", scenario={"representation_selections": [selection]})
    assert result["coverage"]["limited_views"] == 1 and result["coverage"]["unknown_remainder"]
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["consumer"]["exchange_id"] == cap.exchanges[2].id


def test_aliases_cannot_fake_an_alternative(tmp_path: Path) -> None:
    cap = capture(entry({"id": "synthetic"}))
    with pytest.raises(Har2LoadError, match="Invalid correlation rules"):
        analyze(cap, tmp_path / "rules", rule(cap), rule(cap, id_="alias", src='$["id"]'))


def test_opt_in_mode_has_no_runtime_or_network_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inert = "__import__('os').system('not-a-command')"
    consumer = entry(request={"ref": inert})
    consumer["request"]["postData"]["mimeType"] = "application/vnd.example+json; charset=UTF-8"
    cap = capture(entry({"id": inert}), consumer)
    path = write(tmp_path / "rules", [rule(cap)])
    grouping = StepGrouper().group(cap)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Unexpected analysis fallback or side effect.")

    with monkeypatch.context() as patch:
        for target, attr in [(CandidateAnalyzer, "analyze"), (socket, "socket"),
                             (subprocess, "Popen"), (os, "system")]:
            patch.setattr(target, attr, forbidden)
        result = analyze_rules(cap, grouping, {}, path)
    assert result["candidates"] and inert not in json.dumps(result)


@pytest.mark.parametrize("override", [
    {"id": PRIVATE + "!"}, {"source_exchange_id": "ex_" + "f" * 64 + "_000000"},
    {"source_path": "$..id"}, {"request_path": "$[*]"}, {"source_path": "$[?(@.flag)]"},
    {"source_path": True}, {"id": ["nested"]}, {"script": PRIVATE},
    {"url": "https://example.invalid/"}, {"source_path": "$" + ".x" * 65},
])
def test_invalid_rule_shape_ids_and_selectors_are_value_free(override: Any, tmp_path: Path) -> None:
    cap = capture(entry({"id": PRIVATE}))
    with pytest.raises(Har2LoadError) as error:
        analyze(cap, tmp_path / "rules", {**rule(cap), **override})
    assert error.value.code == "CORRELATION_RULES_INVALID"
    assert PRIVATE not in str(error.value)


@pytest.mark.parametrize("payload", [b"", b"[]", b"\xff", b"[" * 70 + b"]" * 70,
    b'{"rules":[],"schema_version":"1.0"}', b'{"rules":null,"rules":[],"schema_version":"1.0"}',
    b'{"rules":[null],"schema_version":1}', b" " * (64 * 1024 + 1)])
def test_rejects_bad_rules_file_without_echoing_path(payload: bytes, tmp_path: Path) -> None:
    cap = capture(entry())
    path = tmp_path / PRIVATE
    path.write_bytes(payload)
    with pytest.raises(Har2LoadError) as error:
        analyze_rules(cap, StepGrouper().group(cap), {}, path)
    assert PRIVATE not in str(error.value)


def test_missing_and_non_regular_rules_inputs_fail_without_path(tmp_path: Path) -> None:
    cap = capture(entry())
    paths = [tmp_path / PRIVATE, tmp_path]
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "pipe"
        os.mkfifo(fifo)
        paths.append(fifo)
    for path in paths:
        with pytest.raises(Har2LoadError) as error:
            analyze_rules(cap, StepGrouper().group(cap), {}, path)
        assert PRIVATE not in str(error.value)


@pytest.mark.parametrize("limit,n", [("links", 1), ("candidates", 1), ("path_probes", 3),
                                     ("scan_bytes", 1), ("exchanges", 2)])
def test_limits_return_only_complete_alternative_sets(
    limit: str, n: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    cap = capture(entry({"id": PRIVATE}), entry({"id": PRIVATE}, {"ref": PRIVATE}),
                  entry(request={"ref": PRIVATE}))
    monkeypatch.setitem(module._LIMITS, limit, n)
    result = analyze(cap, tmp_path / "rules", rule(cap), rule(cap, 1, id_="alt"))
    coverage = result["coverage"]
    assert coverage["status"] == "partial" and coverage["unknown_remainder"]
    assert coverage["truncated"] == 1
    assert coverage["links"] == sum(len(c["alternatives"]) for c in result["candidates"])
    assert len(result["candidates"]) <= 1


def test_private_rules_and_candidates_are_deterministic_no_writes(tmp_path: Path) -> None:
    cap = capture(entry({"id": PRIVATE}), entry(request={"ref": PRIVATE}))
    order, original = StepGrouper().group(cap), deepcopy(cap)
    path = write(tmp_path / PRIVATE, [rule(cap, id_="privateName")])
    before = path.read_bytes()
    first = analyze_rules(cap, order, {}, path)
    second = analyze_rules(cap, order, {}, path)
    assert first == second and cap == original
    assert "privateName" not in json.dumps(first["coverage"])
    assert PRIVATE not in json.dumps(first)
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]
