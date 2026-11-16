"""The per-(tenant, connector) provider write budget holds dispatch; it never aborts or blocks verification."""
from datetime import timedelta
from unittest import TestCase, main

from gateway.limits import LimiterUnavailable
from gateway.limits.provider import ProviderBudget
from gateway.workers.worker import Worker
from gateway.workflows.lifecycle import State

from tests.recovery.harness import Gateway, resolution


class Spent:
    """A budget with nothing left that counts every take."""
    def __init__(self, wait: float = 90):
        self.retry, self.takes = wait, []

    def take(self, tenant_id, connector_id):
        self.takes.append((tenant_id, connector_id))
        return self.retry

    def wait(self, tenant_id, connector_id):
        return self.retry


class LostRace(Spent):
    """Free at the peek, spent by another worker by the take."""
    def wait(self, tenant_id, connector_id):
        return None


class Down:
    def hit(self, key, limit, window):
        raise LimiterUnavailable

    wait = hit


class ProviderBudgetTests(TestCase):
    def worker(self, gw, budget, owner="w1"):
        return Worker(gw.store, gw.connectors, gw.authority, gw.clock, owner=owner, policy=gw.policy, budget=budget)

    def test_spent_budget_holds_with_nothing_sent_and_reschedules_at_retry_after(self):
        gw, budget = Gateway(), Spent(wait=90)
        operation = gw.enqueue()
        held = self.worker(gw, budget).dispatch_once()
        self.assertEqual((held.state, held.last_error_class, held.attempt_count),
                         (State.PREPARED, "provider_budget_exhausted", 0))
        self.assertEqual(held.next_attempt_at, gw.clock() + timedelta(seconds=90))
        self.assertEqual(resolution(held), "visible_unresolved")
        self.assertEqual((gw.provider.writes, budget.takes, gw.authority.provider_reads), (0, [], []))

    def test_budget_lost_after_the_peek_holds_after_a_full_read(self):
        gw, budget = Gateway(), LostRace(wait=90)
        operation = gw.enqueue()
        held = self.worker(gw, budget).dispatch_once()
        self.assertEqual((held.state, held.last_error_class, held.attempt_count),
                         (State.PREPARED, "provider_budget_exhausted", 0))
        self.assertEqual(gw.authority.provider_reads, [operation.id])
        self.assertEqual((gw.provider.writes, budget.takes), (0, [(operation.tenant_id, operation.write_connector_id)]))

    def test_free_budget_reads_eligibility_and_an_existing_return_aborts_unsent(self):
        gw, budget = Gateway(), LostRace()
        operation = gw.enqueue()
        gw.authority.eligibility_violation = "return_already_exists"
        aborted = self.worker(gw, budget).dispatch_once()
        self.assertEqual((aborted.state, aborted.last_error_class), (State.ABORTED, "return_already_exists"))
        self.assertEqual((gw.authority.provider_reads, budget.takes, gw.provider.writes), ([operation.id], [], 0))

    def test_hold_waits_at_least_the_policy_hold_delay(self):
        gw = Gateway()
        gw.enqueue()
        held = self.worker(gw, Spent(wait=1)).dispatch_once()
        self.assertEqual(held.next_attempt_at, gw.clock() + timedelta(seconds=gw.policy.hold_delay_seconds))

    def test_budget_counts_per_tenant_and_pinned_writer(self):
        gw, budget = Gateway(), ProviderBudget(writes_per_minute=1)
        gw.enqueue(order_id="ord_1")
        gw.enqueue(order_id="ord_2")
        worker = self.worker(gw, budget)
        self.assertIsNone(budget.wait("maison_demo", "fake"))
        self.assertIsNone(budget.wait("maison_demo", "fake"), "a peek spends nothing")
        self.assertIs(worker.dispatch_once().state, State.AWAITING_VERIFICATION)
        self.assertEqual(worker.dispatch_once().last_error_class, "provider_budget_exhausted")
        self.assertIsNone(budget.take("other_demo", "fake"))
        self.assertEqual(gw.provider.writes, 1)

    def test_an_abort_still_aborts_and_spends_nothing(self):
        gw, budget = Gateway(), Spent()
        gw.enqueue()
        gw.authority.grant_active = False
        aborted = self.worker(gw, budget).dispatch_once()
        self.assertEqual((aborted.state, aborted.last_error_class), (State.ABORTED, "delegation_revoked"))
        self.assertEqual((budget.takes, gw.provider.writes, gw.authority.provider_reads), ([], 0, []))

    def test_another_hold_spends_nothing(self):
        gw, budget = Gateway(), Spent()
        gw.enqueue()
        gw.authority.writes_enabled = False
        self.assertEqual(self.worker(gw, budget).dispatch_once().last_error_class, "writes_disabled")
        self.assertEqual(budget.takes, [])

    def test_verification_and_reconcile_run_with_the_budget_spent(self):
        gw = Gateway({"dispatch_script": ["timeout_after_commit"], "lookup_script": ["outage"]})
        operation = gw.enqueue()
        gw.worker().dispatch_once()
        budget = Spent()
        worker = self.worker(gw, budget)
        gw.clock.advance(60)
        self.assertEqual(worker.verify_once().last_error_class, "verification_unavailable")
        self.assertIs(worker.reconcile(operation.tenant_id, operation.id).state, State.VERIFIED)
        self.assertEqual((budget.takes, gw.provider.writes), ([], 1))

    def test_unavailable_budget_backend_holds_instead_of_aborting(self):
        gw = Gateway()
        gw.enqueue()
        held = self.worker(gw, ProviderBudget(writes_per_minute=5, backend=Down())).dispatch_once()
        self.assertEqual((held.state, held.last_error_class), (State.PREPARED, "provider_budget_exhausted"))
        self.assertEqual((gw.provider.writes, gw.authority.provider_reads), (0, []))


if __name__ == "__main__":
    main()
