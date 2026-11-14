"""Crash, duplicate, race, authority, throttling, and outage cases for the dispatch worker.

Each case ends in verified completion, known safe failure, or visible unresolved work,
and never sends the write under a second operation key.
"""
import threading
from unittest import TestCase, main

from gateway.workers.ports import StaleLease
from gateway.workers.worker import Worker
from gateway.workflows.lifecycle import State
from gateway.commerce.contract import Guarantees
from gateway.workers.ports import ConnectorsById
from gateway.workflows.retry import RetryPolicy

from tests.recovery.harness import Gateway, SimulatedCrash, resolution


class CrashRecoveryTests(TestCase):
    def assertSingleKey(self, gw, operation):
        self.assertTrue(set(gw.provider.keys_sent) <= {operation.operation_key})
        self.assertLessEqual(gw.provider.writes, 1)

    def test_kill_after_claim_before_dispatch_marker(self):
        gw = Gateway()
        operation = gw.enqueue()
        original = gw.authority.facts
        gw.authority.facts = lambda *_: (_ for _ in ()).throw(SimulatedCrash())
        with self.assertRaises(SimulatedCrash):
            gw.worker("w1").dispatch_once()
        self.assertIs(gw.get(operation).state, State.PREPARED)
        gw.authority.facts = original
        gw.drain()
        self.assertEqual(resolution(gw.get(operation)), "verified_completion")
        self.assertEqual(gw.provider.writes, 1)
        self.assertSingleKey(gw, operation)

    def test_kill_during_dispatch_before_the_request_left(self):
        gw = Gateway({"dispatch_script": ["crash_before_send"]})
        operation = gw.enqueue()
        with self.assertRaises(SimulatedCrash):
            gw.worker("w1").dispatch_once()
        self.assertIs(gw.get(operation).state, State.DISPATCHING)
        gw.drain()
        # The marker was written, so the gateway cannot know the request never left: it reconciles, never resends.
        final = gw.get(operation)
        self.assertEqual(resolution(final), "known_safe_failure")
        self.assertIs(final.state, State.FAILED)
        self.assertEqual(gw.provider.keys_sent, [])

    def test_kill_during_dispatch_without_an_absence_guarantee_stays_visible(self):
        gw = Gateway({"dispatch_script": ["crash_before_send"],
                      "guarantees": Guarantees(True, True, absence_authoritative_after_seconds=None)})
        operation = gw.enqueue()
        with self.assertRaises(SimulatedCrash):
            gw.worker("w1").dispatch_once()
        gw.drain()
        final = gw.get(operation)
        self.assertEqual(resolution(final), "visible_unresolved")
        self.assertIs(final.state, State.ESCALATED)
        self.assertEqual(gw.provider.writes, 0)

    def test_kill_after_provider_commit(self):
        gw = Gateway({"dispatch_script": ["crash_after_commit"]})
        operation = gw.enqueue()
        with self.assertRaises(SimulatedCrash):
            gw.worker("w1").dispatch_once()
        gw.drain()
        final = gw.get(operation)
        self.assertEqual(resolution(final), "verified_completion")
        self.assertEqual(final.provider_ref, "ret_1")
        self.assertEqual(gw.provider.writes, 1)
        self.assertEqual(gw.provider.keys_sent, [operation.operation_key])
        self.assertIn(("dispatching", "lease_expired", "unknown"), [h[:3] for h in gw.store.history(
            operation.tenant_id, operation.id)])

    def test_kill_before_local_confirmation(self):
        gw = Gateway()
        operation = gw.enqueue()
        real = gw.store.transition

        def die_on_confirmation(lease, expected, event, now, **fields):
            if expected is State.DISPATCHING:
                raise SimulatedCrash
            return real(lease, expected, event, now, **fields)

        gw.store.transition = die_on_confirmation
        with self.assertRaises(SimulatedCrash):
            gw.worker("w1").dispatch_once()
        gw.store.transition = real
        gw.drain()
        self.assertEqual(resolution(gw.get(operation)), "verified_completion")
        self.assertEqual(gw.provider.writes, 1)

    def test_timeout_after_commit_is_reconciled_not_retried(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"]})
        operation = gw.enqueue()
        self.assertIs(gw.worker().dispatch_once().state, State.UNKNOWN)
        gw.drain()
        self.assertEqual(resolution(gw.get(operation)), "verified_completion")
        self.assertEqual(gw.provider.keys_sent, [operation.operation_key])

    def test_known_rejection_fails_without_verification(self):
        gw = Gateway({"dispatch_script": ["reject"]})
        operation = gw.enqueue()
        gw.drain()
        self.assertEqual(resolution(gw.get(operation)), "known_safe_failure")
        self.assertEqual(gw.provider.writes, 0)


class ConcurrencyTests(TestCase):
    def test_duplicate_delivery_dispatches_once(self):
        gw = Gateway()
        first = gw.enqueue(key="opkey_dup")
        again = gw.enqueue(key="opkey_dup")
        self.assertEqual(first.id, again.id)
        gw.drain()
        self.assertEqual(resolution(gw.get(first)), "verified_completion")
        self.assertEqual(gw.provider.keys_sent, ["opkey_dup"])

    def test_concurrent_workers_claim_an_approved_operation_once(self):
        gw = Gateway()
        operation = gw.enqueue()
        barrier = threading.Barrier(8)
        results = []

        def race(n):
            barrier.wait()
            results.append(gw.worker(f"w{n}").dispatch_once())

        threads = [threading.Thread(target=race, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(gw.provider.keys_sent, [operation.operation_key])

    def test_stale_claim_cannot_write_after_lease_expiry(self):
        gw = Gateway()
        operation = gw.enqueue()
        slow = gw.worker("slow")

        def stall_past_lease_and_get_recovered():
            gw.clock.advance(31)
            self.assertIs(gw.worker("recovery").verify_once().state, State.VERIFIED)

        gw.provider.on_dispatch = stall_past_lease_and_get_recovered
        # The slow worker's accepted response arrives late and is dropped by the fencing token.
        self.assertIsNone(slow.dispatch_once())
        final = gw.get(operation)
        self.assertEqual(resolution(final), "verified_completion")
        self.assertEqual(final.lease_token, 2)
        self.assertEqual(gw.provider.writes, 1)

    def test_late_response_after_reconciliation_started_does_not_overwrite_state(self):
        gw = Gateway({"lookup_script": ["outage"]})
        operation = gw.enqueue()

        def stall():
            gw.clock.advance(31)
            gw.worker("recovery").verify_once()

        gw.provider.on_dispatch = stall
        self.assertIsNone(gw.worker("slow").dispatch_once())
        self.assertIs(gw.get(operation).state, State.UNKNOWN)
        gw.drain()
        self.assertEqual(resolution(gw.get(operation)), "verified_completion")


class AuthorityAndOutageTests(TestCase):
    def test_revoked_authority_before_dispatch_aborts_without_writing(self):
        gw = Gateway()
        operation = gw.enqueue()
        gw.authority.grant_active = False
        gw.drain()
        final = gw.get(operation)
        self.assertEqual((resolution(final), final.state, final.last_error_class),
                         ("known_safe_failure", State.ABORTED, "delegation_revoked"))
        self.assertEqual(gw.provider.writes, 0)

    def test_revocation_racing_the_dispatch_marker_aborts_without_writing(self):
        gw = Gateway()
        operation = gw.enqueue()
        transition, facts, locked = gw.store.transition, gw.authority.facts, []

        def revoke_then_transition(*args, **kwargs):
            gw.authority.grant_active = False
            return transition(*args, **kwargs)

        gw.store.transition = revoke_then_transition
        gw.authority.facts = lambda op, now: locked.append(gw.store._lock.locked()) or facts(op, now)
        final = gw.worker().dispatch_once()
        self.assertEqual((final.state, final.last_error_class), (State.ABORTED, "delegation_revoked"))
        self.assertEqual((gw.provider.writes, locked), (0, [True]))

    def test_revocation_after_dispatch_does_not_stop_reconciliation(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"]})
        operation = gw.enqueue()
        gw.worker().dispatch_once()
        gw.authority.grant_active = False
        gw.drain()
        self.assertEqual(resolution(gw.get(operation)), "verified_completion")

    def test_throttling_retries_under_the_same_key_after_retry_after(self):
        gw = Gateway({"dispatch_script": ["throttle", "throttle"]})
        operation = gw.enqueue()
        throttled = gw.worker().dispatch_once()
        self.assertIs(throttled.state, State.PREPARED)
        self.assertEqual((throttled.next_attempt_at - gw.clock.now).total_seconds(), 120)
        self.assertIsNone(gw.worker().dispatch_once())
        gw.drain()
        final = gw.get(operation)
        self.assertEqual(resolution(final), "verified_completion")
        self.assertEqual((final.attempt_count, gw.provider.keys_sent), (3, [operation.operation_key]))

    def test_settle_window_starts_at_the_dispatch_that_could_have_committed(self):
        gw = Gateway({"dispatch_script": ["throttle", "timeout_after_commit"], "lookup_script": ["lag"]})
        operation = gw.enqueue()
        self.assertIsNone(gw.worker().dispatch_once().first_dispatched_at)
        gw.drain()
        final = gw.get(operation)
        self.assertEqual((final.state, final.verify_attempts), (State.VERIFIED, 2))
        self.assertEqual(gw.provider.writes, 1)

    def test_throttling_past_the_attempt_limit_aborts(self):
        gw = Gateway({"dispatch_script": ["throttle"] * 3})
        operation = gw.enqueue()
        gw.drain()
        final = gw.get(operation)
        self.assertEqual((resolution(final), final.last_error_class),
                         ("known_safe_failure", "dispatch_attempts_exhausted"))

    def test_verifier_outage_escalates_and_operator_can_reconcile_later(self):
        policy = RetryPolicy(max_verification_attempts=4)
        gw = Gateway({"dispatch_script": ["timeout_after_commit"], "lookup_script": ["outage"] * 4}, policy)
        operation = gw.enqueue()
        gw.drain()
        escalated = gw.get(operation)
        self.assertEqual((resolution(escalated), escalated.state, escalated.verify_attempts),
                         ("visible_unresolved", State.ESCALATED, 4))
        gw.authority.writes_enabled = False
        self.assertIs(gw.worker("operator").reconcile(operation.tenant_id, operation.id).state, State.VERIFIED)
        self.assertEqual(gw.provider.writes, 1)

    def test_reconciling_an_escalated_mismatch_leaves_it_with_the_operator(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"], "lookup_script": ["mismatch", "mismatch"]})
        operation = gw.enqueue()
        gw.drain()
        reread = gw.worker("operator").reconcile(operation.tenant_id, operation.id)
        self.assertEqual((reread.state, reread.last_error_class), (State.ESCALATED, "verification_mismatch"))

    def test_only_escalated_work_accepts_an_operator_finding(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"], "lookup_script": ["mismatch"]})
        operation = gw.enqueue()
        gw.worker().dispatch_once()
        with self.assertRaises(StaleLease):
            gw.worker("operator").resolve_by_operator(operation.tenant_id, operation.id, effect_present=False,
                                                      operator_id="opr_1")
        gw.drain()
        resolved = gw.worker("operator").resolve_by_operator(operation.tenant_id, operation.id, effect_present=True,
                                                             operator_id="opr_1", provider_ref="ret_1")
        self.assertEqual((resolved.state, resolved.last_error_class), (State.VERIFIED, "operator:opr_1"))

    def test_mismatched_evidence_escalates_instead_of_verifying(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"], "lookup_script": ["mismatch"]})
        operation = gw.enqueue()
        gw.drain()
        final = gw.get(operation)
        self.assertEqual((final.state, final.last_error_class), (State.ESCALATED, "verification_mismatch"))

    def test_kill_switch_holds_new_writes_but_verification_continues(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"]})
        in_flight = gw.enqueue(order_id="ord_1")
        gw.worker().dispatch_once()
        waiting = gw.enqueue(order_id="ord_2")
        gw.authority.writes_enabled = False
        worker = gw.worker()
        self.assertEqual(worker.dispatch_once().last_error_class, "writes_disabled")
        gw.clock.advance(60)
        self.assertIs(worker.verify_once().state, State.VERIFIED)
        held = gw.get(waiting)
        self.assertEqual((held.state, resolution(held)), (State.PREPARED, "visible_unresolved"))
        self.assertEqual(gw.provider.writes, 1)
        self.assertIs(gw.get(in_flight).state, State.VERIFIED)

    def test_unsupported_pinned_versions_hold_instead_of_running_on_new_code(self):
        gw = Gateway()
        operation = gw.enqueue()
        gw.authority.supported_versions = frozenset({("returns.create/2", "fake-commerce/2")})
        held = gw.worker().dispatch_once()
        self.assertEqual((held.state, held.last_error_class), (State.PREPARED, "version_unsupported"))
        self.assertEqual(gw.provider.writes, 0)

    def test_unregistered_pinned_connector_holds_and_verification_waits(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"]})
        held = gw.enqueue()
        worker = Worker(gw.store, ConnectorsById(), gw.authority, gw.clock, owner="w1")
        self.assertEqual((worker.dispatch_once().state, gw.get(held).last_error_class),
                         (State.PREPARED, "connector_unavailable"))
        gw.clock.advance(60)
        gw.worker().dispatch_once()
        gw.clock.advance(60)
        self.assertEqual(worker.verify_once().last_error_class, "verification_unavailable")
        self.assertIs(gw.get(held).state, State.UNKNOWN)
        self.assertEqual(gw.provider.writes, 1)

    def test_abort_reports_the_permanent_reason_not_a_hold(self):
        gw = Gateway({"guarantees": Guarantees(False, True, 60)})
        operation = gw.enqueue()
        gw.authority.writes_enabled = False
        aborted = gw.worker().dispatch_once()
        self.assertEqual((aborted.state, aborted.last_error_class), (State.ABORTED, "connector_not_idempotent"))

    def test_connector_without_idempotency_cannot_dispatch_autonomously(self):
        gw = Gateway({"guarantees": Guarantees(False, True, 60)})
        operation = gw.enqueue()
        gw.drain()
        self.assertEqual(gw.get(operation).last_error_class, "connector_not_idempotent")
        self.assertEqual(gw.provider.writes, 0)


if __name__ == "__main__":
    main()
