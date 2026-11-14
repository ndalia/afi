"""Operation states and the only transitions a worker or operator may apply.

The commit boundary is the durable `dispatching` marker. Once it commits, the
provider may hold the effect, so no path leads back to a fresh dispatch except a
classified failure that proves the request never left the gateway.
"""
from enum import StrEnum


class State(StrEnum):
    PREPARED = "prepared"
    DISPATCHING = "dispatching"
    AWAITING_VERIFICATION = "awaiting_verification"
    UNKNOWN = "unknown"
    ESCALATED = "escalated"
    VERIFIED = "verified"
    FAILED = "failed"
    ABORTED = "aborted"


class Event(StrEnum):
    DISPATCH_CLAIMED = "dispatch_claimed"
    PREFLIGHT_FAILED = "preflight_failed"
    CANCELLED = "cancelled"
    NOT_SENT = "not_sent"
    DISPATCH_ABANDONED = "dispatch_abandoned"
    PROVIDER_ACCEPTED = "provider_accepted"
    PROVIDER_REJECTED = "provider_rejected"
    OUTCOME_AMBIGUOUS = "outcome_ambiguous"
    LEASE_EXPIRED = "lease_expired"
    VERIFIED = "verified"
    CONFIRMED_ABSENT = "confirmed_absent"
    EVIDENCE_INVALID = "evidence_invalid"
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    OPERATOR_CONFIRMED_EFFECT = "operator_confirmed_effect"
    OPERATOR_CONFIRMED_ABSENT = "operator_confirmed_absent"


TERMINAL = frozenset({State.VERIFIED, State.FAILED, State.ABORTED})
# States in which the provider may already hold the effect.
POSSIBLY_COMMITTED = frozenset({State.DISPATCHING, State.AWAITING_VERIFICATION,
                                State.UNKNOWN, State.ESCALATED})
RECONCILABLE = frozenset({State.AWAITING_VERIFICATION, State.UNKNOWN, State.ESCALATED})

_UNRESOLVED = (State.AWAITING_VERIFICATION, State.UNKNOWN)

TRANSITIONS: dict[tuple[State, Event], State] = {
    (State.PREPARED, Event.DISPATCH_CLAIMED): State.DISPATCHING,
    (State.PREPARED, Event.PREFLIGHT_FAILED): State.ABORTED,
    (State.PREPARED, Event.CANCELLED): State.ABORTED,
    (State.DISPATCHING, Event.NOT_SENT): State.PREPARED,
    # Only for a final attempt the connector proved never left the gateway.
    (State.DISPATCHING, Event.DISPATCH_ABANDONED): State.ABORTED,
    (State.DISPATCHING, Event.PROVIDER_ACCEPTED): State.AWAITING_VERIFICATION,
    (State.DISPATCHING, Event.PROVIDER_REJECTED): State.FAILED,
    (State.DISPATCHING, Event.OUTCOME_AMBIGUOUS): State.UNKNOWN,
    (State.DISPATCHING, Event.LEASE_EXPIRED): State.UNKNOWN,
    **{(state, Event.VERIFIED): State.VERIFIED for state in RECONCILABLE},
    # Reported success followed by authoritative absence is a contradiction, not a failure.
    (State.AWAITING_VERIFICATION, Event.CONFIRMED_ABSENT): State.ESCALATED,
    (State.UNKNOWN, Event.CONFIRMED_ABSENT): State.FAILED,
    **{(state, Event.EVIDENCE_INVALID): State.ESCALATED for state in _UNRESOLVED},
    **{(state, Event.ATTEMPTS_EXHAUSTED): State.ESCALATED for state in _UNRESOLVED},
    (State.ESCALATED, Event.OPERATOR_CONFIRMED_EFFECT): State.VERIFIED,
    (State.ESCALATED, Event.OPERATOR_CONFIRMED_ABSENT): State.FAILED,
}


class IllegalTransition(ValueError):
    def __init__(self, state: State, event: Event):
        super().__init__(f"{event.value} is not allowed from {state.value}")
        self.state, self.event = state, event


def advance(state: State, event: Event) -> State:
    try:
        return TRANSITIONS[(State(state), Event(event))]
    except KeyError:
        raise IllegalTransition(State(state), Event(event)) from None


def cancellation_effect(state: State) -> str:
    """Cancelling stops future work; it never reverses an effect the provider may hold."""
    state = State(state)
    if state is State.PREPARED:
        return "aborted"
    if state in TERMINAL:
        return "already_terminal"
    return "recorded_reconciliation_continues"
