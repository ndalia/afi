"""Connector output is untrusted: parsing and verification fail closed."""
from unittest import TestCase, main

from gateway.commerce import (AmbiguousOutcome, CommerceContext, ConnectorError, InvalidEvidence, KnownRejection,
                              Order, OrderEvidence, ReturnRecord, ReturnRequest, SafePreDispatchFailure,
                              VerificationUnavailable, owned, parse, verify_return)
from gateway.connectors import AmbiguousWrite, BusinessConflict

CTX = CommerceContext("acme", "cus_alice")
REQUEST = ReturnRequest(order_id="ord_1", reason="Wrong item", fee_cents=0, currency="USD", operation_key="op_1")
RECORD = {"return_id": "ret_1", "order_id": "ord_1", "customer_id": "cus_alice", "status": "created",
          "operation_key": "op_1", "fee_cents": 0, "currency": "USD", "provider_internal": "ignored"}
ORDER = {"id": "ord_1", "customer_id": "cus_alice", "status": "delivered", "delivered_at": None,
         "total_cents": 6800, "currency": "USD", "carrier": "Parcel", "tracking_number": "T1"}


class ContractTests(TestCase):
    def test_matching_return_is_verified_and_extra_provider_fields_are_dropped(self):
        record = verify_return(CTX, REQUEST, RECORD)
        self.assertEqual(record.return_id, "ret_1")
        self.assertNotIn("provider_internal", record.model_dump())

    def test_any_mismatch_or_malformed_evidence_is_invalid(self):
        for field, value in (("customer_id", "cus_bob"), ("order_id", "ord_2"), ("operation_key", "op_2"),
                             ("fee_cents", 100), ("fee_cents", False), ("fee_cents", "0"), ("currency", "EUR"),
                             ("status", "pending"), ("return_id", "")):
            with self.subTest(field=field, value=value), self.assertRaises(InvalidEvidence):
                verify_return(CTX, REQUEST, {**RECORD, field: value})
        for value in (None, [], "created", {"status": "created"}):
            with self.subTest(value=value), self.assertRaises(InvalidEvidence):
                verify_return(CTX, REQUEST, value)

    def test_ownership_is_rechecked_against_server_context(self):
        order = parse(Order, ORDER)
        self.assertTrue(owned(CTX, order))
        self.assertFalse(owned(CommerceContext("acme", "cus_bob"), order))
        self.assertFalse(owned(CommerceContext("acme", None), order))
        self.assertFalse(owned(CTX, None))
        with self.assertRaises(InvalidEvidence):
            parse(OrderEvidence, {**ORDER, "order_id": "ord_1"})

    def test_parse_accepts_typed_records(self):
        record = ReturnRecord.model_validate(RECORD)
        self.assertIs(parse(ReturnRecord, record), record)

    def test_outcome_classes_are_distinct_and_legacy_names_still_work(self):
        classes = (KnownRejection, SafePreDispatchFailure, AmbiguousOutcome, InvalidEvidence, VerificationUnavailable)
        self.assertEqual(len({cls.code for cls in classes}), len(classes))
        for cls in classes:
            self.assertTrue(issubclass(cls, ConnectorError))
        self.assertIs(AmbiguousWrite, AmbiguousOutcome)
        self.assertIs(BusinessConflict, KnownRejection)
        self.assertEqual(KnownRejection("taken", code="return_already_exists").code, "return_already_exists")


if __name__ == "__main__":
    main()
