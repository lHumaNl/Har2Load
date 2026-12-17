"""Private JSON shape sketches; ordinal equality hints are local to a single view."""

from itertools import islice
from typing import cast

from har2load.binding_locations import SourceViews
from har2load.candidates import _key
from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.values import parse_json_text

type Row = dict[str, JSONValue]


class _Sketch:
    def __init__(self) -> None:
        self.aliases: dict[tuple[str, object], int] = {}
        self.remaining = 100_000
        self.partial = False

    def field(self, value: JSONValue, depth: int = 0) -> Row:
        self.remaining -= 1
        if self.remaining < 0:
            raise Har2LoadError("FIELD_MAP_LIMIT", "Too many fields; inspect individual JSON.", 3)
        if isinstance(value, (list, dict)):
            array = isinstance(value, list)
            maximum = 0 if depth >= 6 else 3 if array else 40
            truncated = len(value) > maximum
            self.partial |= truncated
            row: Row = {"type": "array" if array else "object", "count": len(value),
                        "partial": truncated}
            if isinstance(value, list):
                row["items"] = [self.field(v, depth + 1) for v in value[:maximum]]
            else:
                row["fields"] = {k: self.field(v, depth + 1)
                                 for k, v in islice(value.items(), maximum)}
            return row
        token = _key(value)
        return {"type": token[0], "alias": self.aliases.setdefault(token, len(self.aliases))}

    def body(self, views: SourceViews, entity: str, side: str) -> Row:
        try:
            body = views.body(entity, side)
            if body.view_status != "available" or body.text is None:
                return {"view": body.view_status}
            mime = views.media(entity, side)
            if not (mime == "application/json" or mime.endswith("+json")):
                return {"view": "not_declared_json"}
            document = parse_json_text(body.text)
        except Har2LoadError as exc:
            self.partial = True
            return {"view": exc.code}
        return self.field(document)


def field_map(capture: Capture, model: Row) -> Row:
    views = SourceViews(capture, cast(list[JSONValue], model.get("representation_selections", [])))
    sketch = _Sketch()
    entries: list[JSONValue] = []
    for exchange in capture.exchanges:
        entries.append({"index": exchange.index,
                        "request": sketch.body(views, exchange.id, "request"),
                        "response": sketch.body(views, exchange.id, "response")})
    return {"entries": entries, "partial": sketch.partial, "index_base": 0,
            "scope": "selected_json_shape_only", "alias_policy": "local_scalar_equality_only"}
