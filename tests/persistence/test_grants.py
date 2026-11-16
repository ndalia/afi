from datetime import datetime, timedelta, timezone
import importlib.util
import unittest

from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

HAS_IDENTITY = importlib.util.find_spec("gateway.identity") is not None
if psycopg is not None and HAS_IDENTITY:
    from gateway.identity.grants import Grant
    from gateway.persistence.admin import provision_tenant
    from gateway.persistence.grants import PostgresGrantStore
    from gateway.persistence.ledger import create_pool
    from gateway.persistence.migrate import migrate

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)


@unittest.skipUnless(HAS_IDENTITY, "needs gateway.identity (identity contracts)")
@requires_postgres
class GrantStoreTest(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        for tenant in ("t_a", "t_b"):
            provision_tenant(self.owner_url, tenant, tenant, policy={}, published_by="setup")
        self.pool = create_pool(self.app_url)
        self.addCleanup(self.pool.close)
        self.store = PostgresGrantStore(self.pool)
        self.grant = Grant(id="gr_1", tenant_id="t_a", client_id="cli", customer_id="cus", scopes=frozenset({"refund"}),
                           consented_at=NOW, expires_at=NOW + timedelta(days=30),
                           allowed_resources=frozenset({"order:o1"}))
        self.store.put(self.grant)

    def test_round_trip_and_tenant_scoping(self):
        self.assertEqual(self.store.find("t_a", "cli", "cus"), self.grant)
        self.assertEqual(self.store.get("t_a", "gr_1"), self.grant)
        self.assertIsNone(self.store.get("t_b", "gr_1"))
        self.assertIsNone(self.store.find("t_b", "cli", "cus"))

    def test_one_active_grant_per_client_and_customer(self):
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.store.put(Grant(id="gr_2", tenant_id="t_a", client_id="cli", customer_id="cus", scopes=frozenset(),
                                 consented_at=NOW, expires_at=NOW + timedelta(days=1)))

    def test_revocation_is_set_once_and_visible_immediately(self):
        first = self.store.revoke("t_a", "gr_1", NOW + timedelta(days=1))
        self.assertEqual(first.revoked_at, NOW + timedelta(days=1))
        self.assertIsNone(self.store.find("t_a", "cli", "cus"))
        self.assertEqual(self.store.revoke("t_a", "gr_1", NOW + timedelta(days=2)).revoked_at, first.revoked_at)
        self.assertIsNone(self.store.revoke("t_b", "gr_1", NOW))
        with self.owner() as conn, self.assertRaises(psycopg.errors.RestrictViolation):
            conn.execute("UPDATE grants SET scopes = '{admin}' WHERE id = 'gr_1'")
