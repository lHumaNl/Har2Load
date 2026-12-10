"""Check or publish one complete HTTP/1.x preparation view without replaying traffic."""

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from har2load.domain import Diagnostic, Har2LoadError, JSONValue
from har2load.http1_body import body_issues
from har2load.http1_plan import SIDES, Block, Obj, Plan, has_pseudo, plan_entry, version
from har2load.http1_render import check_json_budget, render
from har2load.importer import load_entries
from har2load.presentation import envelope
from har2load.private_output import publish_new
from har2load.workspace import MAX_CAPTURE_BYTES, read_limited

_PREVIEW = 5  # Separate budgets keep body warnings from hiding protocol blockers.
_ENTRY_LIMIT = 65_536


@dataclass
class _Issues:
    counts: Counter[str] = field(default_factory=Counter)
    preview: list[Diagnostic] = field(default_factory=list)

    def add(self, issue: Diagnostic) -> None:
        self.counts[issue.code] += 1
        if len(self.preview) < _PREVIEW:
            self.preview.append(issue)


def _per_side() -> dict[str, Counter[str]]:
    return {s: Counter() for s in SIDES}


def _histogram(counts: dict[str, Counter[str]]) -> Obj:
    return {s: dict(c) for s, c in counts.items()}


@dataclass
class _Audit:
    versions: dict[str, Counter[str]] = field(default_factory=_per_side)
    pseudos: dict[str, Counter[str]] = field(default_factory=_per_side)
    plans: dict[int, Plan] = field(default_factory=dict)
    unchanged: int = 0
    absent_text: int = 0
    body_warnings: _Issues = field(default_factory=_Issues)
    blockers: _Issues = field(default_factory=_Issues)
    output_issue: Diagnostic | None = None

    def inspect(self, value: JSONValue, index: int) -> None:
        entry = value if isinstance(value, dict) else {}
        parts: dict[str, Obj] = {}
        for side in SIDES:
            part = entry.get(side)
            parts[side] = part if isinstance(part, dict) else {}
            label = version(parts[side])
            self.versions[side][label] += 1
            if has_pseudo(parts[side]):
                self.pseudos[side][label] += 1
        location = f"/log/entries/{index}"
        self._body(entry, parts, location)
        try:
            if (plan := plan_entry(entry, parts)) is not None:
                self.plans[index] = plan
            else:
                self.unchanged += 1
        except Block as exc:
            self.blockers.add(Diagnostic(exc.code, "error", "Exchange cannot be converted.",
                                         location=location + exc.pointer))

    def _body(self, entry: Obj, parts: dict[str, Obj], location: str) -> None:
        content = parts["response"].get("content")
        self.absent_text += not isinstance(content, dict) or "text" not in content
        for code in body_issues(entry, parts["request"], parts["response"]):
            self.body_warnings.add(Diagnostic("HTTP1_BODY_" + code, "warning",
                                              "Review recorded response-body evidence separately.",
                                              location=location + "/response"))

    def summary(self) -> Obj:
        blocked = self.blockers.counts.total()
        return {
            "entry_count": self.unchanged + len(self.plans) + blocked,
            "unchanged_count": self.unchanged, "convertible_count": len(self.plans),
            "blocked_count": blocked, "version_counts": _histogram(self.versions),
            "pseudo_header_entry_counts_by_version": _histogram(self.pseudos),
            "response_text_absent_count": self.absent_text,
            "body_warning_counts": dict(self.body_warnings.counts),
            "blocker_counts": dict(self.blockers.counts),
            "output_blocker": self.output_issue.code if self.output_issue else None,
            "diagnostic_preview_limit_per_category": _PREVIEW,
        }


def _analyze(raw: bytes) -> _Audit:
    check_json_budget(raw)
    entries = load_entries(raw)
    if len(entries) > _ENTRY_LIMIT:
        raise Har2LoadError("HTTP1_ENTRY_LIMIT", "Too many entries for offline conversion.", 3)
    audit = _Audit()
    for index, entry in enumerate(entries):
        audit.inspect(entry, index)
    return audit


def convert_http1(source: Path, output: Path | None) -> Obj:
    raw = read_limited(source, MAX_CAPTURE_BYTES, private=True)
    audit = _analyze(raw)
    rendered = _render_checked(raw, audit)
    written = output is not None and rendered is not None
    if output is not None and rendered is not None:
        publish_new(output, rendered, prefix="HTTP1")
    data = audit.summary() | {"capture_sha256": hashlib.sha256(raw).hexdigest(),
                              "output_sha256": hashlib.sha256(rendered).hexdigest()
                              if rendered is not None else None, "write_performed": written,
                              "redaction": "off", "contains_sensitive_data": True}
    blockers = [audit.output_issue] if audit.output_issue else audit.blockers.preview
    result = envelope("convert.http1", data, error=rendered is None,
                      diagnostics=tuple(blockers + audit.body_warnings.preview))
    result["truncated"] = any(i.counts.total() > _PREVIEW for i in (audit.blockers,
                                                                    audit.body_warnings))
    return result


def verify_http1_derivation(original: bytes, converted: bytes) -> None:
    """Prove an exact conversion before reusing original HAR entry indices (not header indices)."""
    if _render_checked(original, _analyze(original)) != converted:
        raise Har2LoadError("HTTP1_DERIVATION_MISMATCH",
                            "Imported HAR is not the exact conversion of the supplied file.", 3)


def _render_checked(raw: bytes, audit: _Audit) -> bytes | None:
    if audit.blockers.counts:
        return None
    try:
        return render(raw, audit.plans)
    except Har2LoadError as exc:
        if exc.code != "HTTP1_OUTPUT_LIMIT":
            raise
        audit.output_issue = Diagnostic(exc.code, "error", str(exc))
        return None
