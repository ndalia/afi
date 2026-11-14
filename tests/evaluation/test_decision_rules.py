"""Independent evaluation of return decisions: constraints, input, approvals and concurrency.

Each case drives the gateway over HTTP and checks the provider's own `returns`
table, so a status code alone can never pass a case.
"""
import threading
from unittest import TestCase
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
ORDER = "ord_1001"


class DecisionCase(TestCase):
    settings: dict = {}

    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:", **self.settings))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, inputs=None, *, max_fee_cents=0, key=None):
        inputs = {"order_id": ORDER, "reason": "too small"} if inputs is None else inputs
        response = self.client.post(
            "/v1/intents",
            headers={**AGENT, "Idempotency-Key": key or str(uuid4())},
            json={"capability": "returns.create", "input": inputs,
                  "constraints": {"max_fee_cents": max_fee_cents}},
        )
        self.assertIn(response.status_code, (200, 201), response.text)
        return response.json()

    def decide(self, intent, decision="approve", plan_hash=None):
        return self.client.post(
            f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
            json={"decision": decision, "plan_hash": plan_hash or intent["approval"]["plan_hash"]},
        )

    def set_policy(self, **changes):
        version = self.client.get("/v1/policies", headers=OPERATOR).json()["version"]
        response = self.client.patch("/v1/policies", headers=OPERATOR, json={"version": version, **changes})
        self.assertEqual(response.status_code, 200, response.text)

    def provider_returns(self):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE tenant_id='maison_demo' AND order_id=?",
                                (ORDER,)).fetchone()[0]

    def assert_denied_without_write(self, body, code):
        self.assertEqual(body["status"], "denied", body)
        self.assertEqual(body["error"]["code"], code, body)
        self.assertIsNone(body.get("receipt"))
        self.assertEqual(self.provider_returns(), 0)


class FeeAndInputTests(DecisionCase):
    def test_fee_constraint_boundary(self):
        self.set_policy(return_fee_cents=500)
        for max_fee, expected in ((0, "denied"), (499, "denied"), (500, "pending_approval"), (501, "pending_approval")):
            with self.subTest(max_fee_cents=max_fee):
                body = self.submit(max_fee_cents=max_fee)
                self.assertEqual(body["status"], expected, body)
                if expected == "denied":
                    self.assertEqual(body["error"]["code"], "fee_constraint_exceeded")
        self.assertEqual(self.provider_returns(), 0)

    def test_fee_raised_after_approval_request_is_not_charged(self):
        self.set_policy(return_fee_cents=100)
        intent = self.submit(max_fee_cents=100)
        self.set_policy(return_fee_cents=900)
        self.assert_denied_without_write(self.decide(intent).json(), "policy_changed")

    def test_receipt_reports_the_bound_fee_and_currency(self):
        self.set_policy(return_fee_cents=250)
        intent = self.submit(max_fee_cents=300)
        result = self.decide(intent).json()["result"]
        self.assertEqual((result["fee_cents"], result["currency"]), (250, "USD"))

    def test_missing_input_asks_for_it_and_never_plans_a_write(self):
        for inputs in ({}, {"reason": "too small"}, {"order_id": ORDER}):
            with self.subTest(inputs=inputs):
                body = self.submit(inputs)
                self.assertEqual(body["status"], "needs_input", body)
                self.assertIsNone(body.get("approval"))
        self.assertEqual(self.provider_returns(), 0)


class ApprovalBindingTests(DecisionCase):
    def test_altered_plan_hash_is_rejected_without_write(self):
        intent = self.submit()
        response = self.decide(intent, plan_hash="0" * 64)
        self.assertIn(response.status_code, (403, 409), response.text)
        self.assertEqual(self.provider_returns(), 0)
        self.assertEqual(self.decide(intent).json()["status"], "succeeded")

    def test_stale_policy_invalidates_pending_approval(self):
        intent = self.submit()
        self.set_policy(return_window_days=60)
        self.assert_denied_without_write(self.decide(intent).json(), "policy_changed")

    def test_conflicting_decision_after_approval_cannot_undo_or_repeat(self):
        intent = self.submit()
        self.assertEqual(self.decide(intent).json()["status"], "succeeded")
        self.assertEqual(self.decide(intent, "deny").status_code, 409)
        self.assertEqual(self.provider_returns(), 1)

    def test_conflicting_decision_after_denial_cannot_execute(self):
        intent = self.submit()
        self.assertEqual(self.decide(intent, "deny").json()["status"], "denied")
        self.assertEqual(self.decide(intent).status_code, 409)
        self.assertEqual(self.provider_returns(), 0)

    def test_concurrent_approve_and_deny_settle_on_one_decision(self):
        intent = self.submit()
        results = {}

        def run(decision):
            results[decision] = self.decide(intent, decision)

        threads = [threading.Thread(target=run, args=(d,)) for d in ("approve", "deny")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        final = self.client.get(f"/v1/intents/{intent['id']}", headers=OPERATOR).json()["status"]
        self.assertIn(final, ("succeeded", "denied"))
        self.assertEqual(self.provider_returns(), 1 if final == "succeeded" else 0)
        self.assertEqual(sorted(r.status_code for r in results.values()), [200, 409])


class ExpiredApprovalTests(DecisionCase):
    settings = {"approval_ttl_seconds": 0}

    def test_expired_approval_never_writes(self):
        self.assert_denied_without_write(self.decide(self.submit()).json(), "approval_expired")


class OverlapTests(DecisionCase):
    def test_concurrent_duplicate_submissions_share_one_intent(self):
        key, bodies = str(uuid4()), []
        threads = [threading.Thread(target=lambda: bodies.append(self.submit(key=key))) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({b["id"] for b in bodies}), 1)

    def test_overlapping_approvals_for_one_order_write_once(self):
        first, second = self.submit(), self.submit()
        self.assertNotEqual(first["id"], second["id"])
        responses = []
        threads = [threading.Thread(target=lambda i=i: responses.append(self.decide(i))) for i in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        statuses = sorted(r.json()["status"] for r in responses)
        self.assertEqual(self.provider_returns(), 1)
        self.assertEqual(statuses.count("succeeded"), 1, statuses)
