from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import TestCase

from gateway.identity import (IdentityError, InMemoryAuthorizationStateStore, consume_state, issue_state,
                              require_expected_account)

from .support import NOW

BINDING = {"tenant_id": "tenant_a", "operator_session_id": "sess_1", "adapter_id": "shop"}


class AuthorizationStateTests(TestCase):
    def setUp(self):
        self.store = InMemoryAuthorizationStateStore()

    def issue(self, expected_account_id=None, **overrides):
        return issue_state(self.store, **{**BINDING, "connection_id": "conn_1",
                                          "expected_account_id": expected_account_id, "now": NOW, **overrides})

    def reason(self, state, **overrides):
        with self.assertRaises(IdentityError) as caught:
            consume_state(self.store, state, **{**BINDING, "now": NOW, **overrides})
        self.assertEqual((caught.exception.status, caught.exception.code), (400, "invalid_state"))
        return caught.exception.reason

    def test_valid_callback_returns_the_bound_connection(self):
        record = consume_state(self.store, self.issue(), **BINDING, now=NOW + timedelta(minutes=9))
        self.assertEqual((record.tenant_id, record.connection_id), ("tenant_a", "conn_1"))

    def test_state_is_stored_only_as_a_digest(self):
        state = self.issue()
        self.assertNotIn(state, self.store._states)

    def test_replayed_state_is_rejected(self):
        state = self.issue()
        consume_state(self.store, state, **BINDING, now=NOW)
        self.assertEqual(self.reason(state), "unknown_or_replayed")

    def test_concurrent_callbacks_consume_once(self):
        state = self.issue()

        def attempt(_):
            try:
                consume_state(self.store, state, **BINDING, now=NOW)
                return True
            except IdentityError:
                return False

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(32))), 1)

    def test_expired_state_is_rejected(self):
        self.assertEqual(self.reason(self.issue(), now=NOW + timedelta(minutes=10)), "expired")

    def test_tenant_session_and_adapter_confusion_are_rejected_and_burn_the_state(self):
        for field, value in (("tenant_id", "tenant_b"), ("operator_session_id", "sess_2"), ("adapter_id", "crm")):
            with self.subTest(field=field):
                state = self.issue()
                self.assertEqual(self.reason(state, **{field: value}), "binding_mismatch")
                self.assertEqual(self.reason(state), "unknown_or_replayed")

    def test_missing_and_unknown_state_are_rejected(self):
        self.assertEqual(self.reason(""), "missing")
        self.assertEqual(self.reason("forged"), "unknown_or_replayed")

    def test_reconnect_to_a_different_account_is_rejected(self):
        record = consume_state(self.store, self.issue(expected_account_id="acct_1"), **BINDING, now=NOW)
        require_expected_account(record, "acct_1")
        for actual in ("acct_2", ""):
            with self.subTest(actual=actual), self.assertRaises(IdentityError) as caught:
                require_expected_account(record, actual)
            self.assertEqual((caught.exception.status, caught.exception.code), (409, "account_mismatch"))

    def test_first_connection_accepts_the_reported_account(self):
        require_expected_account(consume_state(self.store, self.issue(), **BINDING, now=NOW), "acct_9")

    def test_unsafe_issue_parameters_are_refused(self):
        for overrides in ({"ttl": timedelta(0)}, {"ttl": timedelta(minutes=16)}, {"connection_id": ""},
                          {"operator_session_id": ""}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.issue(**overrides)
