"""Plain data types shared by the rules, agent, store and UI.

Every finding and option carries EvidenceRefs (record id + version + field) so a
reviewer can trace each statement back to the exact source record version.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Option feasibility values. Only "feasible" options may be presented as workable.
FEASIBLE = "feasible"
CONDITIONAL = "conditional"  # computable, but depends on a pending approval or unverified input
BLOCKED = "blocked"  # depends on unverified eligibility, an unapproved label or a missing certificate
UNSUPPORTED = "unsupported"  # proposed by someone, but no evidence the action exists


@dataclass(frozen=True)
class EvidenceRef:
    record_id: str
    version: int
    record_type: str
    field: str | None = None

    def label(self) -> str:
        suffix = f" · {self.field}" if self.field else ""
        return f"{self.record_id} v{self.version}{suffix}"


@dataclass(frozen=True)
class Record:
    record_id: str
    version: int
    type: str
    source_system: str
    effective_at: str
    keys: dict[str, Any]
    data: dict[str, Any]

    def ref(self, field_path: str | None = None) -> EvidenceRef:
        return EvidenceRef(self.record_id, self.version, self.type, field_path)

    @property
    def is_manual(self) -> bool:
        """True when this version was typed in through the UI rather than read from a source system."""
        return bool(self.data.get("_manual"))

    def unverified(self) -> dict[str, Any]:
        """Approval or eligibility values that were self-declared by manual entry."""
        return dict((self.data.get("_manual") or {}).get("unverified", {}))


@dataclass(frozen=True)
class Claim:
    """A statement extracted from unstructured text. The quote must appear verbatim."""

    claim_type: str
    subject: str
    value: str
    quote: str
    source: EvidenceRef


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # critical | warning
    title: str
    detail: str
    evidence: tuple[EvidenceRef, ...]
    references: tuple[str, ...] = ()
    needs_human: bool = False
    hold: bool = False  # plan of record must not proceed as-is

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence", _unique(self.evidence))


@dataclass(frozen=True)
class Option:
    option_id: str
    title: str
    action: str
    owner: str
    addresses: tuple[str, ...]
    feasibility: str
    latest_action_date: str | None
    resulting_etd: str | None
    delay_days: int | None
    est_cost_usd: float | None
    cost_breakdown: dict[str, float] = field(default_factory=dict)
    packaging_at_risk_usd: float | None = None
    approvals_required: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    conditions: tuple[str, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    timeline: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence", _unique(self.evidence))


def _unique(refs: tuple[EvidenceRef, ...]) -> tuple[EvidenceRef, ...]:
    """Drop repeated evidence references, keeping first-seen order."""
    return tuple(dict.fromkeys(refs))


@dataclass(frozen=True)
class ToolRequest:
    name: str
    args: dict[str, Any]
    reason: str
