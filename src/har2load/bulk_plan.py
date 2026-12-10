"""Read a private binding plan without opening or resolving its workspace."""

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from har2load.domain import Har2LoadError, JSONValue
from har2load.parameters import _IDENTIFIER, MAX_PURPOSE_LENGTH
from har2load.serialization import metadata_object
from har2load.values import matches_type
from har2load.workspace import MAX_REVISIONS, read_limited

_MAX_PLAN_BYTES = 1024 * 1024
_MAX_RULES = 16
_MAX_EXCLUSIONS = 4096
_PLAN_KEYS = {"schema_version", "workspace", "base_revision", "rules"}
_SITE_ID = re.compile(r"site_[0-9a-f]{48}")
_URI = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|[A-Za-z][A-Za-z0-9+.-]+:[/\\])")


@dataclass(frozen=True)
class Exclusion:
    site_id: str
    reason: str


@dataclass(frozen=True)
class PlanRule:
    variable_id: str
    purpose: str
    exclude: tuple[Exclusion, ...]


@dataclass(frozen=True)
class BindingPlan:
    workspace: Path
    workspace_ref: str
    base_revision: int
    sha256: str
    rules: tuple[PlanRule, ...]
    allow_partial: bool = False


def _invalid(message: str) -> Har2LoadError:
    return Har2LoadError("BULK_PLAN_INVALID", message, 3)


def _local_path(value: JSONValue) -> str:
    if (not isinstance(value, str) or not value.strip() or "\0" in value
            or not matches_type(value, "string") or value.startswith(("//", "\\\\"))
            or _URI.match(value)):
        raise _invalid("Expected a nonblank local path.")
    path = Path(value)
    if path.drive.startswith("\\\\") or (path.anchor and not path.is_absolute()):
        raise _invalid("Expected a relative or absolute local path.")
    return value


def plan_relative(plan: Path, argument: Path) -> Path:
    """Resolve an explicit artifact argument lexically, without dereferencing links."""
    return plan.absolute().parent / _local_path(str(argument))


def local_file_argument(value: str) -> Path:
    """Validate original CLI spelling before native Path normalization."""
    return Path(_local_path(value))


def _text(value: JSONValue) -> str:
    if (not isinstance(value, str) or len(value) > MAX_PURPOSE_LENGTH
            or not value.strip() or not matches_type(value, "string")):
        raise _invalid("Expected nonblank bounded text for the purpose or reason.")
    return value


def _exclusion(value: JSONValue, seen: set[str]) -> Exclusion:
    if not isinstance(value, dict) or value.keys() != {"site_id", "reason"}:
        raise _invalid("Invalid exclusion fields.")
    site = value["site_id"]
    if not isinstance(site, str) or not _SITE_ID.fullmatch(site) or site in seen:
        raise _invalid("Expected a valid, globally unique exclusion site identifier.")
    seen.add(site)
    return Exclusion(site, _text(value["reason"]))


def _rule(value: JSONValue, sites: set[str]) -> PlanRule:
    if not isinstance(value, dict) or value.keys() != {"variable_id", "purpose", "exclude"}:
        raise _invalid("Invalid binding rule fields.")
    variable, exclude = value["variable_id"], value["exclude"]
    if not isinstance(variable, str) or not _IDENTIFIER.fullmatch(variable):
        raise _invalid("Invalid variable identifier.")
    if not isinstance(exclude, list) or len(exclude) + len(sites) > _MAX_EXCLUSIONS:
        raise _invalid("Expected a bounded list of exclusions.")
    return PlanRule(variable, _text(value["purpose"]), tuple(_exclusion(v, sites) for v in exclude))


def _rules(value: JSONValue) -> tuple[PlanRule, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= _MAX_RULES:
        raise _invalid("Expected a nonempty bounded list of rules.")
    sites: set[str] = set()
    rules = tuple(_rule(v, sites) for v in value)
    if len({r.variable_id for r in rules}) != len(rules):
        raise _invalid("Rule variable identifiers must be unique.")
    return rules


def _read_document(path: Path) -> tuple[dict[str, JSONValue], str]:
    _local_path(str(path))
    try:
        raw = read_limited(path, _MAX_PLAN_BYTES, private=True)
    except Har2LoadError as error:
        # The underlying OS exception can contain the private filename.
        raise error from None
    try:
        return metadata_object(raw), sha256(raw).hexdigest()
    except Har2LoadError:
        raise _invalid("Expected a strict JSON plan object.") from None


def load_plan(path: Path) -> BindingPlan:
    """Hash the original bytes and anchor the workspace at the supplied plan's parent."""
    doc, digest = _read_document(path)
    if (doc.keys() not in (_PLAN_KEYS, _PLAN_KEYS | {"allow_partial"})
            or doc["schema_version"] != "1.0"):
        raise _invalid("Invalid binding plan fields or schema version.")
    revision, partial = doc["base_revision"], doc.get("allow_partial", False)
    if type(revision) is not int or not 1 <= revision <= MAX_REVISIONS:
        raise _invalid("Expected a valid workspace base revision.")
    if not isinstance(partial, bool):
        raise _invalid("Expected a boolean partial-coverage decision.")
    ref = _local_path(doc["workspace"])
    return BindingPlan(path.absolute().parent / ref, ref, revision, digest,
                       _rules(doc["rules"]), partial)
