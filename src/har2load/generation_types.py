"""Pure request-plan and target-artifact contracts; never a runner or native loader."""

from dataclasses import dataclass, field

from har2load.cookies import NativeCookie
from har2load.domain import Diagnostic, JSONValue
from har2load.runtime_types import RuntimePlan

GENERATION_PROFILE = "static_literals_v1"
MAX_GENERATED_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class NativeRequest:
    id: str
    group_id: str
    method: str
    url: str
    headers: tuple[tuple[str, str], ...] = ()
    body: bytes | None = None
    body_kind: str = "none"
    # Display provenance; constant folding still produces exactly the same wire URL.
    label_path_bindings: tuple[tuple[int, str], ...] = ()
    label_query_bindings: tuple[tuple[int, str], ...] = ()
    # Materialized positions (not HAR indices); these literals belong to a binding.
    bound_header_positions: tuple[int, ...] = ()
    bound_form_positions: tuple[int, ...] = ()


@dataclass(frozen=True)
class NativeGroup:
    id: str
    name: str
    exchange_ids: tuple[str, ...]


@dataclass(frozen=True)
class RequestPlan:
    requests: tuple[NativeRequest, ...]
    groups: tuple[NativeGroup, ...]
    diagnostics: tuple[Diagnostic, ...] = ()
    decisions: tuple[JSONValue, ...] = ()
    runtime: RuntimePlan | None = None
    initial_cookies: tuple[NativeCookie, ...] = ()
    jmeter_layout: dict[str, JSONValue] | None = None
    # Environment renderer only: ordinary lowering still omits transport-managed Host.
    jmeter_captured_hosts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    jmeter_host_placement: dict[str, tuple[str, int]] = field(default_factory=dict)
    jmeter_reserved_names: frozenset[str] = frozenset()  # Includes folded model variables.
    jmeter_ineligible_exports: frozenset[str] = frozenset()
    jmeter_verified_pools: dict[str, str] = field(default_factory=dict)  # ID -> policy, no values.
    review_short_fragment_titles: bool = False  # Only for pinned pre-0.26.0a2 bundle verification.
    review_custom_primary_alias: bool = False  # Only during pre-0.28 artifact verification.
    review_indexed_loops: bool = False  # Original 0.28 __jm__ / __intSum expression.
    review_poll_version: str | None = None  # Reproduce historical polling bundles only.


@dataclass(frozen=True)
class TargetBuild:
    target: str
    files: dict[str, bytes] = field(default_factory=dict)
    source_map: tuple[dict[str, JSONValue], ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    metadata: dict[str, JSONValue] = field(default_factory=dict)

    @property
    def status(self) -> str:
        return "blocked" if any(d.severity == "error" for d in self.diagnostics) else "generated"
