"""Classify connector results into lifecycle events and bounded retry schedules.

A dispatch is repeated only when the connector proves the request never left the
gateway, and then only under the same operation key. Every other uncertainty is
resolved by reading the provider, never by writing to it again.
"""
from dataclasses import dataclass
from enum import StrEnum
import hashlib

from .lifecycle import Event, State


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    KNOWN_REJECTION = "known_rejection"
    SAFE_PRE_DISPATCH_FAILURE = "safe_pre_dispatch_failure"
    AMBIGUOUS_OUTCOME = "ambiguous_outcome"
    INVALID_EVIDENCE = "invalid_evidence"
    VERIFICATION_UNAVAILABLE = "verification_unavailable"
    VERIFIED = "verified"
    ABSENT = "absent"


@dataclass(frozen=True)
class ConnectorGuarantees:
    idempotent_by_key: bool
    lookup_by_key: bool
    # None means a missing record never proves the write did not commit.
    absence_authoritative_after_seconds: int | None = None

    def autonomous_write_blocker(self) -> str | None:
        if not self.idempotent_by_key:
            return "connector_not_idempotent"
        if not self.lookup_by_key:
            return "connector_cannot_reconcile"
        return None


@dataclass(frozen=True)
class RetryPolicy:
    base_delay_seconds: float = 5
    multiplier: float = 3
    max_delay_seconds: float = 900
    jitter_ratio: float = 0.2
    max_dispatch_attempts: int = 3
    max_verification_attempts: int = 10
    max_unresolved_age_seconds: float = 86_400
    hold_delay_seconds: float = 60

    def delay(self, attempt: int, operation_id: str) -> float:
        """Exponential backoff with jitter that is stable per operation and attempt."""
        base = min(self.max_delay_seconds, self.base_delay_seconds * self.multiplier ** max(attempt - 1, 0))
        seed = hashlib.sha256(f"{operation_id}:{attempt}".encode()).digest()
        unit = int.from_bytes(seed[:8], "big") / 2 ** 64
        return round(base * (1 + self.jitter_ratio * (2 * unit - 1)), 3)


@dataclass(frozen=True)
class Decision:
    event: Event | None
    retry_in_seconds: float | None = None
    reason: str | None = None


def decide_dispatch(outcome: Outcome, *, operation_id: str, attempt: int, policy: RetryPolicy,
                    retry_after_seconds: float | None = None) -> Decision:
    """Map the result of attempt number `attempt` (1-based) of a dispatch."""
    outcome = Outcome(outcome)
    if outcome is Outcome.ACCEPTED:
        return Decision(Event.PROVIDER_ACCEPTED)
    if outcome is Outcome.KNOWN_REJECTION:
        return Decision(Event.PROVIDER_REJECTED, reason="provider_rejected")
    if outcome is Outcome.SAFE_PRE_DISPATCH_FAILURE:
        if attempt >= policy.max_dispatch_attempts:
            return Decision(Event.DISPATCH_ABANDONED, reason="dispatch_attempts_exhausted")
        delay = max(policy.delay(attempt, operation_id), retry_after_seconds or 0)
        return Decision(Event.NOT_SENT, retry_in_seconds=delay, reason="not_sent")
    # Ambiguous, unclassified, and evidence results all mean the write may exist.
    return Decision(Event.OUTCOME_AMBIGUOUS, retry_in_seconds=policy.delay(1, operation_id),
                    reason="provider_outcome_unknown")


def decide_verification(outcome: Outcome, *, state: State, operation_id: str, attempt: int,
                        seconds_since_dispatch: float, guarantees: ConnectorGuarantees,
                        policy: RetryPolicy) -> Decision:
    """Map verification attempt number `attempt` (1-based) for a possibly committed operation."""
    outcome, state = Outcome(outcome), State(state)
    if outcome is Outcome.VERIFIED:
        return Decision(Event.VERIFIED)
    if state is State.ESCALATED:
        # An operator owns it now; reads may still verify it, but nothing reschedules it.
        return Decision(None, reason=(
            "verification_mismatch" if outcome is Outcome.INVALID_EVIDENCE else "operator_owned"))
    if outcome is Outcome.INVALID_EVIDENCE:
        return Decision(Event.EVIDENCE_INVALID, reason="verification_mismatch")
    settle = guarantees.absence_authoritative_after_seconds
    if outcome is Outcome.ABSENT and settle is not None and seconds_since_dispatch >= settle:
        return Decision(Event.CONFIRMED_ABSENT, reason="confirmed_absent")
    if attempt >= policy.max_verification_attempts or seconds_since_dispatch >= policy.max_unresolved_age_seconds:
        return Decision(Event.ATTEMPTS_EXHAUSTED, reason="verification_attempts_exhausted")
    delay = policy.delay(attempt + 1, operation_id)
    if outcome is Outcome.ABSENT and settle is not None:
        delay = max(delay, settle - seconds_since_dispatch)
    return Decision(None, retry_in_seconds=delay, reason=(
        "verification_unavailable" if outcome is Outcome.VERIFICATION_UNAVAILABLE else "not_yet_visible"))
