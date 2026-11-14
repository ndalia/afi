"""Contract and safety checks for the local mock gateway.

Run with: python -m unittest discover -s tests -v
Each test uses a separate temporary database; nothing touches a real merchant.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app


AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
OTHER = {"Authorization": "Bearer demo-other-agent-key"}


class GatewayContractTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = str(Path(self.temp.name) / "test.db")
        self.app = create_app(db_path=self.db_path)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, capability="orders.track", inputs=None, key=None,
               headers=None, constraints=None):
        return self.client.post(
            "/v1/intents",
            headers={**(AGENT if headers is None else headers),
                     "Idempotency-Key": key or str(uuid4())},
            json={"capability": capability,
                  "input": {"order_id": "ord_1001"} if inputs is None else inputs,
                  "constraints": constraints or {"max_fee_cents": 0}},
        )

    def return_intent(self, order="ord_1001"):
        response = self.submit("returns.create", {"order_id": order, "reason": "Wrong item"})
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        intent = response.json()
        self.assertEqual(intent["status"], "pending_approval", response.text)
        return intent

    def approve(self, intent, decision="approve", headers=OPERATOR, plan_hash=None):
        return self.client.post(
            f"/v1/intents/{intent['id']}/approval", headers=headers,
            json={"decision": decision,
                  "plan_hash": intent["approval"]["plan_hash"] if plan_hash is None else plan_hash},
        )

    def metrics(self):
        response = self.client.get("/v1/metrics", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_health_and_capability_discovery(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        response = self.client.get("/v1/capabilities", headers=AGENT)
        self.assertEqual(response.status_code, 200)
        capabilities = {c["id"] for c in response.json()["capabilities"]}
        self.assertEqual(capabilities, {"products.search", "orders.track", "returns.create"})

    def test_missing_and_unknown_credentials_are_rejected(self):
        for headers in ({}, {"Authorization": "Bearer not-a-real-key"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get("/v1/capabilities", headers=headers).status_code, 401)

    def test_agent_cannot_read_operator_queue_or_policy(self):
        for endpoint in ("/v1/intents", "/v1/policies", "/v1/metrics"):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.get(endpoint, headers=AGENT).status_code, 403)

    def test_track_order_returns_verified_result(self):
        response = self.submit()
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        intent = response.json()
        self.assertEqual(intent["status"], "succeeded")
        self.assertIsNotNone(intent["result"])
        self.assertIsNotNone(intent["receipt"])
        self.assertTrue(intent["events"])

    def test_product_search(self):
        response = self.submit("products.search", {"query": "serum"})
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        self.assertEqual(response.json()["status"], "succeeded")
        self.assertIn("serum", str(response.json()["result"]).lower())

    def test_missing_business_input_requests_clarification_without_writing(self):
        response = self.submit("returns.create", {})
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        self.assertEqual(response.json()["status"], "needs_input")
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_unknown_capability_cannot_execute(self):
        response = self.submit("refunds.issue", {"amount": 1000000})
        self.assertIn(response.status_code, (400, 422))
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_client_cannot_supply_identity_or_authority(self):
        response = self.client.post(
            "/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
            json={"capability": "orders.track", "input": {"order_id": "ord_1003"},
                  "customer_id": "cus_bob", "approved": True},
        )
        self.assertEqual(response.status_code, 422)
        response = self.submit("orders.track", {"order_id": "ord_1001", "customer_id": "cus_bob"})
        self.assertEqual(response.status_code, 422)

    def test_another_customers_order_is_not_disclosed(self):
        response = self.submit("orders.track", {"order_id": "ord_1003"})
        if response.status_code in (200, 201, 202):
            self.assertEqual(response.json()["status"], "denied", response.text)
            self.assertIsNone(response.json()["receipt"])
        else:
            self.assertIn(response.status_code, (403, 404), response.text)

    def test_intent_cannot_cross_tenants(self):
        intent = self.submit().json()
        response = self.client.get(f"/v1/intents/{intent['id']}", headers=OTHER)
        self.assertEqual(response.status_code, 404)

    def test_idempotency_replays_the_same_intent(self):
        key = str(uuid4())
        first = self.submit(key=key)
        second = self.submit(key=key)
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(self.metrics()["total_intents"], 1)

    def test_idempotency_key_payload_conflict(self):
        key = str(uuid4())
        self.submit(key=key)
        changed = self.submit(inputs={"order_id": "ord_1002"}, key=key)
        self.assertEqual(changed.status_code, 409)

    def test_idempotency_key_required(self):
        response = self.client.post("/v1/intents", headers=AGENT, json={
            "capability": "orders.track", "input": {"order_id": "ord_1001"}})
        self.assertIn(response.status_code, (400, 422))

    def test_concurrent_duplicate_submissions_share_one_intent(self):
        key = str(uuid4())
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(lambda _: self.submit(key=key), range(4)))
        self.assertTrue(all(r.status_code in (200, 201, 202) for r in responses),
                        [r.text for r in responses])
        self.assertEqual(len({r.json()["id"] for r in responses}), 1)
        self.assertEqual(self.metrics()["total_intents"], 1)

    def test_same_read_new_intent_uses_cache(self):
        self.submit()
        before = self.metrics()["cache_hits"]
        self.submit()
        self.assertEqual(self.metrics()["cache_hits"], before + 1)

    def test_return_approval_produces_one_verified_write(self):
        intent = self.return_intent()
        self.assertEqual(self.metrics()["connector_writes"], 0)
        response = self.approve(intent)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "succeeded", response.text)
        self.assertEqual(result["receipt"]["verification"], "verified")
        self.assertEqual(self.metrics()["connector_writes"], 1)
        replay = self.approve(intent)
        self.assertIn(replay.status_code, (200, 409), replay.text)
        self.assertEqual(self.metrics()["connector_writes"], 1)

    def test_agent_cannot_self_approve(self):
        response = self.approve(self.return_intent(), headers=AGENT)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_wrong_approval_hash_cannot_execute(self):
        response = self.approve(self.return_intent(), plan_hash="0" * 64)
        self.assertIn(response.status_code, (400, 409, 422), response.text)
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_denied_approval_never_writes(self):
        response = self.approve(self.return_intent(), decision="deny")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_return_outside_policy_window_is_denied(self):
        response = self.submit("returns.create", {"order_id": "ord_1002", "reason": "Wrong item"})
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        self.assertEqual(response.json()["status"], "denied", response.text)
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_changed_policy_invalidates_existing_approval(self):
        intent = self.return_intent()
        policy = self.client.get("/v1/policies", headers=OPERATOR).json()
        update = self.client.patch("/v1/policies", headers=OPERATOR,
                                   json={"version": policy["version"], "return_window_days": 20})
        self.assertEqual(update.status_code, 200, update.text)
        response = self.approve(intent)
        if response.status_code == 200:
            self.assertIn(response.json()["status"], ("denied", "failed"), response.text)
        else:
            self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_policy_uses_optimistic_concurrency(self):
        policy = self.client.get("/v1/policies", headers=OPERATOR).json()
        body = {"version": policy["version"], "return_window_days": 20}
        self.assertEqual(self.client.patch("/v1/policies", headers=OPERATOR, json=body).status_code, 200)
        self.assertEqual(self.client.patch("/v1/policies", headers=OPERATOR, json=body).status_code, 409)

    def test_cost_constraint_is_enforced(self):
        policy = self.client.get("/v1/policies", headers=OPERATOR).json()
        updated = self.client.patch("/v1/policies", headers=OPERATOR,
                                    json={"version": policy["version"], "return_fee_cents": 500})
        self.assertEqual(updated.status_code, 200, updated.text)
        response = self.submit("returns.create", {"order_id": "ord_1001", "reason": "Wrong item"},
                               constraints={"max_fee_cents": 0})
        self.assertEqual(response.json()["status"], "denied", response.text)
        self.assertEqual(self.metrics()["connector_writes"], 0)

    def test_negative_cost_constraint_is_invalid(self):
        response = self.submit(constraints={"max_fee_cents": -1})
        self.assertEqual(response.status_code, 422)

    def test_timeout_after_write_reconciles_without_repeating_side_effect(self):
        intent = self.return_intent("ord_1004")
        approved = self.approve(intent)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["status"], "verification_pending", approved.text)
        # The provider committed, but until it is verified the write counts as unresolved, not as done.
        self.assertEqual((self.metrics()["connector_writes"], self.metrics()["operations_unresolved"]), (0, 1))
        self.assertIsNone(approved.json()["receipt"])
        response = self.client.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR, json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "succeeded", response.text)
        self.assertEqual(response.json()["receipt"]["verification"], "verified")
        self.assertEqual((self.metrics()["connector_writes"], self.metrics()["operations_unresolved"]), (1, 0))

    def test_restart_preserves_intent_and_idempotency(self):
        key = str(uuid4())
        intent = self.return_intent()
        tracked = self.submit(key=key).json()
        with TestClient(create_app(db_path=self.db_path)) as restarted:
            restored = restarted.get(f"/v1/intents/{intent['id']}", headers=OPERATOR)
            self.assertEqual(restored.status_code, 200)
            self.assertEqual(restored.json()["status"], "pending_approval")
            replay = restarted.post("/v1/intents", headers={**AGENT, "Idempotency-Key": key},
                                    json={"capability": "orders.track", "input": {"order_id": "ord_1001"},
                                          "constraints": {"max_fee_cents": 0}})
            self.assertEqual(replay.json()["id"], tracked["id"])


if __name__ == "__main__":
    main()
