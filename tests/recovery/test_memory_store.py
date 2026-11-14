"""Contract every OperationStore must meet; the PostgreSQL store should subclass StoreContract."""
from datetime import timedelta
from unittest import TestCase, main

from gateway.workers.memory import InMemoryOperationStore
from dataclasses import replace

from gateway.workers.ports import IdempotencyConflict, Operation, PreconditionFailed, StaleLease
from gateway.workflows.lifecycle import Event, IllegalTransition, State

from tests.recovery.harness import START


def operation(n=1, tenant="t1", key=None):
    return Operation(id=f"op_{n}", tenant_id=tenant, intent_id=f"int_{n}", operation_key=key or f"k{n}",
                     write_connector_id="fake", verify_connector_id="fake", workflow_version="w/1",
                     connector_version="c/1", request={"order_id": "ord_1"})


class StoreContract:
    def make_store(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()

    def test_enqueue_is_idempotent_per_tenant_and_key(self):
        first = self.store.enqueue(operation(1), START)
        self.assertEqual(self.store.enqueue(operation(2, key="k1"), START).id, first.id)
        self.assertEqual(self.store.enqueue(operation(3, tenant="t2", key="k1"), START).id, "op_3")

    def test_reusing_a_key_for_a_different_request_conflicts(self):
        self.store.enqueue(operation(1), START)
        with self.assertRaises(IdempotencyConflict):
            self.store.enqueue(replace(operation(2, key="k1"), request={"order_id": "ord_2"}), START)

    def test_a_live_lease_excludes_other_claims_and_expiry_releases_it(self):
        self.store.enqueue(operation(), START)
        _, lease = self.store.claim("dispatch", START, 30, "a")
        self.assertIsNone(self.store.claim("dispatch", START + timedelta(seconds=29), 30, "b"))
        _, second = self.store.claim("dispatch", START + timedelta(seconds=30), 30, "b")
        self.assertGreater(second.token, lease.token)

    def test_fencing_rejects_the_previous_lease_holder(self):
        self.store.enqueue(operation(), START)
        _, old = self.store.claim("dispatch", START, 30, "a")
        self.store.claim("dispatch", START + timedelta(seconds=31), 30, "b")
        with self.assertRaises(StaleLease):
            self.store.transition(old, State.PREPARED, Event.DISPATCH_CLAIMED, START + timedelta(seconds=31))

    def test_an_expired_lease_cannot_write_even_if_unclaimed(self):
        self.store.enqueue(operation(), START)
        _, lease = self.store.claim("dispatch", START, 30, "a")
        with self.assertRaises(StaleLease):
            self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START + timedelta(seconds=30))

    def test_transition_is_compare_and_set_on_state_and_lifecycle(self):
        self.store.enqueue(operation(), START)
        _, lease = self.store.claim("dispatch", START, 30, "a")
        with self.assertRaises(StaleLease):
            self.store.transition(lease, State.UNKNOWN, Event.VERIFIED, START)
        with self.assertRaises(IllegalTransition):
            self.store.transition(lease, State.PREPARED, Event.VERIFIED, START)

    def test_a_failing_guard_writes_nothing(self):
        self.store.enqueue(operation(), START)
        _, lease = self.store.claim("dispatch", START, 30, "a")
        with self.assertRaises(PreconditionFailed) as raised:
            self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START,
                                  guard=lambda row: ["delegation_revoked"])
        self.assertEqual(raised.exception.reasons, ["delegation_revoked"])
        self.assertIs(self.store.get("t1", "op_1").state, State.PREPARED)
        claimed = self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START, guard=lambda row: [])
        self.assertIs(claimed.state, State.DISPATCHING)

    def test_dispatching_rows_are_recovered_only_after_their_lease_expires(self):
        self.store.enqueue(operation(), START)
        _, lease = self.store.claim("dispatch", START, 30, "a")
        self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START)
        self.assertIsNone(self.store.claim("verify", START + timedelta(seconds=29), 30, "b"))
        self.assertIsNone(self.store.claim("dispatch", START + timedelta(seconds=31), 30, "b"))
        row, _ = self.store.claim("verify", START + timedelta(seconds=31), 30, "b")
        self.assertIs(row.state, State.DISPATCHING)

    def test_reads_and_reconciliation_claims_are_tenant_scoped(self):
        self.store.enqueue(operation(), START)
        self.assertIsNone(self.store.get("t2", "op_1"))
        self.assertIsNone(self.store.claim_for_reconciliation("t2", "op_1", START, 30, "x"))
        self.assertEqual(self.store.history("t2", "op_1"), [])

    def test_escalated_rows_are_claimed_only_for_operator_reconciliation(self):
        self.store.enqueue(operation(), START)
        _, lease = self.store.claim("dispatch", START, 30, "a")
        self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START)
        self.store.transition(lease, State.DISPATCHING, Event.OUTCOME_AMBIGUOUS, START)
        row = self.store.transition(lease, State.UNKNOWN, Event.ATTEMPTS_EXHAUSTED, START, release=True)
        self.assertEqual((row.state, row.escalated_at, row.next_attempt_at), (State.ESCALATED, START, None))
        self.assertIsNone(self.store.claim("verify", START + timedelta(days=1), 30, "b"))
        self.assertIsNotNone(self.store.claim_for_reconciliation("t1", "op_1", START, 30, "operator"))


class InMemoryStoreTests(StoreContract, TestCase):
    def make_store(self):
        return InMemoryOperationStore()


if __name__ == "__main__":
    main()
