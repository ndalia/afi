"""Cache, replay and saved-result access must re-check current authority every time."""
from unittest import main

from ._support import ALICE, BOB, OPERATOR, GatewayCase


class CacheIsolationTests(GatewayCase):
    def test_cached_read_is_never_served_to_another_customer_or_tenant(self):
        first = self.submit(ALICE, "orders.track", {"order_id": "ord_1001"}).json()
        self.assertEqual(first["receipt"]["verification"], "authoritative_read")
        with self.principal("demo-other-agent-key", tenant_id="maison_demo"):
            # Same tenant, same input, different customer: ownership must deny before any cache lookup.
            same_tenant = self.submit(BOB, "orders.track", {"order_id": "ord_1001"}).json()
        cross_tenant = self.submit(BOB, "orders.track", {"order_id": "ord_1001"}).json()
        for response in (same_tenant, cross_tenant):
            self.assertEqual(response["status"], "denied")
            self.assertIsNone(response["receipt"])
            self.assertNotIn("cache.hit", [event["type"] for event in response["events"]])
            self.assertNotIn("DEMO-ord_1001", str(response))

    def test_product_cache_is_keyed_by_tenant(self):
        alice = self.submit(ALICE, "products.search", {"query": "serum"}).json()
        bob = self.submit(BOB, "products.search", {"query": "serum"}).json()
        self.assertEqual(alice["receipt"]["verification"], "authoritative_read")
        self.assertEqual(bob["receipt"]["verification"], "authoritative_read")
        self.assertEqual(self.submit(ALICE, "products.search", {"query": "serum"}).json()
                         ["receipt"]["verification"], "cached_read")

    def test_policy_change_evicts_cached_reads(self):
        self.submit(ALICE, "orders.track", {"order_id": "ord_1001"})
        policy = self.client.get("/v1/policies", headers=OPERATOR).json()
        self.client.patch("/v1/policies", headers=OPERATOR, json={"version": policy["version"], "return_window_days": 20})
        again = self.submit(ALICE, "orders.track", {"order_id": "ord_1001"}).json()
        self.assertEqual(again["receipt"]["verification"], "authoritative_read")
        self.assertEqual(again["policy_version"], policy["version"] + 1)

    def test_cached_read_rechecks_ownership_after_order_transfer(self):
        self.submit(ALICE, "orders.track", {"order_id": "ord_1001"})
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE orders SET customer_id='cus_carol' WHERE tenant_id='maison_demo' AND id='ord_1001'")
        again = self.submit(ALICE, "orders.track", {"order_id": "ord_1001"}).json()
        self.assertEqual(again["status"], "denied")
        self.assertIsNone(again["receipt"])
        self.assertNotIn("DEMO-ord_1001", str(again))


class StaleAuthorityTests(GatewayCase):
    def test_revoked_return_scope_blocks_approval_even_though_operator_is_valid(self):
        intent = self.pending_return()
        with self.principal("demo-agent-key", scopes=frozenset({"orders.track", "products.search"})):
            response = self.decide(intent)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(response.json()["error"]["code"], "delegation_revoked")
        self.assertEqual(self.provider_returns(), 0)

    def test_rebound_customer_blocks_approval_of_plan_made_for_previous_customer(self):
        intent = self.pending_return()
        with self.principal("demo-agent-key", customer_id="cus_bob"):
            response = self.decide(intent)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(response.json()["error"]["code"], "delegation_revoked")
        self.assertEqual(self.provider_returns(), 0)

    def test_order_transferred_after_planning_blocks_execution(self):
        intent = self.pending_return()
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE orders SET customer_id='cus_bob' WHERE tenant_id='maison_demo' AND id='ord_1001'")
        response = self.decide(intent)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(response.json()["error"]["code"], "resource_not_accessible")
        self.assertEqual(self.provider_returns(), 0)

    def test_revoked_agent_cannot_read_its_own_saved_write_receipt(self):
        intent = self.pending_return()
        succeeded = self.decide(intent).json()
        self.assertEqual(succeeded["status"], "succeeded")
        with self.principal("demo-agent-key", scopes=frozenset({"products.search"})):
            response = self.client.get(f"/v1/intents/{intent['id']}", headers=ALICE)
        self.assertEqual(response.status_code, 403, response.text)
        self.assertNotIn(succeeded["receipt"]["id"], response.text)
        self.assertNotIn(succeeded["result"]["return_id"], response.text)


if __name__ == "__main__":
    main()
