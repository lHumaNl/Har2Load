"""Expand explicit final-HAR coordinates. No inferred exclusions or business boundaries."""

from typing import cast

from har2load.binding_locations import SourceViews
from har2load.domain import Capture, Har2LoadError, JSONValue
from har2load.jmeter_layout import MAX_NODES
from har2load.media import mime_signature
from har2load.scenario import ScenarioEditor
from har2load.values import parse_json_text

type Row = dict[str, JSONValue]
_PARAMS = "/request/postData/params"


def require(condition: bool, message: str, location: str | None = None) -> None:
    if not condition:
        raise Har2LoadError("AUTHOR_PLAN_INVALID", message, 3, location=location)


def rows(value: JSONValue, path: str) -> list[Row]:
    require(isinstance(value, list) and all(isinstance(item, dict) for item in value),
            "Expected an array of objects.", path)
    return cast(list[Row], value)


def exchange(capture: Capture, index: JSONValue) -> str:
    require(type(index) is int and 0 <= index < len(capture.exchanges),
            "Index outside the pinned final capture.")
    return capture.exchanges[cast(int, index)].id


def _json_text(raw: JSONValue) -> bool:
    if not isinstance(raw, dict) or not isinstance(request := raw.get("request"), dict):
        return False
    data = request.get("postData")
    if not isinstance(data, dict) or data.get("params") != [] or "encoding" in data:
        return False
    mime, text = data.get("mimeType"), data.get("text")
    if not isinstance(mime, str) or not isinstance(text, str):
        return False
    signature = mime_signature(mime)
    if (not signature or not (signature[0] == "application/json" or signature[0].endswith("+json"))
            or any(k == "charset" and v not in ("utf-8", "utf8") for k, v in signature[1])):
        return False
    try:
        parse_json_text(text)
    except Har2LoadError:
        return False
    return True


def candidates(scenario: Row, capture: Capture) -> list[int]:
    pending = {c["exchange_id"] for c in rows(ScenarioEditor().conflicts(scenario, capture), "")
               if c["location"] == _PARAMS and c["status"] == "unresolved"}
    selections = list(cast(list[JSONValue], scenario["representation_selections"]))
    selections.extend({"exchange_id": eid, "location": _PARAMS, "representation": "text"}
                      for eid in pending)
    views = SourceViews(capture, selections)
    result = []
    for e in capture.exchanges:
        if e.id not in pending or not _json_text(e.raw):
            continue
        try:
            if views.body(e.id, "request").view_status == "available":
                result.append(e.index)
        except Har2LoadError:
            continue
    return result


def _choices(doc: Row, capture: Capture, scenario: Row) -> list[Row]:
    eligible = set(candidates(scenario, capture))
    result: list[Row] = []
    selected = doc.get("resolve_json_text", [])
    if not isinstance(selected, list):
        raise Har2LoadError("AUTHOR_PLAN_INVALID", "Expected JSON text indices or ranges.", 3)
    for spec in selected:
        span = spec if isinstance(spec, list) else [spec, spec]
        require(len(span) == 2 and all(type(i) is int for i in span), "Invalid JSON text range.")
        start, end = cast(list[int], span)
        require(0 <= start <= end < len(capture.exchanges), "Range outside final capture.")
        for i in range(start, end + 1):
            require(i in eligible, f"Index {i} is not a distinct unresolved JSON text candidate.")
            eligible.remove(i)
            result.append({"op": "resolve_representation", "exchange_id": exchange(capture, i),
                           "location": _PARAMS, "representation": "text"})
    for item in rows(doc.get("resolve", []), "/resolve"):
        require({"exchange", "location", "representation"} <= item.keys()
                <= {"exchange", "location", "representation", "header_index"}
                and isinstance(item["location"], str), "Invalid representation choice.")
        result.append({"op": "resolve_representation",
                       "exchange_id": exchange(capture, item["exchange"]),
                       **{k: v for k, v in item.items() if k != "exchange"}})
    require(len({(r["exchange_id"], r["location"]) for r in result}) == len(result),
            "Duplicate representation choice.")
    return result


def _steps(value: JSONValue, ids: list[str], start: int, prefix: str,
           *, business: bool = False) -> tuple[list[Row], int]:
    items = rows(value, "/layout")
    require(len(items) <= MAX_NODES, "Too many layout steps.")
    result: list[Row] = []
    for number, item in enumerate(items, 1):
        allowed = {"name", "end"} | ({"controller", "substeps"} if business else set())
        end = item.get("end")
        require(item.keys() <= allowed and "name" in item and type(end) is int
                and start <= end < len(ids), "Expected an inclusive, increasing step end.")
        stop = cast(int, end) + 1
        key = f"{prefix}{number}"
        step: Row = {"id": key, "name": item["name"], "exchange_ids": list(ids[start:stop])}
        if business:
            sub, cursor = _steps(item.get("substeps", []), ids, start, key + "_")
            require(not sub or cursor == stop, "Substeps must end with their parent.")
            step.update(controller=item.get("controller", "SC"), substeps=cast(JSONValue, sub))
        result.append(step)
        start = stop
    return result, start


def _layout(value: Row, capture: Capture) -> Row:
    require(value.keys() - {"row_loops", "polling_loops"} == {"uc_id", "name", "auth", "steps"},
            "Invalid layout keys.")
    ids = [e.id for e in capture.exchanges]
    auth, cursor = _steps(value["auth"], ids, 0, "auth")
    steps, end = _steps(value["steps"], ids, cursor, "step", business=True)
    require(bool(steps) and end == len(ids), "Steps must account for the entire final capture.")
    fragments: list[JSONValue] = []
    if auth:
        fragments.append({"name": "TF_Auth", "prerequisites": list(ids[:cursor]),
                          "prerequisite_steps": cast(JSONValue, auth)})
    fragments.append({"name": f"TF_{value['uc_id']}", "steps": [s["id"] for s in steps]})
    result: Row = {"uc_id": value["uc_id"], "name": value["name"],
                   "prerequisites": list(ids[:cursor]),
                   "steps": cast(JSONValue, steps), "fragments": fragments}
    if "row_loops" in value:
        from har2load.row_loop_model import expand

        result["row_loops"] = expand(value["row_loops"], capture)
    if "polling_loops" in value:
        from har2load import polling

        result["polling_loops"] = polling.expand(value["polling_loops"], capture)
    return result


def setup_operations(doc: Row, capture: Capture, scenario: Row) -> list[Row]:
    result = _choices(doc, capture, scenario)
    names = doc.get("group_names", [])
    groups = rows(scenario["groups"], "")
    require(isinstance(names, list) and (not names or len(names) == len(groups)),
            "Provide one group name per recorded group, or an empty array.")
    if names:
        result.extend({"op": "rename_group", "group_id": g["id"], "name": name}
                      for g, name in zip(groups, cast(list[JSONValue], names), strict=True))
    layout = doc.get("layout")
    if layout is not None:
        require(isinstance(layout, dict), "Expected a compact layout object.")
        if scenario["schema_version"] == "1.5":
            result.append({"op": "upgrade_jmeter_layout"})
        result.append({"op": "set_jmeter_layout", "layout": _layout(cast(Row, layout), capture)})
    return result
