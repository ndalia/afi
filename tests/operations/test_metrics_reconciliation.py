"""Operator metrics must agree with the stored intent, event and return records."""
from collections import Counter
from unittest import TestCase
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
OTHER_TENANT = {"Authorization": "Bearer demo-other-agent-key"}


class MetricsReconciliationTests(TestCase):
    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:"))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, headers, capability, payload, **constraints):
        return self.client.post("/v1/intents", headers={**headers, "Idempotency-Key": str(uuid4())},
                                json={"capability": capability, "input": payload, "constraints": constraints}).json()

    def approve(self, intent):
        return self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]}).json()

    def stored(self, sql, *args):
        with self.app.state.store.tx() as conn:
            return conn.execute(sql, args).fetchall()

    def test_metrics_match_stored_records_for_a_mixed_workload(self):
        self.submit(AGENT, "products.search", {"query": "linen"})
        self.submit(AGENT, "products.search", {"query": "linen"})
        self.submit(AGENT, "orders.track", {"order_id": "ord_1001"})
        self.submit(AGENT, "orders.track", {"order_id": "ord_1003"})
        self.submit(AGENT, "returns.create", {"order_id": "ord_1002", "reason": "Too late"})
        self.submit(AGENT, "returns.create", {"order_id": "ord_1001", "reason": "Wrong item"})
        uncertain = self.approve(self.submit(AGENT, "returns.create",
                                             {"order_id": "ord_1004", "reason": "Damaged"}, max_fee_cents=1000))
        self.submit(OTHER_TENANT, "products.search", {"query": "linen"})

        metrics = self.client.get("/v1/metrics", headers=OPERATOR).json()
        tenant = "maison_demo"
        statuses = Counter(dict(self.stored(
            "SELECT status, COUNT(*) FROM intents WHERE tenant_id=? GROUP BY status", tenant)))
        events = Counter(dict(self.stored(
            "SELECT type, COUNT(*) FROM events WHERE tenant_id=? GROUP BY type", tenant)))
        returns = self.stored("SELECT COUNT(*) FROM returns WHERE tenant_id=?", tenant)[0][0]

        self.assertEqual(uncertain["status"], "verification_pending")
        self.assertEqual(metrics["by_status"], dict(statuses))
        self.assertEqual(metrics["total_intents"], events["intent.received"])
        self.assertEqual(metrics["successful_intents"], events["intent.succeeded"])
        self.assertEqual(metrics["denied_intents"], events["policy.denied"])
        self.assertEqual(metrics["verification_pending"],
                         events["verification.required"] - events["operation.verified"])
        self.assertEqual((metrics["cache_hits"], metrics["cache_misses"]),
                         (events["cache.hit"], events["cache.miss"]))
        # The provider holds the uncertain return, but it is excluded until reconciliation verifies it.
        self.assertEqual(metrics["connector_writes"], returns - 1)
        self.assertEqual(metrics["operations_unresolved"], 1)
        self.assertEqual(sum(metrics["by_capability"].values()), metrics["total_intents"])
        self.assertEqual(metrics["total_intents"], 7, "other tenant's intent must not be counted")

        reconciled = self.client.post(f"/v1/intents/{uncertain['id']}/reconcile", headers=OPERATOR).json()
        after = self.client.get("/v1/metrics", headers=OPERATOR).json()
        self.assertEqual(reconciled["status"], "succeeded")
        self.assertEqual(after["verification_pending"], 0)
        self.assertEqual(after["successful_intents"], metrics["successful_intents"] + 1)
        self.assertEqual(after["connector_writes"], returns)
        self.assertEqual(after["operations_unresolved"], 0)
