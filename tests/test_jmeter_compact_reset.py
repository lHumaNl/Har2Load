"""Reset specialization contract; synthetic structural checks without native execution."""

from copy import deepcopy
from xml.sax.saxutils import escape

import pytest

from har2load import jmeter_compact_reset as compact
from har2load import jmeter_native_runtime as native
from har2load.domain import JSONValue
from har2load.jmeter_runtime import STATE_KEY
from har2load.runtime_types import RuntimePlan, RuntimeRequest, RuntimeTemplate


def _row(**overrides: JSONValue) -> dict[str, JSONValue]:
    return {"id": "v1", "name": "token", "value_type": "string", "reset": "iteration_start",
            "initialize": {"event": "after_response", "exchange_id": "r1"},
            "source": {"kind": "extracted", "extractor_id": "e1"}, **overrides}


def _config(*rows: dict[str, JSONValue]) -> dict[str, object]:
    return {"event": "before_request", "request": {"id": "r1"}, "variables": list(rows),
            "extractors": [], "extensions": None, "state_key": STATE_KEY}


def test_correlated_producer_specializes_only_the_before_request_event() -> None:
    request = RuntimeRequest("r1", RuntimeTemplate(("https://example.invalid",)), (), None)
    extractor: dict[str, JSONValue] = {"id": "e1", "exchange_id": "r1", "area": "response_body",
                                       "selector": {"dialect": "boundary_v1", "left": "[",
                                                    "right": "]"}}
    model = RuntimePlan((_row(),), (extractor,), (request,))
    configs = dict(native._configs(model, frozenset()))
    scripts = {key: compact.script(value) for key, value in configs.items()}
    before = scripts.pop(("before_request", "r1"))
    assert before and "vars.put('token', 'ERROR_token')" in before
    assert scripts == {("iteration_start", ""): None, ("after_response", "r1"): None}
    assert all(term not in before for term in ("Parameters", "Base64", "cfg.", "${", "sampler"))
    assert compact.MIN_SCRIPT_BYTES < len(escape(before).encode()) < native._SCRIPT_BYTES


@pytest.mark.parametrize("kind", ["string", "number", "integer", "boolean", "null"])
def test_direct_json_markers_keep_raw_state_separate_from_export(kind: str) -> None:
    result = compact.script(_config(_row(value_type=kind, json_export=kind)))
    assert result
    marker = "ERROR_token" if kind == "string" else '"ERROR_token"'
    assert f"vars.put('token', '{marker}')" in result
    assert "state.values['v1'] = [ok: false, value: 'ERROR_token']" in result
    assert "H2L_field_" not in result and "state.errors" not in result


def test_only_consumed_derivatives_are_written_with_json_quotes_where_needed() -> None:
    fields = {e: f"H2L_field_{e}_token" for e in ("json", "form", "header", "path")}
    config = _config(_row(native_fields=fields))
    original = deepcopy(config)
    result = compact.script(config)
    assert result and config == original
    assert "vars.put('token', 'ERROR_token')" in result
    for encoding, name in fields.items():
        marker = '"ERROR_token"' if encoding == "json" else "ERROR_token"
        assert f"vars.put('{name}', '{marker}')" in result
    assert result.count("vars.put(") == len(fields) + 1


@pytest.mark.parametrize("kind", ["literal", "generated", "external", "agent_code"])
def test_scope_resets_follow_producer_marks_and_do_not_initialize(kind: str) -> None:
    private = "${synthetic_opaque_text}"
    scoped = _row(id="v2", name="temporary", reset="before_request",
                  source={"kind": kind, "value": private}, purpose=private,
                  initialize={"event": "before_request", "exchange_id": private})
    result = compact.script(_config(scoped, _row()))
    assert result and private not in result
    assert result.index("state.values['v1']") < result.index("vars.put('temporary'")
    assert f"def state = vars.getObject('{STATE_KEY}')" in result
    assert "if (state == null)" in result and "initialInputs: Collections.unmodifiableMap([:])" in (
        result)
    assert "vars.get(" not in result  # Never read stale exports as input after losing state.
    scoped["initialize"] = {"event": "before_request", "exchange_id": "r1"}
    assert compact.script(_config(_row(), scoped)) is None


@pytest.mark.parametrize("overrides", [
    {"event": "iteration_start"}, {"event": "after_response"}, {"extensions": {"blocks": []}},
    {"extractors": [{"id": "e1"}]}, {"request": None}, {"request": {"id": "r1", "body": {}}},
    {"state_key": "${untrusted}"}, {"variables": []}, {"variables": [None]},
])
def test_declines_non_native_or_non_reset_configs(overrides: dict[str, object]) -> None:
    assert compact.script({**_config(_row()), **overrides}) is None


@pytest.mark.parametrize("overrides", [
    {"id": "v'\n"}, {"name": "${value}"}, {"native_fields": {"other": "ok"}},
    {"native_fields": {"json": "field\\name"}}, {"json_export": "unknown"},
    {"json_export": {}}, {"initialize": {"event": "before_request"}},
    {"initialize": {"event": "after_response", "exchange_id": "another"}},
])
def test_falls_back_instead_of_emitting_untrusted_or_unrelated_rows(
    overrides: dict[str, JSONValue],
) -> None:
    assert compact.script(_config(_row(**overrides))) is None


def test_checks_size_before_unrolling_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object) -> None:
        pytest.fail("Oversize group was traversed")

    monkeypatch.setattr(compact, "_writes", forbidden)
    assert compact.script(_config(*[_row()] * (compact._MAX_ROWS + 1))) is None
