"""Durability, single-use login, fresh authority, and local grant boundaries."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import sqlite3

from gateway.db import Store
from gateway.identity.grants import Grant
from gateway.identity.store import SQLIdentityStore, SQLiteGrantStore
from tests.persistence.support import PostgresTestCase, requires_postgres


ISSUER = "https://issuer.example.test"


class IdentityStoreTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "identity.db")
        self.db = Store(self.path)
        self.addCleanup(lambda: self.db.close())
        self.store = SQLIdentityStore(self.db)
        self.store.put_account(ISSUER, "operator", "operator", "maison_demo", permissions=["journeys.read"])
        self.store.put_account(ISSUER, "customer", "customer", "maison_demo", customer_id="cus_alice")

    def test_identity_role_determines_only_its_provisioned_mapping(self):
        self.assertIsNone(self.store.account(ISSUER, "operator", "customer"))
        self.assertIsNone(self.store.account("https://other.test", "operator", "operator"))
        self.assertEqual(self.store.account(ISSUER, "operator", "operator")["permissions"], ["journeys.read"])
        self.store.put_client("maison_demo", "agent", "Agent", ["orders.track"])
        self.assertEqual(self.store.client("maison_demo", "agent")["scopes"], ["orders.track"])
        self.assertIsNone(self.store.client("other_demo", "agent"))
        self.assertEqual(self.store.clients("maison_demo"), [{"client_id": "agent", "display_name": "Agent",
                                                            "scopes": ["orders.track"]}])
        self.assertEqual(self.store.clients("other_demo"), [])

    def test_customer_active_is_scoped_and_rechecks_offboarding(self):
        self.assertTrue(self.store.customer_active("maison_demo", "cus_alice"))
        self.assertFalse(self.store.customer_active("other_demo", "cus_alice"))
        self.assertFalse(self.store.customer_active("maison_demo", "operator"))
        self.store.disable_account(ISSUER, "customer", "customer")
        self.assertFalse(self.store.customer_active("maison_demo", "cus_alice"))

    def test_login_is_burned_on_binding_mismatch_and_expiry(self):
        for state, binding, now in (("a" * 64, "wrong", 10), ("b" * 64, "binding", 20),
                                    ("c" * 64, None, 10)):
            self.store.create_login(state, "customer", "verifier", "nonce", "binding", 20)
            self.assertIsNone(self.store.consume_login(state, binding, now))
            self.assertIsNone(self.store.consume_login(state, "binding", 10))

    def test_concurrent_login_callbacks_can_consume_only_once(self):
        state = "a" * 64
        self.store.create_login(state, "customer", "verifier", "nonce", "binding", 20)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.store.consume_login(state, "binding", 10), range(4)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def session(self, *, expires_at=1000):
        self.store.create_session("s" * 64, ISSUER, "operator", "operator", "csrf", 10, expires_at)

    def test_session_idle_refresh_does_not_extend_absolute_expiry(self):
        self.session(expires_at=100)
        self.assertEqual(self.store.session("s" * 64, 20, idle_seconds=50)["last_seen"], 20)
        self.assertEqual(self.store.session("s" * 64, 60, idle_seconds=50)["expires_at"], 100)
        self.assertIsNone(self.store.session("s" * 64, 100, idle_seconds=50))

    def test_session_expiry_logout_and_account_disablement_are_immediate(self):
        self.session()
        self.assertIsNone(self.store.session("s" * 64, 910))
        self.session()
        self.store.revoke_session("s" * 64)
        self.assertIsNone(self.store.session("s" * 64, 11))
        self.session()
        self.store.disable_account(ISSUER, "operator", "operator")
        self.assertIsNone(self.store.session("s" * 64, 11))
        self.assertIsNone(self.store.account(ISSUER, "operator", "operator"))

    def test_reprovisioning_revokes_previous_sessions(self):
        self.session()
        self.store.put_account(ISSUER, "operator", "operator", "other_demo", permissions=["policy.write"])
        self.assertIsNone(self.store.session("s" * 64, 11))

    def test_login_session_and_token_records_survive_restart(self):
        self.session()
        self.store.create_login("a" * 64, "customer", "verifier", "nonce", "binding", 200)
        self.store.put_delegation_token("t" * 64, "maison_demo", "grant", 200)
        self.db.close()
        self.db = Store(self.path)
        self.store = SQLIdentityStore(self.db)
        self.assertEqual(self.store.consume_login("a" * 64, "binding", 20)["verifier"], "verifier")
        self.assertEqual(self.store.session("s" * 64, 20)["csrf"], "csrf")
        self.assertEqual(self.store.delegation_token("t" * 64, 20)["grant_id"], "grant")
        self.assertIsNone(self.store.delegation_token("t" * 64, 200))
        self.assertIsNone(self.store.delegation_token("unrelated", 20))


class SQLiteGrantStoreTests(TestCase):
    def setUp(self):
        self.db = Store(":memory:")
        self.addCleanup(self.db.close)
        self.store = SQLiteGrantStore(self.db)
        now = datetime.now(timezone.utc)
        self.grant = Grant("g1", "maison_demo", "agent", "cus_alice", frozenset({"orders.track"}),
                           now, now + timedelta(hours=1), allowed_resources=frozenset({"order:ord_1001"}))

    def test_roundtrip_scoped_lookups_and_customer_list(self):
        self.store.put(self.grant)
        self.assertEqual(self.store.get("maison_demo", "g1"), self.grant)

        self.assertEqual(self.store.find("maison_demo", "agent", "cus_alice"), self.grant)
        self.assertIsNone(self.store.get("other_demo", "g1"))
        self.assertEqual(self.store.list_for_customer("maison_demo", "someone_else"), [])
        self.assertEqual(self.store.list_for_customer("maison_demo", "cus_alice"), [self.grant])

    def test_active_tuple_unique_and_revocation_immutable(self):
        self.store.put(self.grant)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.put(replace(self.grant, id="g2"))
        revoked_at = self.grant.consented_at + timedelta(minutes=1)
        first = self.store.revoke("maison_demo", "g1", revoked_at)
        second = self.store.revoke("maison_demo", "g1", revoked_at + timedelta(minutes=1))
        self.assertEqual(first, second)
        self.assertIsNone(self.store.find("maison_demo", "agent", "cus_alice"))
        self.store.put(replace(self.grant, id="g2"))
        self.assertEqual(self.store.find("maison_demo", "agent", "cus_alice").id, "g2")

    def test_database_refuses_grant_mutation_and_deletion(self):
        self.store.put(self.grant)
        for statement in ("UPDATE auth_grants SET customer_id='someone_else'",
                          "UPDATE auth_grants SET document=json_set(document,'$.scopes',json('[\"returns.create\"]'))",
                          "DELETE FROM auth_grants"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                with self.db.tx() as conn:
                    conn.execute(statement)
        self.assertEqual(self.store.get("maison_demo", "g1"), self.grant)


@requires_postgres
class PostgresIdentityStoreTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        from gateway.persistence.admin import provision_tenant
        from gateway.persistence.ledger import create_pool
        from gateway.persistence.migrate import migrate
        migrate(self.owner_url)
        self.grant_app_role()
        for tenant in ("maison_demo", "other_demo"):
            provision_tenant(self.owner_url, tenant, tenant, policy={}, published_by="setup")
        self.pool = create_pool(self.app_url)
        self.addCleanup(self.pool.close)
        self.owner_pool = create_pool(self.owner_url)
        self.addCleanup(self.owner_pool.close)
        self.admin = SQLIdentityStore(self.owner_pool)
        self.store = SQLIdentityStore(self.pool)
        self.admin.put_account(ISSUER, "operator", "operator", "maison_demo", permissions=["journeys.read"])

    def test_app_role_reads_owner_provisioned_mapping_without_exposing_other_clients(self):
        self.admin.put_client("maison_demo", "agent", "Agent", ["orders.track"])
        self.assertEqual(self.store.client("maison_demo", "agent")["scopes"], ["orders.track"])
        self.assertIsNone(self.store.client("other_demo", "agent"))
        self.assertEqual(self.store.account(ISSUER, "operator", "operator")["tenant_id"], "maison_demo")

    def test_pre_auth_states_burn_atomically_and_sessions_follow_current_authority(self):
        self.store.create_login("a" * 64, "operator", "verifier", "nonce", "b" * 64, 200)
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(lambda _: self.store.consume_login("a" * 64, "b" * 64, 10), range(4)))
        self.assertEqual(sum(row is not None for row in rows), 1)
        self.store.create_session("c" * 64, ISSUER, "operator", "operator", "csrf", 10, 100)
        self.assertEqual(self.store.session("c" * 64, 20)["permissions"], ["journeys.read"])
        self.admin.disable_account(ISSUER, "operator", "operator")
        self.assertIsNone(self.store.session("c" * 64, 30))

    def test_runtime_cannot_assign_membership_or_raise_registered_client_scopes(self):
        from psycopg.errors import InsufficientPrivilege
        self.admin.put_client("maison_demo", "agent", "Agent", ["orders.track"])
        with self.assertRaises(InsufficientPrivilege):
            self.store.put_account(ISSUER, "attacker", "operator", "maison_demo", permissions=["policy.write"])
        with self.assertRaises(InsufficientPrivilege):
            self.store.put_client("maison_demo", "agent", "Agent", ["orders.track", "returns.create"])
        self.assertIsNone(self.store.account(ISSUER, "attacker", "operator"))
        self.assertEqual(self.store.client("maison_demo", "agent")["scopes"], ["orders.track"])

    def test_preflight_identity_reads_share_current_transaction_without_nested_pool(self):
        from gateway.persistence.operation_store import CURRENT_TX
        self.admin.put_client("maison_demo", "agent", "Agent", ["orders.track"])
        self.admin.put_account(ISSUER, "customer", "customer", "maison_demo", customer_id="cus_alice")
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", ("maison_demo",))
            token = CURRENT_TX.set(conn)
            try:
                with patch.object(self.pool, "connection", side_effect=AssertionError("Nested pool acquisition")):
                    self.assertTrue(self.store.customer_active("maison_demo", "cus_alice"))
                    self.assertEqual(self.store.client("maison_demo", "agent")["scopes"], ["orders.track"])
                    with self.assertRaises(ValueError):
                        self.store.customer_active("other_demo", "cus_alice")
                    self.assertFalse(self.store.customer_active("maison_demo", "unknown"))
            finally:
                CURRENT_TX.reset(token)
        self.admin.disable_account(ISSUER, "customer", "customer")
        self.assertFalse(self.store.customer_active("maison_demo", "cus_alice"))

    def test_delegation_token_resolves_only_durable_grant_and_expires(self):
        from gateway.persistence.grants import PostgresGrantStore
        now = datetime.now(timezone.utc)
        grant = Grant("g1", "maison_demo", "agent", "customer", frozenset({"orders.track"}),
                      now, now + timedelta(hours=1))
        PostgresGrantStore(self.pool).put(grant)
        self.store.put_delegation_token("d" * 64, "maison_demo", "g1", 100)
        self.assertEqual(self.store.delegation_token("d" * 64, 20)["grant_id"], "g1")
        self.assertIsNone(self.store.delegation_token("d" * 64, 100))
