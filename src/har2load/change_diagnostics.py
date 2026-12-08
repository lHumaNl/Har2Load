"""Value-free changeset diagnostics. Locations come from schemas, not arbitrary keys."""

import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from typing import cast

from har2load.domain import Exchange, Har2LoadError, JSONValue

type Record = dict[str, JSONValue]
# Only compact, human-readable declaration labels are useful in a default diagnostic.
_PUBLIC_LABEL = re.compile(r"[a-z]{1,12}[0-9]{0,3}(?:_[a-z]{1,12}[0-9]{0,3}){0,2}")
_RECORD_WORDS = {
    "binding": {"b", "bind", "binding"}, "variable": {"v", "var", "variable"},
    "extractor": {"e", "ext", "extractor"}, "helper": {"h", "helper"},
    "block": {"b", "block"},
}
_HAR_LOCATION = re.compile(
    r"/(?:request|response)(?:/(?:method|url|status|body|httpVersion|statusText"
    r"|(?:headers|queryString|cookies)(?:/(?:0|[1-9][0-9]{0,2})(?:/(?:name|value))?)?"
    r"|(?:postData|content)(?:/(?:mimeType|text|params|encoding|size))?))?"
)


class ParameterFieldError(Har2LoadError):
    """Keep the direct parameter-validator contract; enrich changeset parsing separately."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__("PARAMETER_INVALID", "Invalid parameter declaration.", 3, location=path)
        self.reason = reason


@contextmanager
def parsing(path: str, index: int | None = None) -> Iterator[None]:
    """Translate only at the input boundary; never include parser exception text."""
    try:
        yield
    except Har2LoadError as exc:
        message = str(exc) if exc.location or exc.code == "JMETER_LAYOUT_INVALID" else (
            "Invalid or unsupported operation shape." if index is not None
            else "Invalid changeset evidence shape."
        )
        if isinstance(exc, ParameterFieldError):
            message = exc.reason
        error = Har2LoadError("CHANGE_INVALID", message, 3, operation_index=index,
                              location=path + (exc.location or ""))
        error.record_id = exc.record_id  # A declaration label is not a verified exchange.
        raise error from None
    except (ValueError, TypeError, LookupError, RecursionError, ArithmeticError):
        raise Har2LoadError("CHANGE_INVALID", "Invalid or unsupported operation shape.", 3,
                            operation_index=index, location=path) from None


def verify_evidence(evidence: list[JSONValue], exchanges: Mapping[str, Exchange]) -> None:
    for index, item in enumerate(evidence):
        reference = cast(Record, item)  # Shape and pointer syntax checked by ChangeSet.parse.
        exchange = exchanges.get(cast(str, reference["exchange_id"]))
        if exchange is None:
            raise Har2LoadError("SCENARIO_INVALID", "Evidence references an unknown exchange.", 3,
                                location=f"/evidence/{index}/exchange_id")
        pointer = cast(str, reference["location"])
        try:
            lookup(exchange.raw, pointer)
        except Har2LoadError:
            # Missing input pointers can themselves contain tokens or private extension keys.
            safe = pointer if _HAR_LOCATION.fullmatch(pointer) else f"/evidence/{index}/location"
            raise Har2LoadError("EVIDENCE_PATH_MISSING",
                                "Evidence pointer does not exist in this original HAR entry.", 3,
                                entity_id=exchange.id, location=safe) from None


def lookup(value: JSONValue, pointer: str) -> JSONValue:
    """Resolve a shape-checked scenario pointer, preserving historical index semantics."""
    for part in pointer.split("/")[1:]:
        token = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif (isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", token)
              and int(token) < len(value)):
            value = value[int(token)]
        else:
            raise Har2LoadError("SCENARIO_INVALID", "Selected pointer does not exist.", 3)
    return value


def public_record_id(kind: str, identifier: JSONValue) -> str | None:
    if (isinstance(identifier, str) and _PUBLIC_LABEL.fullmatch(identifier)
            and identifier.split("_", 1)[0].rstrip("0123456789") in _RECORD_WORDS[kind]):
        return identifier
    return None


def _record_context(exc: Har2LoadError, kind: str, record: Record,
                    exchanges: Collection[str]) -> None:
    exc.record_id = public_record_id(kind, record.get("id"))
    owner = record.get("initialize", record.get("placement"))
    exchange = (owner if isinstance(owner, dict) else record).get("exchange_id")
    if isinstance(exchange, str) and exchange in exchanges:
        exc.entity_id = exchange


@contextmanager
def editing(index: int, operation: Record, exchanges: Collection[str]) -> Iterator[None]:
    try:
        yield
    except Har2LoadError as exc:
        exc.operation_index = index
        if exc.entity_id is None:
            exc.location = f"/operations/{index}" + (exc.location or "")
        for key in ("variable", "extractor", "binding", "helper", "block"):
            record = operation.get(key)
            if isinstance(record, dict):
                _record_context(exc, key, record, exchanges)
                break
        else:
            exchange = operation.get("exchange_id")
            if isinstance(exchange, str) and exchange in exchanges:
                exc.entity_id = exchange
        raise


@contextmanager
def model_record(kind: str, index: int, record: Record, exchanges: Collection[str],
                 *, field: str = "") -> Iterator[None]:
    try:
        yield
    except Har2LoadError as exc:
        exc.model_record = kind, index
        if exc.entity_id is None:
            exc.location = f"/parameters/{kind}s/{index}" + (exc.location or field)
        _record_context(exc, kind, record, exchanges)
        raise


def _attribute(exc: Har2LoadError, model: Record, operations: list[JSONValue]) -> None:
    if exc.model_record is None:
        if exc.location is None:
            exc.location = {"EXTENSION_INVALID": "/target_extensions",
                            "PARAMETER_INVALID": "/parameters"}.get(exc.code)
        return
    kind, row = exc.model_record
    records = cast(list[Record], cast(Record, model["parameters"])[kind + "s"])
    for index in reversed(range(len(operations))):
        op = cast(Record, operations[index])
        if op["op"] != f"upsert_{kind}" or cast(Record, op[kind])["id"] != records[row]["id"]:
            continue
        exc.operation_index = index
        model_path = f"/parameters/{kind}s/{row}"
        if exc.location and exc.location.startswith(model_path):
            suffix = exc.location[len(model_path):]
            exc.location = f"/operations/{index}/{kind}" + suffix
        return


def validate_final(validate: Callable[[], None], model: Record,
                   operations: list[JSONValue]) -> None:
    """Only an upsert of the exact surviving record owns its diagnostic; no prefix replay."""
    try:
        validate()
    except Har2LoadError as exc:
        _attribute(exc, model, operations)
        raise
