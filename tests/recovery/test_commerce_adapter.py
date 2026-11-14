"""The worker's adapter over 01's connector contract, against the demo connector and stubs."""
from dataclasses import replace
from unittest import TestCase, main

from gateway.commerce import (AmbiguousOutcome, ConnectorRegistry, Guarantees, InvalidEvidence, KnownRejection,
                              SafePreDispatchFailure, VerificationUnavailable, demo_factories, demo_profile)
from gateway.db import Store
from gateway.workers.commerce import CommerceConnectors, ReturnConnector
from gateway.workers.memory import InMemoryOperationStore
from gateway.workers.ports import Operation
from gateway.workers.worker import Worker
from gateway.workflows.lifecycle import State
from gateway.workflows.retry import Outcome
from tests.recovery.harness import VERSIONS, Authority, Clock


class Raises:
    def __init__(self, error):
        self.error = error

    def create_return(self, ctx, request):
        raise self.error

    def find_return(self, ctx, operation_key):
        raise self.error


class CommerceAdapterTests(TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.registry = ConnectorRegistry.from_profile(demo_profile("maison_demo"), demo_factories(self.store))
        self.pin = self.registry.tenant("maison_demo").pin("returns.create")
        self.connectors = CommerceConnectors(self.registry)

    def operation(self, **request):
        return Operation(
            id="op_1", tenant_id="maison_demo", intent_id="int_1", operation_key="opkey_1",
            write_connector_id=self.pin["write"], verify_connector_id=self.pin["verify"],
            workflow_version=VERSIONS[0], connector_version=VERSIONS[1],
            request={"customer_id": "cus_alice", "order_id": "ord_1001", "reason": "Wrong item", "fee_cents": 0,
                     "currency": "USD", "connector_pin": self.pin, **request})

    def test_write_then_lookup_verifies_with_the_pinned_descriptor_guarantees(self):
        operation = self.operation()
        verifier = self.connectors.verifier(operation)
        self.assertEqual(verifier.guarantees, Guarantees(True, True, 0))
        self.assertIs(verifier.lookup(operation).outcome, Outcome.ABSENT)
        written = self.connectors.writer(operation).dispatch(operation)
        found = verifier.lookup(operation)
        self.assertEqual((written.outcome, found.outcome), (Outcome.ACCEPTED, Outcome.VERIFIED))
        self.assertEqual(found.provider_ref, written.provider_ref)

    def test_lookup_without_the_operations_customer_is_unavailable_not_absent(self):
        operation = self.operation(customer_id=None)
        self.assertIs(self.connectors.verifier(operation).lookup(operation).outcome, Outcome.VERIFICATION_UNAVAILABLE)

    def test_a_record_that_differs_from_the_request_is_invalid_evidence(self):
        self.connectors.writer(self.operation()).dispatch(self.operation())
        changed = self.operation(fee_cents=500)
        self.assertIs(self.connectors.verifier(changed).lookup(changed).outcome, Outcome.INVALID_EVIDENCE)

    def test_typed_errors_map_to_outcomes(self):
        operation = self.operation()
        dispatch = {KnownRejection: Outcome.KNOWN_REJECTION, SafePreDispatchFailure: Outcome.SAFE_PRE_DISPATCH_FAILURE,
                    AmbiguousOutcome: Outcome.AMBIGUOUS_OUTCOME, InvalidEvidence: Outcome.INVALID_EVIDENCE,
                    VerificationUnavailable: Outcome.AMBIGUOUS_OUTCOME}
        lookup = {KnownRejection: Outcome.VERIFICATION_UNAVAILABLE, AmbiguousOutcome: Outcome.VERIFICATION_UNAVAILABLE,
                  InvalidEvidence: Outcome.INVALID_EVIDENCE, VerificationUnavailable: Outcome.VERIFICATION_UNAVAILABLE}
        for error, outcome in dispatch.items():
            with self.subTest(dispatch=error.__name__):
                self.assertIs(ReturnConnector(Raises(error()), Guarantees()).dispatch(operation).outcome, outcome)
        for error, outcome in lookup.items():
            with self.subTest(lookup=error.__name__):
                self.assertIs(ReturnConnector(Raises(error()), Guarantees()).lookup(operation).outcome, outcome)

    def test_connectors_resolve_only_through_a_matching_pin(self):
        repointed = self.operation(connector_pin={**self.pin, "verify_fingerprint": "other"})
        self.assertIsNone(self.connectors.verifier(repointed))
        self.assertIsNotNone(self.connectors.writer(repointed))
        self.assertIsNone(self.connectors.writer(replace(self.operation(), write_connector_id="other")))
        self.assertIsNone(self.connectors.writer(replace(self.operation(), tenant_id="unknown_tenant")))
        self.assertIsNone(self.connectors.writer(self.operation(connector_pin=None)))

    def test_worker_drives_the_demo_connector_to_verified(self):
        clock, store = Clock(), InMemoryOperationStore()
        operation = store.enqueue(self.operation(), clock())
        worker = Worker(store, self.connectors, Authority(), clock, owner="w1")
        self.assertIs(worker.dispatch_once().state, State.AWAITING_VERIFICATION)
        final = worker.verify_once()
        self.assertEqual((final.state, final.provider_ref is not None), (State.VERIFIED, True))
        self.assertIs(store.get(operation.tenant_id, operation.id).state, State.VERIFIED)


if __name__ == "__main__":
    main()
