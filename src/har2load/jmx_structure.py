"""Private physical JMX inventory and lexical variable links, never an execution trace."""

import re
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from typing import cast
from xml.etree import ElementTree as ET

from har2load.domain import Har2LoadError, JSONValue
from har2load.jmx_donor import MAX_LABEL_LENGTH, Donor, DonorNode
from har2load.jmx_transfer import _pinned
from har2load.presentation import envelope
from har2load.private_output import publish_new
from har2load.serialization import canonical_bytes

type _Row = dict[str, JSONValue]
type _Index = dict[tuple[str, bool], list[str]]
_OPERATION = "jmx.structure"
_MAX_REPORT_BYTES = 32 * 1024 * 1024
_MAX_LINK_ROWS = 100_000
_MAX_EXAMPLES = 12
_JSON = "JSONPostProcessor"
_EMBEDDED = "elementProp[@name='TestPlan.user_defined_variables']"
_EXTRACTORS = {
    _JSON: ("JSONPostProcessor.referenceNames", "JSONPostProcessor.match_numbers"),
    "JMESPathExtractor": ("JMESExtractor.referenceName", "JMESExtractor.matchNumber"),
    "RegexExtractor": ("RegexExtractor.refname", "RegexExtractor.match_number"),
    "BoundaryExtractor": ("BoundaryExtractor.refname", "BoundaryExtractor.match_number"),
}
_COMPONENTS = (
    "ThreadGroup", "TestFragmentController", "ModuleController", "TransactionController",
    "GenericController", "LoopController", "HTTPSamplerProxy", "CounterConfig", "Arguments",
    "WhileController", "IfController", "ConstantTimer", "ResponseAssertion", "UserParameters",
    "JSR223PreProcessor", "JSR223PostProcessor", *_EXTRACTORS,
)
_FIELDS = {
    "Scope.variable", "Argument.value", "Header.value", "LoopController.loops",
    "IfController.condition", "WhileController.condition", "ConstantTimer.delay",
    "JMESExtractor.jmesPathExpr",
    "HTTPSampler.path", "HTTPSampler.domain", "HTTPSampler.protocol", "HTTPSampler.port",
}
_NAME = rf"[\w.-]{{1,{MAX_LABEL_LENGTH}}}"
_SIMPLE = re.compile(_NAME)
_DIRECT = re.compile(rf"({_NAME})\}}")
_LOOKUP = re.compile(rf"__V\(({_NAME})\)\}}")
# Only recognize the two index shapes emitted by the generator; never compute an offset.
_INDEXED = re.compile(
    rf"__V\(({_NAME})_\$\{{(?:({_NAME})|__intSum\(\$\{{({_NAME})\}},1\))\}}\)\}}"
)
_POLL = re.compile(rf"__regexFunction\(\^pending\$,[$]{{JMeterThread.last_sample_ok}},1,,false,"
                   rf"{_NAME},({_NAME})\)\}}")
_POLL_LIMIT = (r"__regexFunction\(\^\(\?:\$\{" + _NAME + r"\}\|1000\)\$,false,1,,"
               r"\$\{JMeterThread\.last_sample_ok\}," + _NAME + ",")
_POLL_COUNT = re.compile(_POLL_LIMIT + rf"({_NAME})\)\}}")
_POLL_STATUS = re.compile(
    r"__regexFunction\(\^[A-Za-z][A-Za-z0-9_-]{0,63}\(\?!\[\\s\\S\]\),false,1,,\$\{"
    + _POLL_LIMIT + rf"{_NAME}\)\}},{_NAME},({_NAME})\)\}}")
_PATTERNS = (("variable", _DIRECT), ("lookup", _LOOKUP), ("indexed", _INDEXED), ("poll", _POLL),
             ("poll", _POLL_STATUS), ("poll", _POLL_COUNT))
_NUMBERED = re.compile(rf"({_NAME})_[1-9][0-9]*")
_BEGIN = re.compile(r"\$\{")
_POLL_READ = re.compile(r"vars\.get\('([A-Za-z][A-Za-z0-9_]{0,63})'\)")
_INTEGER = re.compile(r"-?[0-9]{1,19}")
_BOOL = {"true": True, "false": False}
_LIMITS = (
    "Physical preorder, including disabled components. Routes are controller label matches, "
    "not expanded calls. Samplers recognized by tag suffix Sampler or SamplerProxy.",
    "Global name candidates only; no scope, order, enabled-state or live availability proof. "
    "UDV, counters, loop indices and four native extractor types define names here. "
    "JMeterThread.last_sample_ok is an engine variable.",
    "Lexical stringProp references, variable scope and simple __V including generated indexed "
    "forms. No function evaluation, script analysis, plugin loading or external files. "
    f"Names use word characters, dots or hyphens, at most {MAX_LABEL_LENGTH} characters. "
    "Unrecognized "
    "expressions can contain recognized nested references.",
    "Names are private. URL-like, query-bearing, oversized or multiline labels omitted. "
    "Missing or nonliteral numeric and boolean settings are null.",
)


def _limit() -> Har2LoadError:
    return Har2LoadError("JMX_STRUCTURE_LIMIT", "Structure exceeds report limits.", 3)


def _label(text: str) -> str | None:
    if len(text) > MAX_LABEL_LENGTH or not text.isprintable() or "//" in text or "?" in text:
        return None
    return text


def _name(text: str) -> str | None:
    return text if _SIMPLE.fullmatch(text) else None


def _int(text: str) -> int | None:
    return int(text) if _INTEGER.fullmatch(text) else None


def _properties(element: ET.Element) -> dict[str, str]:
    # Treat duplicate settings as unknown rather than silently choosing a value.
    result: dict[str, str] = {}
    for prop in element:
        if prop.tag in {"stringProp", "intProp", "longProp", "boolProp"}:
            key = prop.get("name", "")
            result[key] = "" if key in result else prop.text or ""
    return result


def _node(node: DonorNode, sampler_index: int) -> _Row:
    element = node.element
    return {
        "id": node.id, "parent_id": node.parent_id, "position": int(node.id.split(".")[-1]),
        "type": _label(element.tag.rpartition("}")[2]),
        "name": _label(element.get("testname", "")),
        "enabled": _BOOL.get(element.get("enabled", "true").lower()),
        "sampler_index": sampler_index if element.tag.endswith(("Sampler", "SamplerProxy"))
        else None,
    }


def _routes(donor: Donor) -> list[_Row]:
    # Index once: repeated calls and duplicate names must not multiply report size.
    paths: dict[str, tuple[str, ...]] = {}
    targets: dict[tuple[str, ...], list[str]] = defaultdict(list)
    modules: list[DonorNode] = []
    for node in donor.nodes.values():
        parent = paths[node.parent_id] if node.parent_id else ()
        paths[node.id] = (*parent, node.element.get("testname", ""))
        if node.element.tag == "ModuleController":
            modules.append(node)
        elif node.element.tag.endswith("Controller"):
            targets[paths[node.id]].append(node.id)
    return [_route(node, targets) for node in modules]


def _route(node: DonorNode, targets: dict[tuple[str, ...], list[str]]) -> _Row:
    collections = node.element.findall("collectionProp[@name='ModuleController.node_path']")
    path: tuple[str, ...] = ()
    if len(collections) == 1 and all(p.tag == "stringProp" for p in collections[0]):
        path = tuple(p.text or "" for p in collections[0])
    # The first segment represents the synthetic GUI root, not the physical TestPlan.
    matches = targets.get(path[1:], []) if all(path[1:]) else []
    return {"node_id": node.id, "path": [_label(part) for part in path],
            "target_count": len(matches),
            "target_node_id": matches[0] if len(matches) == 1 else None}


def _source(tag: str, props: dict[str, str], scope: str) -> str:
    if scope in {"variable", "unknown"}:
        return scope
    mode = props.get(tag + ".useHeaders", "false")
    return {"true": "response_headers", "false": "response_body",
            "request_headers": "request_headers", "URL": "url", "code": "response_code",
            "message": "response_message"}.get(mode, "unknown")


def _cardinality(match: int | None) -> str:
    if match is None:
        return "unknown"
    if match == -1:
        return "all"
    if match == 0:
        return "random"
    return "ordinal" if match > 0 else "unknown"


def _outputs(tag: str, props: dict[str, str]) -> list[_Row]:
    name_key, match_key = _EXTRACTORS[tag]
    names, matches = props.get(name_key, ""), props.get(match_key, "")
    if max(names.count(";"), matches.count(";")) >= _MAX_LINK_ROWS:
        raise _limit()
    keys = names.split(";") if tag == _JSON else [names]
    numbers = matches.split(";") if tag == _JSON else [matches]
    rows: list[_Row] = []
    for i, key in enumerate(keys):
        match = _int(numbers[i]) if len(numbers) == len(keys) else None
        rows.append({"name": _name(key), "match_number": match, "cardinality": _cardinality(match)})
    return rows


def _escaped(text: str, start: int) -> bool:
    cursor = start
    while cursor and text[cursor - 1] == "\\":
        cursor -= 1
    return (start - cursor) % 2 == 1


class _Study:
    def __init__(self) -> None:
        self.nodes: list[_Row] = []
        self.panels: list[_Row] = []
        self.counters: list[_Row] = []
        self.extractors: list[_Row] = []
        self.definitions: list[_Row] = []
        self.references: list[_Row] = []
        self.issues: list[_Row] = []
        self.index: _Index = defaultdict(list)
        self.tags: Counter[str] = Counter()
        self.samplers = self.unrecognized = 0

    def _check_size(self) -> None:
        if len(self.definitions) + len(self.references) >= _MAX_LINK_ROWS:
            raise _limit()

    def _define(self, node: DonorNode, name: str | None, kind: str, indexed: bool = False) -> None:
        self._check_size()
        if not name:
            self.issues.append({"code": "UNKNOWN_DEFINITION", "node_id": node.id})
        else:
            self.index[name, indexed].append(node.id)
        self.definitions.append({"node_id": node.id, "name": name,
                                 "kind": kind, "indexed": indexed})

    def _panel(self, node: DonorNode, table: ET.Element) -> None:
        keys: list[JSONValue] = []
        for arg in table.findall("collectionProp[@name='Arguments.arguments']/elementProp"):
            key = _name(_properties(arg).get("Argument.name", arg.get("name", "")))
            keys.append(key)
            self._define(node, key, "udv")
        self.panels.append({"node_id": node.id, "embedded": table is not node.element,
                            "keys": keys})

    def _counter(self, node: DonorNode, props: dict[str, str]) -> None:
        name = _name(props.get("CounterConfig.name", ""))
        reset = props.get("CounterConfig.reset_on_tg_iteration", "")
        self._define(node, name, "counter")
        self.counters.append({
            "node_id": node.id, "name": name,
            "start": _int(props.get("CounterConfig.start", "")),
            "incr": _int(props.get("CounterConfig.incr", "")),
            "per_user": _BOOL.get(props.get("CounterConfig.per_user", "")),
            "reset_on_tg_iteration": _BOOL.get(reset),
        })

    def _extractor(self, node: DonorNode, props: dict[str, str]) -> None:
        tag = node.element.tag
        scope = props.get("Sample.scope", "parent")
        if scope not in {"parent", "children", "all", "variable"}:
            scope = "unknown"
        variable = _name(props.get("Scope.variable", "")) if scope == "variable" else None
        concat = _BOOL.get(props.get("JSONPostProcessor.compute_concat", ""))
        outputs = _outputs(tag, props)
        self.extractors.append({
            "node_id": node.id, "parent_id": node.parent_id, "scope": scope,
            "source": _source(tag, props, scope), "scope_variable": variable,
            "compute_concat": concat, "outputs": cast(JSONValue, outputs),
        })
        if scope == "variable" and not variable:
            self.issues.append({"code": "UNKNOWN_SCOPE_VARIABLE", "node_id": node.id})
        for output in outputs:
            self._export(node, output, tag == _JSON and concat is True)

    def _export(self, node: DonorNode, output: _Row, concat: bool) -> None:
        name = cast(str | None, output["name"])
        indexed = output["cardinality"] == "all"
        self._define(node, name, "extractor", indexed)
        if indexed and name:
            self._define(node, name + "_matchNr", "match_count")
            if concat:
                self._define(node, name + "_ALL", "concat")

    def _use(self, node: DonorNode, prop: ET.Element, i: int, name: str, kind: str,
             index_variable: str | None = None) -> None:
        self._check_size()
        key = prop.get("name", "")
        self.references.append({"node_id": node.id, "property_index": i, "name": name,
                                "field": key if key in _FIELDS else None, "kind": kind,
                                "index_variable": index_variable})

    def _scan(self, node: DonorNode, prop: ET.Element, i: int) -> None:
        text = prop.text or ""
        key = prop.get("name", "")
        if key.lower().endswith(("script", "comments")):
            return
        poll = (key == "WhileController.condition" and text.startswith(
            "${__jexl3(${JMeterThread.last_sample_ok} && ${__jm__WC_"))
        if poll:
            for read in _POLL_READ.finditer(text):
                self._use(node, prop, i, read[1], "poll")
        # Visit every opener separately: nested counters and __jm__ indices are uses too.
        for token in _BEGIN.finditer(text):
            if _escaped(text, token.start()) or (poll and token.start() == 0):
                continue
            for kind, pattern in _PATTERNS:
                if match := pattern.match(text, token.end()):
                    index = (match[2] or match[3]) if pattern is _INDEXED else None
                    self._use(node, prop, i, match[1], kind, index)
                    break
            else:
                self.unrecognized += 1

    def _references(self, node: DonorNode) -> None:
        props = _properties(node.element)
        for i, prop in enumerate(node.element.iter("stringProp")):
            if prop.get("name") == "Scope.variable":
                if props.get("Sample.scope", props.get("Assertion.scope")) != "variable":
                    continue
                if name := _name(prop.text or ""):
                    self._use(node, prop, i, name, "scope")
            self._scan(node, prop, i)

    def visit(self, node: DonorNode) -> None:
        row = _node(node, self.samplers)
        self.nodes.append(row)
        self.samplers += row["sampler_index"] is not None
        tag = node.element.tag
        self.tags[tag] += 1
        if tag == "TestPlan":
            for table in node.element.findall(_EMBEDDED):
                self._panel(node, table)
        elif tag == "Arguments":
            self._panel(node, node.element)
        elif tag == "CounterConfig":
            self._counter(node, _properties(node.element))
        elif tag in _EXTRACTORS:
            self._extractor(node, _properties(node.element))
        elif tag in ("LoopController", "WhileController") and row["name"]:
            self._define(node, _name(f"__jm__{row['name']}__idx"), "loop_index")
        self._references(node)

    def _link(self, i: int, ref: _Row) -> None:
        name = cast(str, ref["name"])
        if name == "JMeterThread.last_sample_ok" and ref["kind"] != "indexed":
            ref.update(definition_count=0, possible_unresolved=False, definition_node_id=None,
                       engine_variable=True)
            return
        matches = self.index.get((name, ref["kind"] == "indexed"), [])
        if not matches and ref["kind"] != "indexed" and (match := _NUMBERED.fullmatch(name)):
            matches = self.index.get((match[1], True), [])
        ref.update(definition_count=len(matches), possible_unresolved=not matches,
                   definition_node_id=matches[0] if len(matches) == 1 else None)
        if not matches:
            self.issues.append({"code": "POSSIBLE_UNRESOLVED", "node_id": ref["node_id"],
                                "reference_index": i})

    def _counts(self, tables: dict[str, list[_Row]]) -> _Row:
        counts: _Row = {key: len(rows) for key, rows in tables.items()}
        counts.update(
            physical_samplers=self.samplers, unrecognized_expressions=self.unrecognized,
            variable_scope=sum(row["scope"] == "variable" for row in self.extractors),
            indexed_families=sum(bool(row["indexed"]) for row in self.definitions),
            possible_unresolved=sum(bool(r["possible_unresolved"]) for r in self.references),
        )
        return counts

    def finish(self, routes: list[_Row]) -> _Row:
        for route in routes:
            if route["target_count"] != 1:
                code = "AMBIGUOUS_MODULE" if route["target_count"] else "UNRESOLVED_MODULE"
                self.issues.append({"code": code, "node_id": route["node_id"]})
        for i, ref in enumerate(self.references):
            self._link(i, ref)
        tables = {"nodes": self.nodes, "module_routes": routes, "udv_panels": self.panels,
                  "counters": self.counters, "extractors": self.extractors,
                  "definitions": self.definitions, "references": self.references,
                  "issues": self.issues}
        return {"counts": self._counts(tables),
                "xml_counts": {tag: self.tags[tag] for tag in _COMPONENTS},
                **cast(_Row, tables)}


def _report(snapshot: Donor, study: _Study) -> tuple[_Row, bytes]:
    data = study.finish(_routes(snapshot))
    shared: _Row = {"donor_sha256": snapshot.sha256, "execution": "not_run", "index_base": 0,
                    "counts": data["counts"], "xml_counts": data["xml_counts"],
                    "limitations": list(_LIMITS)}
    raw = canonical_bytes({**data, **shared, "schema_version": "1.0", "kind": _OPERATION,
                           "contains_sensitive_data": True})
    if len(raw) > _MAX_REPORT_BYTES:
        raise _limit()
    return shared, raw


def structure(donor: Path, *, output: Path | None = None, donor_sha256: str | None = None) -> _Row:
    """Hash the same canonical private report with or without publishing it."""
    snapshot = _pinned(donor, donor_sha256)
    study = _Study()
    for node in snapshot.nodes.values():
        study.visit(node)
    shared, raw = _report(snapshot, study)
    if output is not None:
        publish_new(output, raw, prefix="JMX_STRUCTURE")
    return envelope(_OPERATION, {
        **shared, "output_sha256": sha256(raw).hexdigest(),
        "write_performed": output is not None, "contains_sensitive_data": False,
        "issue_examples_truncated": len(study.issues) > _MAX_EXAMPLES,
        "issue_examples": cast(JSONValue, study.issues[:_MAX_EXAMPLES]),
    })
