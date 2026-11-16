"""Drive operations from prepared to a resolved or visibly unresolved state.

The `dispatching` transition is the commit boundary: it is written before the
connector is called, so a crash at any later point leaves a row that verification
will reconcile instead of a row that could be dispatched again.
"""
from collections.abc import Callable
from datetime import datetime, timedelta
import logging

from gateway.workflows.lifecycle import Event, State
from gateway.workflows.preflight import HOLD, disposition, violations
from gateway.commerce.contract import Guarantees
from gateway.workflows.retry import (Decision, Outcome, RetryPolicy, autonomous_write_blocker, decide_dispatch,
                                     decide_verification)

from .ports import (AuthoritySource, ConnectorSource, DispatchResult, Lease, LookupResult, Operation, OperationConnector, OperationStore,
                    PreconditionFailed, StaleLease, WriteBudget)

log = logging.getLogger(__name__)
UNREGISTERED = Guarantees()


class Worker:
    def __init__(self, store: OperationStore, connectors: ConnectorSource,
                 authority: AuthoritySource, clock: Callable[[], datetime], *, owner: str,
                 policy: RetryPolicy = RetryPolicy(), lease_seconds: float = 30, budget: WriteBudget | None = None):
        self.store, self.connectors, self.authority, self.clock = store, connectors, authority, clock
        self.owner, self.policy, self.lease_seconds, self.budget = owner, policy, lease_seconds, budget

    def dispatch_once(self) -> Operation | None:
        claim = self.store.claim("dispatch", self.clock(), self.lease_seconds, self.owner)
        if not claim:
            return None
        operation, lease = claim
        now = self.clock()
        writer, verifier = self.connectors.writer(operation), self.connectors.verifier(operation)
        budget_waits: list[float] = []
        try:
            # Preflight is the guard of the marker write, so a revocation cannot land between them.
            operation = self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, now,
                                              guard=lambda row: self._blockers(row, now, writer, verifier, budget_waits),
                                              attempt_count=operation.attempt_count + 1,
                                              first_dispatched_at=operation.first_dispatched_at or now)
        except PreconditionFailed as blocked:
            if disposition(blocked.reasons) == "hold":
                delay = max([self.policy.hold_delay_seconds, *budget_waits])
                return self.store.schedule(lease, now + timedelta(seconds=delay), now,
                                           last_error_class=blocked.reasons[0])
            reason = next(reason for reason in blocked.reasons if reason not in HOLD)
            return self.store.transition(lease, State.PREPARED, Event.PREFLIGHT_FAILED, now, last_error_class=reason)
        try:
            result = writer.dispatch(operation)
        except Exception:
            log.exception("dispatch of %s raised; outcome unknown", operation.id)
            result = DispatchResult(Outcome.AMBIGUOUS_OUTCOME)
        decision = decide_dispatch(result.outcome, operation_id=operation.id, attempt=operation.attempt_count,
                                   policy=self.policy, retry_after_seconds=result.retry_after_seconds)
        if decision.event is Event.PROVIDER_ACCEPTED:
            decision = Decision(decision.event, retry_in_seconds=0)
        elif decision.event is Event.PROVIDER_REJECTED and result.error_class:
            # Recorded so the intent can say why (credential, scope, throttling); the row is still not resent.
            decision = Decision(decision.event, reason=result.error_class)
        fields = {"provider_ref": result.provider_ref or operation.provider_ref}
        if decision.event is Event.NOT_SENT:
            # Nothing reached the provider, so the settle window starts at the next dispatch.
            fields["first_dispatched_at"] = None
        return self._apply(lease, operation, decision, **fields)

    def _blockers(self, operation: Operation, now: datetime, writer: OperationConnector | None,
                  verifier: OperationConnector | None, budget_waits: list[float]) -> list[str]:
        # With the budget already spent, skip the provider's eligibility read: the local checks still
        # abort a row that must not go out, and anything else holds without reading or spending.
        spent = self.budget.wait(operation.tenant_id, operation.write_connector_id) if self.budget else None
        facts = (self.authority.facts(operation, now) if spent is None
                 else self.authority.facts(operation, now, read_provider=False))
        found = violations(facts)
        if writer is None or verifier is None:
            return found + ["connector_unavailable"]
        blocker = autonomous_write_blocker(writer.guarantees, verifier.guarantees)
        if blocker:
            return found + [blocker]
        if not found and spent is not None:
            budget_waits.append(spent)
            return ["provider_budget_exhausted"]
        if not found and self.budget is not None:
            # Taken last, so only a row that will be sent spends a write. A write taken in a
            # transition that then fails (stale lease, rollback) is lost: that over-counts, which is safe.
            wait = self.budget.take(operation.tenant_id, operation.write_connector_id)
            if wait is not None:
                budget_waits.append(wait)
                return ["provider_budget_exhausted"]
        return found

    def verify_once(self) -> Operation | None:
        claim = self.store.claim("verify", self.clock(), self.lease_seconds, self.owner)
        return self._verify(*claim) if claim else None

    def reconcile(self, tenant_id: str, operation_id: str) -> Operation | None:
        """Operator-requested read of the provider; allowed while new writes are disabled."""
        claim = self.store.claim_for_reconciliation(tenant_id, operation_id, self.clock(), self.lease_seconds, self.owner)
        return self._verify(*claim) if claim else None

    def resolve_by_operator(self, tenant_id: str, operation_id: str, *, effect_present: bool,
                            operator_id: str, provider_ref: str | None = None) -> Operation | None:
        """Record an operator's authoritative finding for an escalated operation."""
        claim = self.store.claim_for_reconciliation(tenant_id, operation_id, self.clock(), self.lease_seconds, self.owner)
        if not claim:
            return None
        operation, lease = claim
        event = Event.OPERATOR_CONFIRMED_EFFECT if effect_present else Event.OPERATOR_CONFIRMED_ABSENT
        return self.store.transition(lease, State.ESCALATED, event, self.clock(), release=True,
                                     last_error_class=f"operator:{operator_id}",
                                     provider_ref=provider_ref or operation.provider_ref)

    def _verify(self, operation: Operation, lease: Lease) -> Operation | None:
        if operation.state is State.DISPATCHING:
            operation = self.store.transition(lease, State.DISPATCHING, Event.LEASE_EXPIRED, self.clock(),
                                              last_error_class="lease_expired")
        verifier = self.connectors.verifier(operation)
        try:
            if verifier is None:
                raise LookupError(f"verify connector {operation.verify_connector_id} is not registered")
            result = verifier.lookup(operation)
        except Exception:
            log.exception("lookup of %s raised; verifier unavailable", operation.id)
            result = LookupResult(Outcome.VERIFICATION_UNAVAILABLE)
        now = self.clock()
        attempt = operation.verify_attempts + 1
        decision = decide_verification(
            result.outcome, state=operation.state, operation_id=operation.id, attempt=attempt,
            seconds_since_dispatch=(now - (operation.first_dispatched_at or now)).total_seconds(),
            guarantees=verifier.guarantees if verifier else UNREGISTERED, policy=self.policy)
        return self._apply(lease, operation, decision, verify_attempts=attempt,
                           provider_ref=result.provider_ref or operation.provider_ref)

    def _apply(self, lease: Lease, operation: Operation, decision: Decision, **fields) -> Operation | None:
        now = self.clock()
        due = None if decision.retry_in_seconds is None else now + timedelta(seconds=decision.retry_in_seconds)
        try:
            if decision.event is None:
                return self.store.schedule(lease, due, now, last_error_class=decision.reason, **fields)
            return self.store.transition(lease, operation.state, decision.event, now, release=True,
                                         next_attempt_at=due, last_error_class=decision.reason, **fields)
        except StaleLease:
            # A late response: another worker owns the row now and verification will reconcile it.
            log.warning("dropped late %s result for %s", decision.reason, operation.id)
            return None
