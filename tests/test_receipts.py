from copy import deepcopy
from unittest import TestCase

from pydantic import ValidationError

from gateway.engine import PREFLIGHT_DENIALS, UNRESOLVED
from gateway.models import OperationReceipt
from gateway.receipts import APPROVAL_DENIALS, POLICY_REASONS, build_receipt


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
        self.assertEqual(OperationReceipt.model_validate(receipt).model_dump(), receipt)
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
        self.assertEqual(receipt["authorization"]["policy_decision"], "allowed")
        self.assertIsNone(receipt["authorization"]["policy_code"])
        self.assertEqual(receipt["headline"], "The business operator declined this plan.")
        self.assertEqual(receipt["outcome"], "denied")

    def test_customer_withdrawn_return_records_when_it_was_withdrawn(self):
        self.doc.update(status="denied", receipt=None, approval={"status": "withdrawn"})
        self.events[1:] = [
            {"type": "approval.required", "created_at": "2026-01-01", "data": {}},
            {"type": "approval.withdrawn", "created_at": "2026-01-02", "data": {"principal_id": "agent_alice"}},
            {"type": "policy.denied", "created_at": "2026-01-02", "data": {"code": "customer_withdrew"}},
        ]
        receipt = self.build()
        self.assertEqual(receipt["operator_decision"], {"status": "withdrawn", "operator_id": None, "at": "2026-01-02"})
        self.assertEqual(receipt["headline"], POLICY_REASONS["customer_withdrew"] + ".")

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

    def test_titles_with_and_without_order(self):
        for capability, title, suffix in [
            ("orders.track", "Order tracking", " for ord_1001"),
            ("returns.create", "Return request", " for order ord_1001"),
            ("products.search", "Product search", ""),
        ]:
            for input_data, expected in [({}, title), ({"order_id": None}, title),
                                         ({"order_id": "ord_1001"}, title + suffix)]:
                with self.subTest(capability=capability, input=input_data):
                    self.doc.update(capability=capability, input=input_data)
                    self.assertEqual(self.build()["title"], expected)

    def test_empty_input_and_mismatch(self):
        self.doc.update(status="needs_input", input={}, receipt=None, plan=None, approval=None)
        self.assertEqual(self.build()["outcome"], "needs_input")
        self.doc.update(status="verification_pending", error={"code": "verification_mismatch"})
        self.assertIn("does not match", self.build()["unresolved"][0])

    def test_live_is_not_labeled_simulated(self):
        receipt = build_receipt(self.doc, self.events, None, "live")
        self.assertFalse(receipt["simulated"])
        self.assertIsNone(receipt["simulated_notice"])

    def test_approval_lifecycle_denials_preserve_original_policy_decision(self):
        statuses = {
            "approval_expired": "expired",
            "plan_changed": "invalidated",
            "policy_changed": "stale",
            "approval_mismatch": "approved",
        }
        for code, status in statuses.items():
            with self.subTest(code=code):
                self.doc.update(status="denied", receipt=None, approval={"status": status})
                events = self.events + [{
                    "type": "policy.denied",
                    "created_at": "2026-01-02",
                    "data": {"code": code, "message": "Engine fallback"},
                }]
                receipt = build_receipt(self.doc, events, None, "mock")
                self.assertEqual(receipt["authorization"]["policy_decision"], "allowed")
                self.assertIsNone(receipt["authorization"]["policy_code"])
                self.assertEqual(receipt["operator_decision"]["status"], status)
                self.assertEqual(receipt["headline"], POLICY_REASONS[code] + ".")
                self.assertEqual(receipt["timeline"][-1]["sentence"], POLICY_REASONS[code] + ".")

    def test_all_engine_denials_have_plain_reasons(self):
        codes = set(PREFLIGHT_DENIALS) | {UNRESOLVED[0], "operator_denied", "customer_withdrew", "plan_changed", "connector_unavailable"}
        self.assertEqual(set(POLICY_REASONS), codes)
        for code in codes - APPROVAL_DENIALS:
            with self.subTest(code=code):
                self.doc.update(status="denied", receipt=None, plan=None, approval=None)
                events = self.events[:1] + [{
                    "type": "policy.denied",
                    "created_at": "2026-01-02",
                    "data": {"code": code, "message": "Engine fallback"},
                }]
                receipt = build_receipt(self.doc, events, None, "mock")
                self.assertEqual(receipt["authorization"]["policy_decision"], "denied")
                self.assertEqual(receipt["authorization"]["policy_code"], code)
                self.assertEqual(receipt["headline"], POLICY_REASONS[code] + ".")
                self.assertEqual(receipt["timeline"][-1]["sentence"], POLICY_REASONS[code] + ".")

    def test_typed_receipt_rejects_invalid_nested_fields(self):
        receipt = self.build()
        for section, field, value in [
            ("business", "tenant_id", 123),
            ("requested_by", "principal_id", None),
            ("authorization", "decision", "maybe"),
            ("operator_decision", "status", "unknown"),
            ("company_confirmation", "status", "success"),
        ]:
            with self.subTest(section=section, field=field):
                invalid = deepcopy(receipt)
                invalid[section][field] = value
                with self.assertRaises(ValidationError):
                    OperationReceipt.model_validate(invalid)
        receipt["authorization"]["terms"]["fee_cents"] = "free"
        with self.assertRaises(ValidationError):
            OperationReceipt.model_validate(receipt)

    def test_typed_receipt_rejects_unknown_timeline_fields(self):
        receipt = self.build()
        receipt["timeline"][0]["unexpected"] = "value"
        with self.assertRaises(ValidationError):
            OperationReceipt.model_validate(receipt)
