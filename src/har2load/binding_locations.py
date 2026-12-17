"""Read-only selected source views and exact request destination validation.

These projections validate addresses and types; they are NOT emitted HTTP requests
or runtime substitutions. Capture bytes/raw entries are never modified.
"""

import math
import re
from dataclasses import replace
from decimal import Decimal
from typing import cast
from urllib.parse import parse_qsl, urlsplit

from har2load.change_diagnostics import model_record
from har2load.domain import Body, Capture, Exchange, Har2LoadError, JSONValue
from har2load.importer import HarImporter
from har2load.media import mime_signature
from har2load.presentation import resolve_pointer
from har2load.serialization import canonical_bytes
from har2load.values import MAX_TEXT_BYTES, check_text, matches_type, parse_json_text


def _bad(code: str = "BINDING_TARGET_INVALID", *,
         message: str = "Binding destination is unavailable, incompatible or ambiguous.",
         location: str | None = None) -> Har2LoadError:
    return Har2LoadError(code, message, 3, location=location)


def _object(value: JSONValue) -> dict[str, JSONValue]:
    if not isinstance(value, dict):
        raise _bad()
    return value


def _objects(value: JSONValue) -> list[dict[str, JSONValue]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise _bad()
    return cast(list[dict[str, JSONValue]], value)


def _pairs(value: JSONValue) -> list[tuple[str, str]]:
    result = []
    size = 0
    for item in _objects(value):
        if not isinstance(item.get("name"), str) or not isinstance(item.get("value"), str):
            raise _bad()
        name, text = cast(str, item["name"]), cast(str, item["value"])
        size += max(1, _bounded(name) + _bounded(text))
        if size > MAX_TEXT_BYTES:
            raise _bad("BINDING_VIEW_LIMIT")
        result.append((name, text))
    return result


def _form(text: str) -> list[tuple[str, str]]:
    _bounded(text)
    if re.search(r"%(?![0-9a-fA-F]{2})", text):
        raise _bad()
    try:
        return parse_qsl(text, keep_blank_values=True, encoding="utf-8", errors="strict")
    except (ValueError, UnicodeError):
        raise _bad() from None


def _bounded(text: str) -> int:
    try:
        return check_text(text)
    except Har2LoadError as error:
        raise _bad(
            "BINDING_VIEW_LIMIT" if error.code == "JSON_LIMIT_EXCEEDED"
            else "BINDING_TARGET_INVALID"
        ) from None


def _body_metadata(
    data: dict[str, JSONValue], representation: JSONValue, mime_override: str | None,
) -> dict[str, JSONValue]:
    """Copy only known scalar decoder inputs, never arbitrary nested extensions."""
    result: dict[str, JSONValue] = {}
    size = 0
    for key in ("mimeType", "encoding", "text", "comment"):
        if key == "mimeType" and mime_override is not None:
            size += _bounded(mime_override)
            result[key] = mime_override
            continue
        if key not in data or key == "text" and representation == "params":
            continue
        value = data[key]
        if not isinstance(value, str):
            raise _bad()
        size += _bounded(value)
        result[key] = value
    for key in ("size", "compression"):
        if key in data:
            value = data[key]
            if (type(value) not in (int, float, Decimal)
                    or not math.isfinite(cast(float, value))):
                raise _bad()
            result[key] = value
    if "params" in data and representation != "text":
        parameters: list[JSONValue] = []
        for item in _objects(data["params"]):
            parameter: dict[str, JSONValue] = {}
            for key in ("name", "value", "fileName", "contentType", "comment"):
                if key not in item:
                    continue
                value = item[key]
                if not isinstance(value, str):
                    raise _bad()
                size += max(1, _bounded(value))
                parameter[key] = value
            parameters.append(parameter)
            size += 1
            if size > MAX_TEXT_BYTES:
                raise _bad("BINDING_VIEW_LIMIT")
        result["params"] = parameters
    if size > MAX_TEXT_BYTES:
        raise _bad("BINDING_VIEW_LIMIT")
    return result


def _content_headers(section: dict[str, JSONValue]) -> list[JSONValue]:
    result: list[JSONValue] = []
    size = 0
    headers = section.get("headers", [])
    if not isinstance(headers, list):
        raise _bad()
    for item in headers:
        # Other headers and their vendor extensions cannot affect body decoding.
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        if cast(str, item["name"]).lower() != "content-type":
            continue
        value = item.get("value")
        if not isinstance(value, str):
            raise _bad()
        size += max(1, _bounded(value))
        if size > MAX_TEXT_BYTES:
            raise _bad("BINDING_VIEW_LIMIT")
        result.append({"name": "Content-Type", "value": value})
    return result


class SourceViews:
    """Per-validation cached projections of explicitly selected representations."""

    def __init__(self, capture: Capture, selections: list[JSONValue]) -> None:
        self.capture = capture
        self.exchanges = {exchange.id: exchange for exchange in capture.exchanges}
        self.selections = {
            (item["exchange_id"], item["location"]): item
            for item in _objects(selections)
        }
        self.conflicts = {
            (item.entity_id, item.location) for item in capture.diagnostics
            if item.code == "HAR_REPRESENTATION_CONFLICT"
        }
        self._bodies: dict[tuple[str, str], Body] = {}

    def exchange(self, entity_id: str) -> Exchange:
        if entity_id not in self.exchanges:
            raise _bad()
        return self.exchanges[entity_id]

    def selection(self, entity_id: str, location: str) -> dict[str, JSONValue] | None:
        result = self.selections.get((entity_id, location))
        if result is None and (entity_id, location) in self.conflicts:
            raise Har2LoadError("BINDING_REPRESENTATION_CONFLICT",
                                "Select an available source via inspect --section conflicts.", 3,
                                entity_id=entity_id, location=location)
        return result

    def body(self, entity_id: str, side: str) -> Body:
        key = entity_id, side
        if key in self._bodies:
            return self._bodies[key]
        exchange = self.exchange(entity_id)
        field = "postData" if side == "request" else "content"
        parent = f"/{side}/{field}"
        choice = self.selection(entity_id, parent + "/params")
        mime = self.selection(entity_id, parent + "/mimeType")
        original = exchange.request_body if side == "request" else exchange.response_body
        if choice is None and mime is None:
            self._bodies[key] = original
            return original
        source_section = _object(_object(exchange.raw).get(side))
        source_data = _object(source_section.get(field))
        mime_override: str | None = None
        if mime is not None:
            selected = source_data.get("mimeType")
            if mime["representation"] == "header":
                headers = source_section.get("headers", [])
                index = cast(int, mime["header_index"])
                if not isinstance(headers, list) or not 0 <= index < len(headers):
                    raise _bad()
                selected = _object(headers[index]).get("value")
            if not isinstance(selected, str):
                raise _bad()
            _bounded(selected)
            mime_override = selected
            projected_headers: list[JSONValue] = [{"name": "Content-Type", "value": selected}]
        else:
            projected_headers = _content_headers(source_section)
        try:
            data = _body_metadata(
                source_data, choice["representation"] if choice else None, mime_override
            )
        except (RecursionError, OverflowError):
            raise _bad("BINDING_VIEW_LIMIT") from None
        # Minimal decoder envelope, not a reconstructed/emitted HTTP request.
        section: dict[str, JSONValue] = {field: data, "headers": projected_headers}
        raw: dict[str, JSONValue] = {
            "request": {"method": "GET", "url": "https://har2load.invalid/"},
            "response": {"status": 0}, side: section,
        }
        try:
            payload = canonical_bytes({"log": {"entries": [raw]}})
            projected = HarImporter().parse(payload).exchanges[0]
        except (RecursionError, OverflowError):
            raise _bad("BINDING_VIEW_LIMIT") from None
        result = projected.request_body if side == "request" else projected.response_body
        self._bodies[key] = result
        return result

    def media(self, entity_id: str, side: str = "request") -> str:
        body = self.body(entity_id, side)
        mime = body.mime_type
        if not mime:
            section = _object(_object(self.exchange(entity_id).raw).get(side))
            candidates = [value for name, value in _pairs(section.get("headers", []))
                          if name.lower() == "content-type"]
            mime = candidates[0] if candidates else ""
        signature = mime_signature(mime)
        if signature is None or any(
            name == "charset" and value not in {"utf-8", "utf8"} for name, value in signature[1]
        ):
            raise _bad("BINDING_CAPABILITY_UNSUPPORTED")
        return signature[0]

    def for_extraction(self, body_producers: set[str] | None = None) -> Capture:
        if body_producers == set():
            return self.capture
        derived = []
        for exchange in self.capture.exchanges:
            if body_producers is not None and exchange.id not in body_producers:
                derived.append(exchange)
                continue
            try:
                body = self.body(exchange.id, "response")
            except Har2LoadError as error:
                if error.code == "BINDING_VIEW_LIMIT":
                    body = replace(exchange.response_body, text=None, view_status="limit_exceeded")
                elif error.code == "BINDING_REPRESENTATION_CONFLICT":
                    body = Body("unavailable")
                else:
                    body = Body("invalid", view_status="invalid")
            derived.append(replace(exchange, response_body=body))
        return replace(self.capture, exchanges=tuple(derived))


def _request_body(views: SourceViews, entity: str) -> tuple[str, str]:
    body = views.body(entity, "request")
    if body.view_status != "available" or body.text is None:
        raise _bad()
    _bounded(body.text)
    return body.text, views.media(entity)


def _resolve(document: JSONValue, pointer: JSONValue, field: str) -> JSONValue:
    if not isinstance(pointer, str):
        raise _bad(location=f"/location/{field}")
    try:
        return resolve_pointer(document, pointer)
    except Har2LoadError:
        raise _bad(message="JSON pointer does not exist in the selected request body.",
                   location=f"/location/{field}") from None


def _json_overlap(left: dict[str, JSONValue], right: dict[str, JSONValue]) -> bool:
    field = "pointer"
    if left["pointer"] == right["pointer"] and "inner_pointer" in left and "inner_pointer" in right:
        field = "inner_pointer"
    first, second = left[field], right[field]
    if not isinstance(first, str) or not isinstance(second, str):
        raise _bad(location=f"/location/{field}")
    # Embedded slashes in RFC 6901 keys are escaped, never path boundaries.
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


class JsonTargets:
    """Keep one strict tree per explicitly addressed document in this request only."""

    def __init__(self, views: SourceViews, entity: str) -> None:
        self.views, self.entity = views, entity
        self.documents: dict[str | None, JSONValue] = {}

    def _root(self) -> JSONValue:
        # None denotes the body; "" addresses a JSON string at the root of that body.
        if None not in self.documents:
            text, media = _request_body(self.views, self.entity)
            if media != "application/json" and not media.endswith("+json"):
                raise _bad("BINDING_CAPABILITY_UNSUPPORTED")
            try:
                self.documents[None] = parse_json_text(text)
            except Har2LoadError:
                raise _bad(message="Request body is not a supported JSON document.") from None
        return self.documents[None]

    def resolve(self, location: dict[str, JSONValue]) -> JSONValue:
        pointer = cast(str, location["pointer"])
        outer = _resolve(self._root(), pointer, "pointer")
        if "inner_pointer" not in location:
            return outer
        if not isinstance(outer, str):
            raise _bad(message="Expected a JSON string at the outer pointer.",
                       location="/location/pointer")
        if pointer not in self.documents:
            try:
                self.documents[pointer] = parse_json_text(outer)
            except Har2LoadError as error:
                code = ("BINDING_VIEW_LIMIT" if error.code == "JSON_LIMIT_EXCEEDED"
                        else "BINDING_TARGET_INVALID")
                raise _bad(code, message="Selected string is not a supported JSON document.",
                           location="/location/inner_pointer") from None
        return _resolve(self.documents[pointer], location["inner_pointer"], "inner_pointer")


class BindingLocations:
    """Validate locations on the selected source representation, without mutation."""

    def validate(
        self, parameters: dict[str, JSONValue], capture: Capture, selections: list[JSONValue],
    ) -> None:
        variables = {item["id"]: item for item in _objects(parameters.get("variables", []))}
        bindings = _objects(parameters.get("bindings", []))
        views = SourceViews(capture, selections)
        by_exchange: dict[str, list[int]] = {}
        for index, binding in enumerate(bindings):
            by_exchange.setdefault(cast(str, binding["exchange_id"]), []).append(index)
        for entity, indices in by_exchange.items():
            self._check_overlaps([bindings[index] for index in indices])
            targets = JsonTargets(views, entity)
            for index in indices:
                binding = bindings[index]
                with model_record("binding", index, binding, views.exchanges, field="/location"):
                    variable = variables.get(binding.get("variable_id"))
                    self._validate_target(binding, variable, targets)

    def _check_overlaps(self, bindings: list[dict[str, JSONValue]]) -> None:
        for index, left in enumerate(bindings):
            for right in bindings[index + 1:]:
                if self._overlap(_object(left["location"]), _object(right["location"])):
                    raise Har2LoadError("BINDING_OVERLAP", "Final binding destinations overlap.", 3,
                                        entity_id=cast(str, left["exchange_id"]),
                                        location="/parameters/bindings")

    def _validate_target(self, binding: dict[str, JSONValue], variable: dict[str, JSONValue] | None,
                         targets: JsonTargets) -> None:
        if variable is None:
            raise _bad(message="Referenced variable does not exist.", location="/variable_id")
        location = _object(binding["location"])
        value = self._target(location, targets)
        value_type = cast(str, variable["value_type"])
        if "url_encoding" in binding and (
                not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~-]+", value)
                or location["area"] == "request_path" and value in (".", "..")):
            raise _bad(message="Recorded URL field is not an unreserved token.")
        if location["area"] == "request_json":
            if not matches_type(value, value_type):
                field = "inner_pointer" if "inner_pointer" in location else "pointer"
                raise _bad("BINDING_TYPE_MISMATCH", location=f"/location/{field}",
                           message="JSON destination does not match the declared scalar type.")
        elif value_type == "null":
            raise _bad("BINDING_TYPE_MISMATCH", message="Destination does not accept a null value.")

    @staticmethod
    def _url(request: dict[str, JSONValue]) -> str:
        url = request.get("url")
        if not isinstance(url, str) or any(ord(char) <= 32 for char in url):
            raise _bad()
        _bounded(url)
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise _bad()
            _ = parsed.port
        except ValueError:
            raise _bad() from None
        return url

    def _target(self, location: dict[str, JSONValue], targets: JsonTargets) -> JSONValue:
        views, entity, area = targets.views, targets.entity, location["area"]
        if area == "request_json":
            return targets.resolve(location)
        if area in ("request_form", "request_text"):
            return self._body_target(location, *_request_body(views, entity))
        request = _object(_object(views.exchange(entity).raw).get("request"))
        if area == "request_header":
            pairs = _pairs(request.get("headers"))
            index = self._index(location, len(pairs))
            if pairs[index][0].lower() == "content-type":
                choice = views.selection(entity, "/request/postData/mimeType")
                if choice and (choice["representation"] != "header"
                               or choice.get("header_index") != index):
                    raise _bad("BINDING_SHADOWED_DESTINATION")
            return pairs[index][1]
        return self._url_target(views, entity, request, location)

    def _url_target(self, views: SourceViews, entity: str, request: dict[str, JSONValue],
                    location: dict[str, JSONValue]) -> str:
        if location["area"] == "request_path":
            path = urlsplit(self._url(request)).path
            parts = path.split("/")[1:] if path.startswith("/") else path.split("/") if path else []
            return parts[self._index(location, len(parts))]
        if location["area"] == "request_query":
            choice = views.selection(entity, "/request/queryString")
            pairs = (
                _pairs(request.get("queryString"))
                if choice and choice["representation"] == "queryString"
                else _form(urlsplit(self._url(request)).query)
            )
            return pairs[self._index(location, len(pairs))][1]
        raise _bad("BINDING_CAPABILITY_UNSUPPORTED")

    def _body_target(self, location: dict[str, JSONValue], text: str, media: str) -> str:
        area = location["area"]
        if area == "request_form" and media == "application/x-www-form-urlencoded":
            pairs = _form(text)
            return pairs[self._index(location, len(pairs))][1]
        if area == "request_text" and media.startswith("text/"):
            start, end = location.get("start"), location.get("end")
            if (type(start) is not int or type(end) is not int
                    or not 0 <= start <= end <= len(text)):
                raise _bad()
            return text[start:end]
        raise _bad("BINDING_CAPABILITY_UNSUPPORTED")

    @staticmethod
    def _index(location: dict[str, JSONValue], length: int) -> int:
        index = location.get("index")
        if type(index) is not int or not 0 <= index < length:
            raise _bad(message="Index does not identify a destination in the selected request.",
                       location="/location/index")
        return index

    @staticmethod
    def _overlap(left: dict[str, JSONValue], right: dict[str, JSONValue]) -> bool:
        if left["area"] != right["area"]:
            body_areas = {"request_text", "request_json", "request_form"}
            return left["area"] in body_areas and right["area"] in body_areas
        if left["area"] == "request_json":
            return _json_overlap(left, right)
        if left["area"] == "request_text":
            a, b = cast(int, left["start"]), cast(int, left["end"])
            c, d = cast(int, right["start"]), cast(int, right["end"])
            return a == c or max(a, c) < min(b, d) or a <= c < b or c <= a < d
        return left["index"] == right["index"]
