"""Cross-tenant and cross-customer access through every read and write surface."""
from unittest import main

from ._support import ALICE, BOB, OPERATOR, GatewayCase


class CrossTenantIsolationTests(GatewayCase):
    def setUp(self):
        super().setUp()
        self.track = self.submit(ALICE, "orders.track", {"order_id": "ord_1001"}).json()
        self.pending = self.pending_return("ord_1001")
        self.bob_track = self.submit(BOB, "orders.track", {"order_id": "ord_2001"}).json()
        self.assertEqual(self.track["status"], "succeeded")
        self.assertEqual(self.bob_track["status"], "succeeded")

    def test_other_tenant_agent_cannot_read_intents_and_gets_same_error_as_missing_id(self):
        missing = self.client.get("/v1/intents/int_doesnotexist", headers=BOB)
        self.assert_not_found_without_leak(missing)
        for intent in (self.track, self.pending):
            response = self.client.get(f"/v1/intents/{intent['id']}", headers=BOB)
            self.assert_not_found_without_leak(response, "ord_1001", "DEMO-ord_1001", intent["id"][4:])
            self.assertEqual(response.content, missing.content)

    def test_owner_cannot_read_other_tenant_intent(self):
        self.assert_not_found_without_leak(
            self.client.get(f"/v1/intents/{self.bob_track['id']}", headers=ALICE), "ord_2001")

    def test_operator_list_metrics_and_policy_are_tenant_scoped(self):
        items = self.client.get("/v1/intents", headers=OPERATOR).json()["items"]
        self.assertEqual({item["id"] for item in items}, {self.track["id"], self.pending["id"]})
        self.assertNotIn("ord_2001", str(items))
        metrics = self.client.get("/v1/metrics", headers=OPERATOR).json()
        self.assertEqual(metrics["total_intents"], 2)
        self.assertEqual(metrics["by_capability"], {"orders.track": 1, "returns.create": 1})

    def test_operator_cannot_read_approve_or_reconcile_other_tenant_intent(self):
        bob_return = self.pending_return("ord_2001", headers=BOB)
        read = self.client.get(f"/v1/intents/{bob_return['id']}", headers=OPERATOR)
        approve = self.decide(bob_return)
        reconcile = self.client.post(f"/v1/intents/{bob_return['id']}/reconcile", headers=OPERATOR)
        for response in (read, approve, reconcile):
            self.assert_not_found_without_leak(response, "ord_2001", bob_return["approval"]["plan_hash"])
        self.assertEqual(self.provider_returns("other_demo"), 0)

    def test_agent_from_any_tenant_cannot_approve_or_reconcile(self):
        for headers in (ALICE, BOB):
            with self.subTest(headers=headers["Authorization"]):
                self.assertEqual(self.decide(self.pending, headers=headers).status_code, 403)
                reconcile = self.client.post(f"/v1/intents/{self.pending['id']}/reconcile", headers=headers)
                self.assertEqual(reconcile.status_code, 403)
        self.assertEqual(self.provider_returns(), 0)

    def test_same_idempotency_key_in_another_tenant_is_a_separate_request(self):
        key = "shared-key-001"
        alice = self.submit(ALICE, "orders.track", {"order_id": "ord_1001"}, key=key).json()
        bob = self.submit(BOB, "orders.track", {"order_id": "ord_1001"}, key=key)
        self.assertEqual(bob.status_code, 200, bob.text)
        self.assertNotEqual(bob.json()["id"], alice["id"])
        self.assertEqual(bob.json()["status"], "denied")
        self.assertIsNone(bob.json()["result"])
        self.assertNotIn("DEMO-ord_1001", bob.text)

    def test_other_tenant_cannot_see_receipts_plans_or_events(self):
        secrets = (self.track["receipt"]["id"], self.pending["approval"]["plan_hash"],
                   self.pending["approval"]["id"], "DEMO-ord_1001")
        for intent in (self.track, self.pending):
            self.assert_not_found_without_leak(
                self.client.get(f"/v1/intents/{intent['id']}", headers=BOB), *secrets)
        for path in ("/v1/capabilities", f"/v1/intents/{self.bob_track['id']}"):
            response = self.client.get(path, headers=BOB)
            self.assertEqual(response.status_code, 200, response.text)
            for secret in secrets:
                self.assertNotIn(secret, response.text)

    def test_tenant_order_ids_do_not_cross_tenants(self):
        # ord_1001 exists only in maison_demo; Bob's tenant must deny it without any provider data.
        response = self.submit(BOB, "returns.create", {"order_id": "ord_1001", "reason": "Wrong item"})
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(response.json()["error"]["code"], "resource_not_accessible")
        self.assertIsNone(response.json()["plan"])
        self.assertEqual(self.provider_returns(), 0)
        self.assertEqual(self.provider_returns("other_demo"), 0)


if __name__ == "__main__":
    main()
