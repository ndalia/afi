"""Runtime connector versions on the PostgreSQL ledger (migration 0009): a connection published at runtime
registers the exact version its write binding pins, an accepted operation references that immutable row,
and later connection health changes never rewrite it."""
import time
import unittest

from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from psycopg.types.json import Jsonb
    from gateway.persistence.engine_store import PostgresEngineStore, connector_version
    from gateway.persistence.ledger import create_pool
    from gateway.persistence.migrate import migrate

PIN = {"write": "conn_a", "verify": "conn_a", "contract_version": "commerce/v1",
       "write_fingerprint": "f" * 32, "verify_fingerprint": "f" * 32}


@requires_postgres
class RuntimeConnectorVersionTest(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        with self.owner() as conn:
            for tenant in ("maison_demo", "other_demo"):
                conn.execute("INSERT INTO tenants (id, name, policy_version) VALUES (%s, %s, 1)", (tenant, tenant))

    def app(self, tenant):
        conn = psycopg.connect(self.app_url, autocommit=True)
        self.addCleanup(conn.close)
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
        return conn

    def test_registration_is_tenant_bound_idempotent_and_immutable(self):
        pool = create_pool(self.app_url, max_size=2)
        self.addCleanup(pool.close)
        PostgresEngineStore(pool).register_runtime_versions("maison_demo", [PIN])
        PostgresEngineStore(pool).register_runtime_versions("maison_demo", [PIN, PIN])  # another process: no-op
        ref = connector_version(PIN)
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT source, tenant_id, pin FROM connector_versions WHERE ref = %s",
                                          (ref,)).fetchall(), [("runtime", "maison_demo", PIN)])
            with self.assertRaises(psycopg.errors.RestrictViolation):
                conn.execute("UPDATE connector_versions SET pin = '{}' WHERE ref = %s", (ref,))
        app = self.app("maison_demo")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            app.execute("UPDATE connector_versions SET digest = 'x' WHERE ref = %s", (ref,))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            app.execute("DELETE FROM connector_versions WHERE ref = %s", (ref,))
        other = {**PIN, "write": "conn_b", "verify": "conn_b"}
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):  # RLS: only runtime rows, own tenant
            app.execute("INSERT INTO connector_versions (ref, digest, source, tenant_id, pin) VALUES "
                        "(%s, %s, 'runtime', 'other_demo', %s)", (connector_version(other),
                                                                  connector_version(other)[4:], Jsonb(other)))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            app.execute("INSERT INTO connector_versions (ref, digest) VALUES ('pin:x', 'x')")
        with self.assertRaises(psycopg.errors.CheckViolation):  # a runtime ref is the hash it was registered as
            app.execute("INSERT INTO connector_versions (ref, digest, source, tenant_id, pin) VALUES "
                        "('pin:abc', 'def', 'runtime', 'maison_demo', %s)", (Jsonb(other),))

    def test_tenants_read_only_their_own_runtime_pins_and_the_shared_provisioned_ones(self):
        with self.owner() as conn:
            conn.execute("INSERT INTO connector_versions (ref, digest) VALUES ('shopify@1', 'static')")
        pool = create_pool(self.app_url, max_size=2)
        self.addCleanup(pool.close)
        store = PostgresEngineStore(pool)
        store.register_runtime_versions("maison_demo", [PIN])
        ref = connector_version(PIN)
        query = "SELECT ref FROM connector_versions ORDER BY ref"
        self.assertEqual([r[0] for r in self.app("maison_demo").execute(query)], [ref, "shopify@1"])
        self.assertEqual([r[0] for r in self.app("other_demo").execute(query)], ["shopify@1"])
        self.assertEqual([r[0] for r in self.app("").execute(query)], ["shopify@1"])  # unbound: shared only
        self.assertEqual(self.app("other_demo").execute(
            "SELECT count(*) FROM connector_versions WHERE pin IS NOT NULL OR tenant_id IS NOT NULL").fetchone()[0], 0)
        with self.owner() as conn:
            conn.execute("INSERT INTO workflow_versions (ref, digest) VALUES ('wf@1', 'w')")
        for tenant, expected in (("maison_demo", True), ("other_demo", False)):
            with store.tx() as tx:
                tx._q(tenant, "SELECT 1")  # bound to the operation's tenant, as the engine is before checking
                self.assertIs(tx.versions_registered("wf@1", ref), expected)

    def test_registering_inside_an_engine_transaction_does_not_borrow_another_connection(self):
        pool = create_pool(self.app_url, max_size=1)
        self.addCleanup(pool.close)
        store = PostgresEngineStore(pool)
        other = {**PIN, "write": "conn_b", "verify": "conn_b"}
        with self.assertRaises(RuntimeError):
            with store.tx() as tx:
                store.register_runtime_versions("maison_demo", [other])
                raise RuntimeError("the engine transaction rolls back")
        started = time.monotonic()
        with store.tx() as tx:  # the only connection is held: a second borrow would wait for the pool timeout
            self.assertEqual(tx._q("other_demo", "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"],
                             "other_demo")
            store.register_runtime_versions("maison_demo", [PIN, other])
            self.assertTrue(tx.versions_registered("missing", connector_version(PIN)) is False)
            self.assertEqual(tx._q(None, "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"],
                             "other_demo")  # the transaction's tenant binding is restored
        self.assertLess(time.monotonic() - started, 5)
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM connector_versions WHERE source = 'runtime'"
                                          ).fetchone()[0], 2)

    def test_upgrade_from_0008_keeps_provisioned_versions_and_rollback_refuses_runtime_ones(self):
        migrate(self.owner_url, target=8)
        with self.owner() as conn:
            conn.execute("INSERT INTO connector_versions (ref, digest) VALUES ('pin:static', 'static')")
        self.assertEqual(migrate(self.owner_url, target=9), 9)
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT source, tenant_id FROM connector_versions WHERE ref = 'pin:static'")
                             .fetchone(), ("provisioned", None))
        pool = create_pool(self.app_url, max_size=1)
        self.addCleanup(pool.close)
        PostgresEngineStore(pool).register_runtime_versions("maison_demo", [PIN])
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "runtime connector versions exist"):
            migrate(self.owner_url, target=8)


@requires_postgres
class RuntimeConnectionOnPostgresTest(PostgresTestCase):
    """The in-process lab on PostgreSQL: the outbox worker sends the approved write through the runtime binding."""

    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        from tests.connections.harness import LabHarness
        self.h = LabHarness(database_url=self.app_url, migration_database_url=self.owner_url,
                            worker_poll_seconds=0.1)
        self.addCleanup(self.h.close)

    def settle(self, intent_id):
        for _ in range(200):
            intent = self.h.client.get("/v1/intents/" + intent_id, headers={"Authorization": "Bearer demo-operator-key"}
                                       ).json()
            if intent["status"] != "verification_pending":
                return intent
            time.sleep(0.05)
        self.fail(f"{intent_id} did not settle")

    def operation(self):
        with self.owner() as conn:
            return conn.execute("SELECT o.connector_version, o.pin, v.source, v.tenant_id, v.pin, v.registered_at "
                                "FROM operations o JOIN connector_versions v ON v.ref = o.connector_version"
                                ).fetchall()

    def test_accepted_operation_pins_the_runtime_version_and_health_never_rewrites_it(self):
        conn = self.h.ready_connection()
        preview = self.h.lab("prev-1", connection_id=conn["id"], mode="preview", preset="eligible_return").json()
        self.assertEqual((preview["status"], self.h.provider_returns()), ("planned", []))
        body = {"connection_id": conn["id"], "mode": "execute", "preview_run_id": preview["id"],
                "plan_hash": preview["plan_hash"]}
        execute = self.h.lab("exec-1", **body)
        self.assertEqual(execute.status_code, 200, execute.text)
        intent = self.settle(execute.json()["intent"]["id"])
        self.assertEqual((intent["status"], intent["receipt"]["verification"]), ("succeeded", "verified"))
        self.assertEqual(len(self.h.provider_returns()), 1)
        self.assertEqual(self.h.lab("exec-1", **body).json()["id"], execute.json()["id"])
        self.assertEqual(len(self.h.provider_returns()), 1)

        [(ref, pin, source, tenant, registered_pin, registered_at)] = before = self.operation()
        self.assertEqual((ref, source, tenant, registered_pin), (connector_version(pin), "runtime", "maison_demo", pin))
        self.assertEqual((pin["write"], pin["verify"]), (conn["id"], conn["id"]))

        # Health changes: a different account behind the connection degrades it; the pinned version stays.
        conn = self.h.authorize(self.h.client.get(f"/v1/connections/{conn['id']}",
                                                  headers={"Authorization": "Bearer demo-operator-key"}).json(),
                                ref="fixture-other-account")
        self.assertEqual(self.h.check(conn)["connection"]["state"], "degraded")
        self.h.client.get("/v1/capabilities", headers={"Authorization": "Bearer demo-agent-key"})
        self.assertEqual(self.operation(), before)
        self.assertEqual(len(self.h.provider_returns()), 1)


if __name__ == "__main__":
    unittest.main()
