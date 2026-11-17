from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.policy_simulation import replay_intent, simulate


DRAFT = {"return_window_days": 30, "return_fee_cents": 0, "require_return_approval": True}


class SimulationTests(TestCase):
    def setUp(self):
        self.doc = {"id": "int_test", "capability": "returns.create", "input": {"order_id": "ord_1001"},
                    "status": "pending_approval", "plan": {"policy_version": 1}, "policy_version": 1,
                    "created_at": "2026-03-01T00:00:00+00:00", "constraints": {"max_fee_cents": 0}}

    def replay(self, **draft):
        before = deepcopy(self.doc)
        result = replay_intent(self.doc, [], {**DRAFT, **draft}, "2026-01-15T00:00:00+00:00")
        self.assertEqual(self.doc, before)
        return result

    def test_window_flips_both_ways_at_request_time(self):
        self.assertEqual(self.replay()["change"], "approved_to_denied")
        self.doc.update(status="denied", plan=None, error={"code": "return_window_closed"})
        self.assertEqual(self.replay(return_window_days=60)["change"], "denied_to_approved")

    def test_fee_and_rule_order(self):
        self.assertEqual(self.replay(return_fee_cents=500)["simulated"]["code"], "return_window_closed")
        row = self.replay(return_window_days=60, return_fee_cents=500)
        self.assertEqual(row["change"], "approved_to_denied")
        self.assertIn("$5.00", row["simulated"]["reason"])

    def test_non_policy_denial_and_unresolved_unchanged(self):
        for code in ("resource_not_accessible", "operator_denied", "approval_expired", "return_already_exists"):
            self.doc.update(status="denied", error={"code": code})
            self.assertEqual(self.replay()["change"], "unchanged")
        self.doc["status"] = "verification_pending"
        self.assertEqual(self.replay()["actual"]["outcome"], "other")

    def test_missing_evidence(self):
        row = replay_intent(self.doc, [], DRAFT, None)
        self.assertEqual(row["change"], "not_replayable")

    def test_approval_is_not_a_flip(self):
        self.assertEqual(self.replay(return_window_days=60, require_return_approval=False)["change"], "unchanged")

    def test_external_store_unavailable(self):
        with self.assertRaisesRegex(ValueError, "local SQLite"):
            simulate(object(), "maison_demo", DRAFT)


class SimulationHttpTests(TestCase):
    def test_permissions_read_only_and_no_connector(self):
        app = create_app(settings=Settings(db_path=":memory:"))
        with TestClient(app) as client:
            viewer = {"Authorization": "Bearer demo-viewer-key"}
            path = "/v1/policies/simulate"
            self.assertEqual(client.post(path, json=DRAFT).status_code, 401)
            self.assertEqual(client.post(path, json=DRAFT, headers={"Authorization": "Bearer demo-agent-key"}).status_code, 403)
            self.assertEqual(client.post(path, json={}, headers=viewer).status_code, 422)
            empty = client.post(path, json=DRAFT, headers=viewer)
            self.assertEqual(empty.status_code, 200, empty.text)
            self.assertEqual(empty.json()["rows"], [])
            for order in ("ord_1001", "ord_1002", "ord_1003"):
                client.post("/v1/intents", headers={"Authorization": "Bearer demo-agent-key", "Idempotency-Key": order},
                            json={"capability": "returns.create", "input": {"order_id": order, "reason": "Wrong item"}}).raise_for_status()
            conn = app.state.store.conn
            before = list(conn.iterdump())
            with patch("gateway.commerce.registry.TenantConnectors.reader", side_effect=AssertionError("provider called")):
                response = client.post(path, json={**DRAFT, "return_window_days": 60}, headers=viewer)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["summary"]["denied_to_approved"], 1)
            self.assertEqual(list(conn.iterdump()), before)
