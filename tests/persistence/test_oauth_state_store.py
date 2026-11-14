"""identity's single-use OAuth state flow against the PostgreSQL store."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import unittest

from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.identity import IdentityError, consume_state, issue_state
    from gateway.persistence.admin import provision_tenant
    from gateway.persistence.ledger import create_pool
    from gateway.persistence.migrate import migrate
    from gateway.persistence.oauth_state import PostgresAuthorizationStateStore

NOW = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)
BINDING = {"tenant_id": "t1", "operator_session_id": "sess_1", "adapter_id": "shop"}


@requires_postgres
class PostgresAuthorizationStateStoreTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        provision_tenant(self.owner_url, "t1", "t1", policy={}, published_by="setup")
        self.pool = create_pool(self.app_url, max_size=8)
        self.addCleanup(self.pool.close)
        self.store = PostgresAuthorizationStateStore(self.pool)

    def issue(self, **overrides):
        return issue_state(self.store, **{**BINDING, "connection_id": "conn_1", "expected_account_id": "acct_1",
                                          "now": NOW, **overrides})

    def reason(self, state, **overrides):
        with self.assertRaises(IdentityError) as caught:
            consume_state(self.store, state, **{**BINDING, "now": NOW, **overrides})
        return caught.exception.reason

    def test_a_state_round_trips_once_and_is_stored_only_as_a_digest(self):
        state = self.issue()
        with self.owner() as conn:
            stored = conn.execute("SELECT * FROM authorization_states").fetchall()
        self.assertEqual(len(stored), 1)
        self.assertNotIn(state, repr(stored))
        record = consume_state(self.store, state, **BINDING, now=NOW + timedelta(minutes=9))
        self.assertEqual((record.connection_id, record.expected_account_id, record.expires_at),
                         ("conn_1", "acct_1", NOW + timedelta(minutes=10)))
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

    def test_a_mismatched_callback_burns_the_state(self):
        state = self.issue()
        self.assertEqual(self.reason(state, operator_session_id="sess_2"), "binding_mismatch")
        self.assertEqual(self.reason(state), "unknown_or_replayed")

    def test_expired_states_are_rejected_and_purged(self):
        self.assertEqual(self.reason(self.issue(), now=NOW + timedelta(minutes=10)), "expired")
        self.issue(ttl=timedelta(minutes=1))
        live = self.issue(ttl=timedelta(minutes=5))
        self.assertEqual(self.store.purge_expired(NOW + timedelta(minutes=2)), 1)
        consume_state(self.store, live, **BINDING, now=NOW + timedelta(minutes=2))


if __name__ == "__main__":
    unittest.main()
