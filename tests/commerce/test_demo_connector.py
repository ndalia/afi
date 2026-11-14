"""The local fixture connector honours the typed contract and stays tenant/customer scoped."""
from unittest import TestCase, main

from gateway.commerce import (VerificationUnavailable, AmbiguousOutcome, CommerceContext, ConnectorRegistry, KnownRejection, ProductQuery,
                              ReturnRequest, demo_factories, demo_profile)
from gateway.db import Store

ALICE = CommerceContext("maison_demo", "cus_alice")
BOB = CommerceContext("maison_demo", "cus_bob")


def request(order_id="ord_1001", key="op_1", **changes):
    return ReturnRequest(**{"order_id": order_id, "reason": "Wrong item", "fee_cents": 0, "currency": "USD",
                            "operation_key": key, **changes})


class DemoConnectorTests(TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        registry = ConnectorRegistry.from_profiles([demo_profile("maison_demo"), demo_profile("other_demo")],
                                                   demo_factories(self.store))
        tenant = registry.tenant("maison_demo")
        self.reader = tenant.reader("returns.create")
        self.writer = tenant.pinned_writer(tenant.pin("returns.create"))
        self.verifier = tenant.pinned_verifier(tenant.pin("returns.create"))

    def test_product_search_filters_by_text_and_price(self):
        names = [p.name for p in self.reader.search_products(ALICE, ProductQuery("daily", 5000))]
        self.assertEqual(names, ["Gentle Cleanser"])

    def test_orders_and_evidence_are_visible_only_to_their_customer(self):
        self.assertEqual(self.reader.get_order(ALICE, "ord_1001").tracking_number, "DEMO-ord_1001")
        self.assertIsNone(self.reader.get_order(BOB, "ord_1001"))
        self.assertIsNone(self.reader.order_evidence(BOB, "ord_1001"))
        self.assertIsNone(self.reader.get_order(CommerceContext("other_demo", "cus_alice"), "ord_1001"))
        evidence = self.reader.order_evidence(ALICE, "ord_1001")
        self.assertEqual((evidence.status, evidence.return_exists), ("delivered", False))

    def test_same_operation_key_returns_the_original_record(self):
        first = self.writer.create_return(ALICE, request())
        self.assertEqual(self.writer.create_return(ALICE, request()), first)
        self.assertTrue(self.reader.order_evidence(ALICE, "ord_1001").return_exists)
        with self.assertRaises(KnownRejection) as changed:
            self.writer.create_return(ALICE, request(reason="Changed"))
        self.assertEqual(changed.exception.code, "idempotency_conflict")
        with self.assertRaises(KnownRejection) as currency:
            self.writer.create_return(ALICE, request(currency="EUR"))
        self.assertEqual(currency.exception.code, "unsupported_currency")
        with self.assertRaises(KnownRejection) as duplicate:
            self.writer.create_return(ALICE, request(key="op_2"))
        self.assertEqual(duplicate.exception.code, "return_already_exists")

    def test_commit_then_timeout_is_ambiguous_and_found_by_key(self):
        with self.assertRaises(AmbiguousOutcome):
            self.writer.create_return(ALICE, request("ord_1004", "op_t"))
        self.assertEqual(self.verifier.find_return(ALICE, "op_t").order_id, "ord_1004")
        self.assertIsNone(self.verifier.find_return(CommerceContext("other_demo", "cus_alice"), "op_t"))
        self.assertIsNone(self.verifier.find_return(BOB, "op_t"))
        with self.assertRaises(VerificationUnavailable):
            self.verifier.find_return(CommerceContext(ALICE.tenant_id, None), "op_t")

    def test_another_customers_order_is_rejected_without_a_write(self):
        with self.assertRaises(KnownRejection):
            self.writer.create_return(BOB, request())
        self.assertIsNone(self.verifier.find_return(BOB, "op_1"))


if __name__ == "__main__":
    main()
