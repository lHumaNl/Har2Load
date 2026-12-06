"""Sparse producer configuration for native sampler fields. Never render or execute a request."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import cast
from xml.sax.saxutils import escape

from har2load import jmeter_extensions as extensions
from har2load import jmeter_runtime as runtime
from har2load import jmeter_sources as sources
from har2load.domain import JSONValue
from har2load.extension_runtime import declarations
from har2load.parameters import _IDENTIFIER
from har2load.response_headers import MAX_RESPONSE_HEADER_FIELDS
from har2load.runtime_types import (
    MAX_RUNTIME_FIELD_BYTES,
    MAX_RUNTIME_VALUE_BYTES,
    RuntimePlan,
    RuntimeSlot,
)

type _Row = dict[str, JSONValue]
type _Key = tuple[str, str]
type _Work = dict[str, list[_Row]]
_ITERATION = ("iteration_start", "")
_SETUP = (extensions.SETUP_EVENT, "")
_INVALID = "JMETER_RUNTIME_PLAN_INVALID"
_ENCODINGS = frozenset({"json", "form", "path", "header", "text"})


def field_name(variable_name: str, encoding: str) -> str:
    """Return a single exported variable name, never an expression."""
    if not _IDENTIFIER.fullmatch(variable_name) or encoding not in _ENCODINGS:
        raise runtime.RuntimeRejected(_INVALID)
    return variable_name if encoding == "text" else f"H2L_field_{encoding}_{variable_name}"


def _placement(placement: JSONValue) -> _Key:
    row = cast(_Row, placement)
    event = cast(str, row["event"])
    exchange = cast(str, row.get("exchange_id", ""))
    return _ITERATION if event == "session_start" else (event, exchange)


def _variable_keys(plan: RuntimePlan, variable: _Row) -> Iterator[_Key]:
    initializer = _placement(variable["initialize"])
    yield initializer
    source = cast(_Row, variable["source"])
    if source["kind"] == "extracted":
        yield "before_request", initializer[1]  # Invalidate before each producer attempt.
    if source["kind"] == "external":
        yield _ITERATION  # All external keys must be snapshotted before the first export.
    if variable["reset"] == "before_request":
        yield from (("before_request", r.id) for r in plan.requests)
    else:
        yield _ITERATION


def _slots(plan: RuntimePlan) -> Iterator[tuple[str, RuntimeSlot]]:
    for request in plan.requests:
        for template in runtime.templates(request):
            for part in template.parts:
                if isinstance(part, RuntimeSlot):
                    yield request.id, part


def _variables(plan: RuntimePlan, plain_binding_ids: frozenset[str]) -> Iterator[_Row]:
    derived: dict[str, dict[str, str]] = defaultdict(dict)
    headers: dict[str, list[str]] = defaultdict(list)
    declarations = cast(list[_Row], runtime._variables(plan))
    names = {cast(str, var["id"]): cast(str, var["name"]) for var in declarations}
    for _, slot in _slots(plan):
        if slot.encoding != "text" and slot.binding_id not in plain_binding_ids:
            derived[slot.variable_id][slot.encoding] = field_name(names[slot.variable_id],
                                                                  slot.encoding)
        if slot.encoding == "header":
            headers[slot.variable_id].append(slot.binding_id)
    for var in declarations:
        identifier = cast(str, var["id"])
        if identifier in derived:
            var["native_fields"] = cast(JSONValue, derived[identifier])
        if identifier in headers:
            var["header_bindings"] = cast(JSONValue, headers[identifier])
        yield var


def _config(key: _Key, work: _Work, registry: dict[str, object]) -> dict[str, object]:
    event, exchange = key
    blocks = work.get("blocks", [])
    return {
        "event": event, "request": {"id": exchange} if exchange else None,
        "variables": work.get("variables", []), "extractors": work.get("extractors", []),
        "extensions": {**registry, "blocks": blocks} if blocks else None,
        "state_key": runtime.STATE_KEY, "value_limit": MAX_RUNTIME_VALUE_BYTES,
        "field_limit": MAX_RUNTIME_FIELD_BYTES, "match_limit": runtime.MAX_MATCHES,
        "depth_limit": runtime.MAX_DEPTH, "header_field_limit": MAX_RESPONSE_HEADER_FIELDS,
        "generator_attempts": sources.REJECTION_ATTEMPTS,
    }


def _placements(plan: RuntimePlan, variables: Iterable[_Row], extractors: Iterable[_Row],
                blocks: Iterable[_Row]) -> Iterator[tuple[_Key, str, _Row]]:
    for variable in variables:
        for key in dict.fromkeys(_variable_keys(plan, variable)):
            yield key, "variables", variable
    for extractor in extractors:
        yield ("after_response", cast(str, extractor["exchange_id"])), "extractors", extractor
    for block in blocks:
        yield _placement(block["placement"]), "blocks", block


def _check_keys(plan: RuntimePlan, keys: Iterable[_Key]) -> None:
    allowed = {_ITERATION, *((event, r.id) for r in plan.requests
                            for event in ("before_request", "after_response"))}
    if set(keys) - allowed:
        raise runtime.RuntimeRejected(_INVALID)


def _configs(plan: RuntimePlan, plain_binding_ids: frozenset[str]
             ) -> Iterator[tuple[_Key, dict[str, object]]]:
    if extensions.enabled(plan):
        yield _SETUP, {"extensions": extensions.configuration(plan, setup=True)}
    registry = extensions.configuration(plan)
    schedule: defaultdict[_Key, _Work] = defaultdict(dict)
    for key, kind, row in _placements(plan, _variables(plan, plain_binding_ids),
                                      cast(list[_Row], runtime._extractors(plan)),
                                      cast(tuple[_Row, ...], registry["blocks"])):
        schedule[key].setdefault(kind, []).append(row)
    _check_keys(plan, schedule)
    for key, work in schedule.items():
        yield key, _config(key, work, registry)


def _validate(plan: RuntimePlan) -> None:
    for variable in plan.variables:
        name = variable.get("name")
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            raise runtime.RuntimeRejected(_INVALID)
    runtime.validate_runtime(plan)


def pending_configs(plan: RuntimePlan, budget: int) -> dict[_Key, str]:
    """Reserve only occupied scripts. Caller must replace every token before serialization."""
    _validate(plan)
    blocks = declarations(plan, "jmeter", "blocks")
    keys = dict.fromkeys(key for key, _, _ in _placements(plan, plan.variables,
                                                          plan.extractors, blocks))
    _check_keys(plan, keys)
    if extensions.enabled(plan):
        keys = {_SETUP: None, **keys}
    if sum(_SETUP_BYTES if key == _SETUP else _SCRIPT_BYTES for key in keys) > budget:
        raise runtime.RuntimeRejected("JMETER_OUTPUT_LIMIT")
    return {key: str(i) for i, key in enumerate(keys)}


def prepare_native(plan: RuntimePlan, budget: int, *,
                   plain_binding_ids: frozenset[str] = frozenset()) -> dict[_Key, str]:
    """Encode occupied events; explicitly editable native form rows use plain exports."""
    _validate(plan)
    if plain_binding_ids and not plain_binding_ids.issubset(
        slot.binding_id for _, slot in _slots(plan) if slot.encoding == "form"
    ):
        raise runtime.RuntimeRejected(_INVALID)
    result: dict[_Key, str] = {}
    for key, config in _configs(plan, plain_binding_ids):
        budget -= _SETUP_BYTES if key == _SETUP else _SCRIPT_BYTES
        result[key] = runtime._encode_configuration(config, budget)
        budget -= len(result[key])
    return result


def source_maps(plan: RuntimePlan, locations: dict[_Key, list[str]], artifact: str,
                requests: list[_Row]) -> list[_Row]:
    # Bindings live on native sampler properties, not the unrelated producer scripts.
    rows = runtime.source_maps(plan, locations, artifact, bindings=False)
    samplers = {cast(str, r["entity_id"]): cast(_Row, r["locator"]) for r in requests
                if r["kind"] == "request"}
    for exchange, slot in _slots(plan):
        if exchange not in samplers:
            raise runtime.RuntimeRejected(_INVALID)
        rows.append({"kind": "binding", "entity_id": slot.binding_id, "target": "jmeter",
                     "artifact": artifact,
                     "locator": {**samplers[exchange], "request_exchange_id": exchange}})
    return rows


# A bad header is local to that representation; other consumers keep the valid scalar.
# Failed numeric/boolean/null outputs pass a STRING marker to jsonScalar.
_EXPORT = r'''def derived = { v, value, encoding ->
    if (encoding == 'json') return jsonScalar(value)
    def text = scalarText(value)
    if (encoding == 'header') {
        if (text.toCharArray().any { (int) it < 32 || (int) it >= 127 }) {
            v.header_bindings.each { log.warn('ERROR_BINDING_' + it) }
            return 'ERROR_' + v.name
        }
        return text
    }
    def encoded = java.net.URLEncoder.encode(text, 'UTF-8').replace('*', '%2A').replace('%7E', '~')
    encoding == 'path' ? encoded.replace('+', '%20') : encoded
}
def publish = { v, value, ok ->
    vars.put(v.name, scalarText(value))
    v.native_fields?.each { encoding, name -> vars.put(name, derived(v, value, encoding)) }
    state.values[v.id] = [ok: ok, value: value]
}
def mark = { v -> publish(v, 'ERROR_' + v.name, false) }
def save = { v, value -> publish(v, checked(value, v.value_type), true) }
'''
_DISPATCH = r'''
if (cfg.event == 'iteration_start') {
    if (!state.started) { event('session_start'); state.started = true }
    event('iteration_start')
} else if (cfg.event == 'before_request') {
    cfg.variables.findAll { it.source.kind == 'extracted' &&
        it.initialize.exchange_id == cfg.request.id }.each { mark(it) }
    event('before_request')
    extensionRun()
} else {
    extract()
    event('after_response')
    extensionRun()
}
return null
'''
SCRIPT = runtime.IMPORTS + runtime.STATE + _EXPORT + runtime.PRODUCERS + (
    extensions.RUNTIME_SCRIPT + _DISPATCH)
_SCRIPT_BYTES = len(escape(SCRIPT).encode())
_SETUP_BYTES = len(escape(extensions.SETUP_SCRIPT).encode())
