"""Checks that must all pass, in the same transaction that writes `dispatching`.

The worker gathers current facts from the grant service, policy store, approval,
and connector reads; this module only decides. Passing preflight authorizes one
dispatch under the operation's existing key, nothing else.
"""
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DispatchFacts:
    now: datetime
    grant_active: bool
    grant_scopes: frozenset[str]
    capability: str
    writes_enabled: bool
    approval_required: bool
    approval_status: str | None
    approved_plan_hash: str | None
    current_plan_hash: str
    approval_expires_at: datetime | None
    pinned_policy_version: int
    current_policy_version: int
    eligibility_violation: str | None
    fee_cents: int
    max_fee_cents: int
    pinned_versions: tuple[str, str]
    supported_versions: frozenset[tuple[str, str]]


def violations(facts: DispatchFacts) -> list[str]:
    """Every reason the operation must not be dispatched now, most fundamental first."""
    found = []
    if not facts.grant_active or facts.capability not in facts.grant_scopes:
        found.append("delegation_revoked")
    if not facts.writes_enabled:
        found.append("writes_disabled")
    if facts.pinned_versions not in facts.supported_versions:
        found.append("version_unsupported")
    if facts.approval_required:
        if facts.approval_status != "approved" or facts.approved_plan_hash != facts.current_plan_hash:
            found.append("approval_mismatch")
        elif facts.approval_expires_at is None or facts.now >= facts.approval_expires_at:
            found.append("approval_expired")
    if facts.current_policy_version != facts.pinned_policy_version:
        found.append("policy_changed")
    if facts.eligibility_violation:
        found.append(facts.eligibility_violation)
    if facts.fee_cents > facts.max_fee_cents:
        found.append("fee_constraint_exceeded")
    return found


# Holding keeps the operation prepared for a later attempt; every other violation aborts it.
HOLD = frozenset({"writes_disabled", "version_unsupported", "connector_unavailable", "provider_budget_exhausted"})


def disposition(found: list[str]) -> str:
    if not found:
        return "dispatch"
    return "hold" if set(found) <= HOLD else "abort"
