from copy import deepcopy
from unittest import TestCase

from gateway.receipts import build_receipt


class ReceiptBuilderTests(TestCase):
    def setUp(self):
        self.doc = {"id": "int_test", "tenant_id": "maison_demo", "principal_id": "agent_alice",
                    "customer_id": "cus_alice", "grant_id": "grant_demo_alice", "capability": "returns.create",
                    "input": {"order_id": "ord_1001"}, "created_at": "2026-01-01", "updated_at": "2026-01-02",
                    "status": "succeeded", "policy_version": 1, "plan": {"fee_cents": 0, "currency": "USD"},
                    "approval": {"status": "approved"}, "receipt": {"verification": "verified", "provider": "OMS",
                    "verified_at": "2026-01-02", "resource": {"return_id": "ret_1"}}}
        self.events = [{"type": "authorization.allowed", "created_at": "2026-01-01", "data": {}},
                       {"type": "approval.granted", "created_at": "2026-01-01", "data": {"operator_id": "operator_demo"}}]

    def build(self):
        before = deepcopy(self.doc)
        receipt = build_receipt(self.doc, self.events, None, "mock")
        self.assertEqual(self.doc, before)
        return receipt

    def test_approved_verified_return(self):
        receipt = self.build()
        self.assertEqual(receipt["outcome"], "completed")
        self.assertEqual(receipt["company_confirmation"]["return_id"], "ret_1")
        self.assertEqual(receipt["operator_decision"]["operator_id"], "operator_demo")
        self.assertTrue(receipt["simulated"])
        self.assertEqual(receipt["unresolved"], [])

    def test_operator_denied_return(self):
        self.doc.update(status="denied", receipt=None, approval={"status": "denied"})
        self.events.append({"type": "approval.denied", "created_at": "2026-01-02", "data": {"operator_id": "operator_demo"}})
        self.events.append({"type": "policy.denied", "created_at": "2026-01-02", "data": {"code": "operator_denied"}})
        receipt = self.build()
        self.assertEqual(receipt["operator_decision"]["status"], "denied")
        self.assertEqual(receipt["authorization"]["decision"], "allowed")
        self.assertEqual(receipt["outcome"], "denied")

    def test_policy_denied_return(self):
        self.doc.update(status="denied", receipt=None, plan=None, approval=None)
        self.events.append({"type": "policy.denied", "created_at": "2026-01-02", "data": {"code": "return_window_closed"}})
        receipt = self.build()
        self.assertIn("outside the business return window", receipt["headline"])
        self.assertEqual(receipt["authorization"]["policy_decision"], "denied")

    def test_unresolved_write(self):
        self.doc.update(status="verification_pending", receipt=None)
        receipt = self.build()
        self.assertEqual(receipt["outcome"], "unresolved")
        self.assertEqual(receipt["company_confirmation"]["status"], "not_confirmed")
        self.assertIn("Nothing will be resent", receipt["unresolved"][0])

    def test_read(self):
        self.doc.update(capability="orders.track", plan=None, approval=None,
                        receipt={"verification": "cached_read", "provider": "OMS", "as_of": "2026-01-01"})
        receipt = self.build()
        self.assertEqual(receipt["company_confirmation"]["status"], "cached_read")
        self.assertEqual(receipt["company_confirmation"]["as_of"], "2026-01-01")

    def test_empty_input_and_mismatch(self):
        self.doc.update(status="needs_input", input={}, receipt=None, plan=None, approval=None)
        self.assertEqual(self.build()["outcome"], "needs_input")
        self.doc.update(status="verification_pending", error={"code": "verification_mismatch"})
        self.assertIn("does not match", self.build()["unresolved"][0])

    def test_live_is_not_labeled_simulated(self):
        receipt = build_receipt(self.doc, self.events, None, "live")
        self.assertFalse(receipt["simulated"])
        self.assertIsNone(receipt["simulated_notice"])
