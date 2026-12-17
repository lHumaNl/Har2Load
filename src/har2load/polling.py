"""Pinned, explicit polling groups and their recorded terminal-state evidence."""

import re
from collections.abc import Sequence
from typing import cast

from har2load import poll_conditions, row_loop_model
from har2load.binding_locations import SourceViews
from har2load.domain import Capture, Exchange, Har2LoadError, JSONValue
from har2load.http1_body import _outcome_issues
from har2load.jmeter_native_runtime import safe_name

type Row = dict[str, JSONValue]
DEFAULT_ATTEMPTS = 30
MAX_ATTEMPTS = 1000
MAX_DELAY_MS = 3_600_000
MAX_WIDTH = 8
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,47}")
_REQUIRED = {"name", "delay_ms", "until"}
_OPTIONAL = {"fail_when", "allowed_http_codes", "assert_outcome", "counter"}
_OPTIONS = {"max_attempts", "requests_per_attempt"} | _OPTIONAL
_COORDS = {"start", "end"}
_IDS = {"anchor_id", "exchange_ids"}


def _invalid(message: str) -> Har2LoadError:
    return Har2LoadError("POLLING_INVALID", message, 3, location="/polling_loops")


def _number(value: JSONValue, limit: int, key: str) -> int:
    if type(value) is not int or not 1 <= value <= limit:
        raise _invalid(f"Expected {key} in 1..{limit}.")
    return value


def _name(value: JSONValue) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or not safe_name(value):
        raise _invalid("Expected a nonreserved ASCII identifier, length 1–48.")
    return value


def _array(value: JSONValue) -> list[Row]:
    if (not isinstance(value, list) or len(value) > 64
            or not all(isinstance(item, dict) for item in value)):
        raise _invalid("Expected up to 64 polling declarations.")
    return cast(list[Row], value)


def expand(value: JSONValue, capture: Capture) -> list[JSONValue]:
    ids = [e.id for e in capture.exchanges]
    result: list[JSONValue] = []
    for spec in _array(value):
        if not _REQUIRED | _COORDS <= spec.keys() <= _REQUIRED | _COORDS | _OPTIONS:
            raise _invalid("Unexpected or missing compact polling fields.")
        _name(spec["name"])
        start = _number(spec["start"], len(ids) - 1, "start")
        end = _number(spec["end"], len(ids) - 1, "end")
        if not start <= end < start + MAX_ATTEMPTS:
            raise _invalid("Expected an ordered span of at most 1000 polling exchanges.")
        result.append({"max_attempts": DEFAULT_ATTEMPTS,
                       "requests_per_attempt": 1,
                       **{k: v for k, v in spec.items() if k not in _COORDS},
                       "anchor_id": ids[start - 1], "exchange_ids": list(ids[start:end + 1])})
    return result


def names(spec: Row) -> list[str]:
    suffixes = ["DelayMs", "MaxAttempts", "Done", "State", "Continue"]
    if "fail_when" in spec:
        suffixes.append("Failed")
    # Older revisions may explicitly reserve a counter name. Do not invent one.
    reserved = [str(spec["counter"])] if "counter" in spec else []
    return reserved + [str(spec["name"]) + end for end in suffixes]


def simple_status(spec: Row) -> str | None:
    """Only unambiguous string tokens survive JSON Extractor's conversion to text."""
    condition = cast(Row, spec["until"])
    token = condition.get("value")
    if ("fail_when" not in spec and not spec.get("assert_outcome")
            and condition["source"] == "response_json" and condition["operator"] == "equals"
            and isinstance(token, str) and token not in ("true", "false", "null")
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", token)):
        return token
    return None


def _http_options(spec: Row) -> None:
    if type(spec.get("assert_outcome", False)) is not bool:
        raise _invalid("Expected a boolean assert_outcome.")
    if "allowed_http_codes" not in spec:
        return
    codes = spec["allowed_http_codes"]
    if codes == ["2xx", "4xx"]:
        return
    if (isinstance(codes, list) and 2 <= len(codes) <= 16
            and all(type(c) is int and c // 100 in (2, 4) for c in codes)
            and len(set(codes)) == len(codes)
            and {c // 100 for c in cast(list[int], codes)} == {2, 4}):
        return
    if (not isinstance(codes, list) or not 2 <= len(codes) <= 17 or codes[0] != "2xx"
            or not all(type(c) is int and 400 <= c < 500 for c in codes[1:])
            or len(set(codes)) != len(codes)):
        raise _invalid("Expected distinct recorded 2xx and 4xx codes or an approved class list.")


def accepts(spec: Row, status: int) -> bool:
    codes = cast(list[JSONValue], spec.get("allowed_http_codes", []))
    if not codes:
        return 200 <= status < 400
    return status in codes or f"{status // 100}xx" in codes


def _check_spec(spec: Row) -> None:
    keys = _REQUIRED | _OPTIONS | _IDS
    if not keys - _OPTIONAL <= spec.keys() <= keys:
        raise _invalid("Unexpected or missing persisted polling fields.")
    _http_options(spec)
    name = _name(spec["name"])
    if "counter" in spec and spec["counter"] != name + "Count":
        _name(spec["counter"])
    _number(spec["delay_ms"], MAX_DELAY_MS, "delay_ms")
    limit = _number(spec["max_attempts"], MAX_ATTEMPTS, "max_attempts")
    width = _number(spec["requests_per_attempt"], MAX_WIDTH, "requests_per_attempt")
    ids = spec["exchange_ids"]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= min(MAX_ATTEMPTS, width * limit)
            or len(ids) % width or not all(isinstance(eid, str) for eid in ids)):
        raise _invalid("Require complete groups within the attempt and exchange limits.")
    poll_conditions.validate(spec["until"])
    if "fail_when" in spec:
        poll_conditions.validate(spec["fail_when"])


def _row_claims(layout: Row) -> tuple[set[str], set[str]]:
    ids: set[str] = set()
    exports: set[str] = set()
    for row in cast(list[Row], layout.get("row_loops", [])):
        ids.add(cast(str, row["producer_id"]))
        ids.update(cast(list[str], row["exchange_ids"]))
        exports.add(row_loop_model.counter_name(row))
        for i, template in enumerate(row_loop_model.templates(row)):
            exports.add(row_loop_model.body_name(row, i))
            exports.update(cast(str, f["name"]) for f in cast(list[Row], template["fields"]))
    return ids, exports


def validate(layout: Row, ordered: Sequence[str]) -> None:
    """Keep the preceding request outside all loops, including adjacent polls."""
    positions = {key: i for i, key in enumerate(ordered)}
    occupied, exports = _row_claims(layout)
    cursor = 0
    for spec in _array(layout["polling_loops"]):
        _check_spec(spec)
        anchor, ids = spec["anchor_id"], cast(list[str], spec["exchange_ids"])
        if not isinstance(anchor, str) or positions.get(anchor, -1) < cursor:
            raise _invalid("Require a separate preceding HTTP request before each poll.")
        start = positions[anchor] + 1
        cursor = start + len(ids)
        if ids != list(ordered[start:cursor]) or not occupied.isdisjoint([anchor, *ids]):
            raise _invalid("Polling must be contiguous, in HAR order and outside other loops.")
        for name in names(spec):
            if name in exports or re.search(r"_(?:matchNr|ALL|g\d*|\d+)$", name):
                raise _invalid("Colliding polling exports or reserved extractor suffix.")
            exports.add(name)


def recorded_status(entry: Exchange) -> int | None:
    """A nominal 200 does not override an explicit capture failure."""
    raw = entry.raw
    if not isinstance(raw, dict):
        return None
    request, response = raw.get("request"), raw.get("response")
    if not isinstance(request, dict) or not isinstance(response, dict):
        return None
    if any(_outcome_issues(raw, request, response)):
        return None
    return cast(int, response["status"])


def _status(views: SourceViews, eid: str) -> int:
    status = recorded_status(views.exchange(eid))
    if status is None:
        raise Har2LoadError("POLLING_EVIDENCE", "Failed capture or missing status.", 3,
                            entity_id=eid)
    return status


def outcome(spec: Row, attempt: int, status: int, text: str | None) -> str:
    """First terminal condition wins; never replace a failed HTTP status with success."""
    if not accepts(spec, status):
        return "http_error"
    if "fail_when" in spec and poll_conditions.matches(spec["fail_when"], status=status, text=text):
        return "failed"
    if poll_conditions.matches(spec["until"], status=status, text=text):
        return "complete"
    return "timeout" if attempt >= cast(int, spec["max_attempts"]) else "pending"


def _check_attempts(views: SourceViews, spec: Row) -> Row:
    ids = cast(list[str], spec["exchange_ids"])
    width = cast(int, spec["requests_per_attempt"])
    states: list[JSONValue] = []
    observed: set[int] = set()
    if not 200 <= _status(views, cast(str, spec["anchor_id"])) < 400:
        raise _invalid("The preceding request must have a successful recorded response.")
    needs_body = any(cast(Row, spec[k])["source"] != "response_code"
                     for k in ("until", "fail_when") if k in spec)
    for i, eid in enumerate(ids, 1):
        status = _status(views, eid)
        if i % width:
            if not 200 <= status < 400:
                raise _invalid("Recorded requests follow an HTTP failure inside an attempt.")
            continue
        text = None
        if accepts(spec, status):
            observed.add(status)
        if needs_body and accepts(spec, status):
            body = views.body(eid, "response")
            if body.view_status != "available" or body.text is None:
                raise Har2LoadError("POLLING_EVIDENCE", "Missing decision response text.", 3,
                                    entity_id=eid)
            text = body.text
        state = outcome(spec, i // width, status, text)
        if (state == "pending") == (i == len(ids)):
            raise Har2LoadError("POLLING_EVIDENCE", "Recorded span must end at the first terminal "
                                "decision; check conditions, boundaries and limit.", 3,
                                entity_id=eid)
        states.append(state)
    accepted = {status for status in observed if status >= 400}
    if "allowed_http_codes" in spec:
        codes = cast(list[JSONValue], spec["allowed_http_codes"])
        if not accepted or any(type(c) is int and c not in observed for c in codes):
            raise _invalid("An HTTP exception needs recorded evidence for this polling slot.")
    return {"start": views.exchange(ids[0]).index, "end": views.exchange(ids[-1]).index,
            "attempts": len(states), "requests_per_attempt": width,
            "accepted_4xx": list(sorted(accepted)),
            "states": states, "outcome": states[-1]}


def checks(scenario: Row, capture: Capture) -> list[JSONValue]:
    layout = scenario.get("jmeter_layout")
    if not isinstance(layout, dict) or not layout.get("polling_loops"):
        return []
    views = SourceViews(capture, cast(list[JSONValue], scenario["representation_selections"]))
    params = cast(Row, scenario["parameters"])
    occupied = {cast(str, e["exchange_id"]) for e in cast(list[Row], params["extractors"])}
    extensions = cast(Row, scenario["target_extensions"])
    occupied.update(cast(str, cast(Row, block["placement"])["exchange_id"])
                    for block in cast(list[Row], extensions["blocks"]))
    for var in cast(list[Row], params["variables"]):
        init = cast(Row, var["initialize"])
        if "exchange_id" in init:
            occupied.add(cast(str, init["exchange_id"]))
    _, reserved = row_loop_model._model_constraints(scenario)
    result: list[JSONValue] = []
    for spec in _array(layout["polling_loops"]):
        if not reserved.isdisjoint(names(spec)):
            raise _invalid("Polling name collides with a variable or input.")
        if not occupied.isdisjoint(cast(list[str], spec["exchange_ids"])):
            raise _invalid("Cannot fold response producers or authored blocks into polling.")
        result.append(_check_attempts(views, spec))
    return result


def reviewed_checks(scenario: Row, capture: Capture, audit: list[Row]) -> list[JSONValue]:
    """Flag slots without the same verified scalar coverage; never infer or bind an ID."""
    results = checks(scenario, capture)
    if not results:
        return results
    bindings = cast(list[Row], cast(Row, scenario["parameters"])["bindings"])
    linked: dict[str, set[str]] = {}
    for row in audit:
        if row["source_kind"] == "extracted" and row["status"] == "equal":
            binding = bindings[cast(int, row["binding_index"])]
            linked.setdefault(str(binding["exchange_id"]), set()).add(str(binding["variable_id"]))
    for check in cast(list[Row], results):
        start, end = cast(int, check["start"]), cast(int, check["end"])
        width = cast(int, check["requests_per_attempt"])
        uses_by_index = [linked.get(e.id, set()) for e in capture.exchanges[start:end + 1]]
        observed: set[str] = set().union(*uses_by_index)
        check["review_slots"] = [
            i + 1 for i in range(width)
            if not observed or any(uses != observed for uses in uses_by_index[i::width])]
    return results
