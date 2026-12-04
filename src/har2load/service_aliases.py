"""Optional UDV organization, never endpoint or initial-value overrides."""

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from har2load.domain import Har2LoadError
from har2load.serialization import metadata_object
from har2load.workspace import read_limited


@dataclass(frozen=True)
class UdvConfig:
    aliases: dict[str, str]
    groups: dict[str, list[str]]
    sha256: str


def load_config(path: Path) -> UdvConfig:
    raw = read_limited(path, 64 * 1024)
    try:
        obj = metadata_object(raw)
    except Har2LoadError:
        raise _invalid() from None
    aliases, groups = obj.get("aliases", {}), obj.get("groups", {})
    if (set(obj) - {"schema_version", "aliases", "groups"} or obj.get("schema_version") != "1.0"
            or not isinstance(aliases, dict) or len(aliases) > 1000
            or not all(isinstance(v, str) for v in aliases.values())
            or not isinstance(groups, dict) or len(groups) > 128
            or not all(isinstance(names, list) and all(isinstance(n, str) for n in names)
                       and (names or label in ("Base", "Target"))
                       for label, names in groups.items())):
        raise _invalid()
    return UdvConfig(cast(dict[str, str], aliases), cast(dict[str, list[str]], groups),
                     hashlib.sha256(raw).hexdigest())


def _invalid() -> Har2LoadError:
    return Har2LoadError("UDV_CONFIG_INVALID", "Expected a version 1.0 UDV naming/group map.")
