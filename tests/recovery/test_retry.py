"""Retry classification repeats only provably unsent dispatches and bounds verification."""
from unittest import TestCase, main

from gateway.workflows.lifecycle import Event, State, advance
from gateway.commerce.contract import Guarantees
from gateway.workflows.retry import Outcome, RetryPolicy, autonomous_write_blocker, decide_dispatch, decide_verification

POLICY = RetryPolicy()
SAFE = Guarantees(idempotent_by_key=True, lookup_by_key=True, absence_authoritative_after_seconds=60)
UNCERTAIN = Guarantees(idempotent_by_key=True, lookup_by_key=True)


def verify(outcome, *, state=State.UNKNOWN, attempt=1, elapsed=10.0, guarantees=SAFE):
    return decide_verification(outcome, state=state, operation_id="op_1", attempt=attempt,
                               seconds_since_dispatch=elapsed, guarantees=guarantees, policy=POLICY)


class DispatchClassificationTests(TestCase):
    def test_only_a_provably_unsent_request_is_dispatched_again(self):
        for outcome in Outcome:
            decision = decide_dispatch(outcome, operation_id="op_1", attempt=1, policy=POLICY)
            reopened = decision.event is not None and advance(State.DISPATCHING, decision.event) is State.PREPARED
            self.assertEqual(reopened, outcome is Outcome.SAFE_PRE_DISPATCH_FAILURE, outcome)

    def test_throttling_honours_retry_after_and_stops_at_the_attempt_limit(self):
        throttled = decide_dispatch(Outcome.SAFE_PRE_DISPATCH_FAILURE, operation_id="op_1", attempt=1,
                                    policy=POLICY, retry_after_seconds=120)
        self.assertEqual((throttled.event, throttled.retry_in_seconds), (Event.NOT_SENT, 120))
        last = decide_dispatch(Outcome.SAFE_PRE_DISPATCH_FAILURE, operation_id="op_1",
                               attempt=POLICY.max_dispatch_attempts, policy=POLICY)
        self.assertIs(advance(State.DISPATCHING, last.event), State.ABORTED)

    def test_ambiguous_and_unclassified_results_schedule_reconciliation(self):
        for outcome in (Outcome.AMBIGUOUS_OUTCOME, Outcome.INVALID_EVIDENCE, Outcome.VERIFICATION_UNAVAILABLE):
            decision = decide_dispatch(outcome, operation_id="op_1", attempt=1, policy=POLICY)
            self.assertIs(advance(State.DISPATCHING, decision.event), State.UNKNOWN)
            self.assertGreater(decision.retry_in_seconds, 0)


class VerificationClassificationTests(TestCase):
    def test_verifier_outage_backs_off_then_escalates(self):
        delays = [verify(Outcome.VERIFICATION_UNAVAILABLE, attempt=n).retry_in_seconds
                  for n in range(1, POLICY.max_verification_attempts)]
        for attempt, delay in enumerate(delays, start=2):
            base = min(POLICY.max_delay_seconds, POLICY.base_delay_seconds * POLICY.multiplier ** (attempt - 1))
            self.assertGreaterEqual(delay, base * (1 - POLICY.jitter_ratio))
            self.assertLessEqual(delay, base * (1 + POLICY.jitter_ratio))
        final = verify(Outcome.VERIFICATION_UNAVAILABLE, attempt=POLICY.max_verification_attempts)
        self.assertIs(advance(State.UNKNOWN, final.event), State.ESCALATED)
        aged = verify(Outcome.VERIFICATION_UNAVAILABLE, elapsed=POLICY.max_unresolved_age_seconds)
        self.assertIs(aged.event, Event.ATTEMPTS_EXHAUSTED)

    def test_absence_proves_nothing_before_the_settle_window_or_without_a_guarantee(self):
        early = verify(Outcome.ABSENT, elapsed=10)
        self.assertIsNone(early.event)
        self.assertGreaterEqual(early.retry_in_seconds, 50)
        self.assertIs(verify(Outcome.ABSENT, elapsed=60).event, Event.CONFIRMED_ABSENT)
        self.assertIsNone(verify(Outcome.ABSENT, elapsed=3600, guarantees=UNCERTAIN).event)

    def test_mismatched_evidence_escalates_immediately(self):
        decision = verify(Outcome.INVALID_EVIDENCE)
        self.assertIs(advance(State.UNKNOWN, decision.event), State.ESCALATED)

    def test_escalated_work_is_not_rescheduled_but_can_still_verify(self):
        self.assertEqual(verify(Outcome.VERIFICATION_UNAVAILABLE, state=State.ESCALATED).retry_in_seconds, None)
        self.assertIs(verify(Outcome.VERIFIED, state=State.ESCALATED).event, Event.VERIFIED)

    def test_backoff_jitter_is_stable_and_bounded(self):
        self.assertEqual(POLICY.delay(3, "op_1"), POLICY.delay(3, "op_1"))
        self.assertNotEqual(POLICY.delay(3, "op_1"), POLICY.delay(3, "op_2"))
        for attempt in range(1, 20):
            self.assertLessEqual(POLICY.delay(attempt, "op_x"), POLICY.max_delay_seconds * 1.2)

    def test_connectors_without_idempotency_or_lookup_cannot_write_autonomously(self):
        self.assertIsNone(autonomous_write_blocker(SAFE, SAFE))
        self.assertEqual(autonomous_write_blocker(Guarantees(False, True), SAFE), "connector_not_idempotent")
        self.assertEqual(autonomous_write_blocker(SAFE, Guarantees(True, False)), "connector_cannot_reconcile")


if __name__ == "__main__":
    main()
