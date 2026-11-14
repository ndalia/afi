"""The PostgreSQL OperationStore against 04's StoreContract, its grant re-check, and the worker."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import threading
import time
import unittest

from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres
from tests.recovery.harness import START, VERSIONS, Authority, Clock, FakeProvider, SimulatedCrash
from tests.recovery.test_memory_store import StoreContract, operation

if psycopg is not None:
    from gateway.persistence import TenantContext
    from gateway.persistence.admin import provision_tenant, register_version
    from gateway.persistence.grants import PostgresGrantStore
    from gateway.persistence.ledger import Ledger, create_pool
    from gateway.persistence.migrate import migrate
    from gateway.persistence.operation_store import PostgresOperationStore
    from gateway.workers.ports import ConnectorsById, PreconditionFailed
    from gateway.workers.worker import Worker
    from gateway.workflows.lifecycle import Event, State


class StoreDatabase(PostgresTestCase):
    """Tenants t1/t2 with intents int_1..int_3, the versions the fixtures pin, and a pooled app role."""

    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        for ref in ("w/1", VERSIONS[0], "refund@1"):
            register_version(self.owner_url, "workflow", ref, "sha256:" + ref)
        for ref in ("c/1", VERSIONS[1], "orders@1"):
            register_version(self.owner_url, "connector", ref, "sha256:" + ref)
        for tenant in ("t1", "t2"):
            provision_tenant(self.owner_url, tenant, tenant, policy={}, published_by="setup")
        with self.owner() as conn:
            for tenant in ("t1", "t2"):
                for n in (1, 2, 3):
                    conn.execute("INSERT INTO intents (tenant_id, id, principal_id, idempotency_key, request_hash, "
                                 "capability, status, policy_version, document) "
                                 "VALUES (%s, %s, 'agent_1', %s, 'h', 'returns.create', 'accepted', 1, '{}')",
                                 (tenant, f"int_{n}", f"idem_{n}"))
        self.pool = create_pool(self.app_url, max_size=6)
        self.addCleanup(self.pool.close)


@requires_postgres
class PostgresStoreContractTests(StoreContract, StoreDatabase):
    def setUp(self):
        StoreDatabase.setUp(self)
        StoreContract.setUp(self)

    def make_store(self):
        return PostgresOperationStore(self.pool)


@requires_postgres
class PostgresStoreTests(StoreDatabase):
    def setUp(self):
        super().setUp()
        self.store = PostgresOperationStore(self.pool)

    def grant(self, grant_id: str, *, revoked: bool = False):
        with self.owner() as conn:
            conn.execute("INSERT INTO grants (tenant_id, id, client_id, customer_id, scopes, consented_at, expires_at, "
                         "revoked_at) VALUES ('t1', %s, 'cli_1', %s, '{returns.create}', %s, %s, %s)",
                         (grant_id, "cus_" + grant_id, START - timedelta(hours=1), START + timedelta(days=1),
                          START if revoked else None))
            conn.execute("UPDATE operations SET grant_id = %s WHERE tenant_id = 't1' AND id = 'op_1'", (grant_id,))

    def test_a_revoked_grant_refuses_the_dispatching_write(self):
        self.store.enqueue(operation(), START)
        self.grant("gr_1", revoked=True)
        _, lease = self.store.claim("dispatch", START, 30, "w1")
        with self.assertRaises(PreconditionFailed) as raised:
            self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START, guard=lambda row: [])
        self.assertEqual(raised.exception.reasons, ["grant gr_1 is revoked, expired or missing"])
        self.assertIs(self.store.get("t1", "op_1").state, State.PREPARED)

    def test_a_revoke_waits_for_the_dispatch_holding_the_grant(self):
        self.store.enqueue(operation(), START)
        self.grant("gr_1")
        _, lease = self.store.claim("dispatch", START, 30, "w1")
        revoked = threading.Event()

        def revoke():
            PostgresGrantStore(self.pool).revoke("t1", "gr_1", START)
            revoked.set()

        def guard(row):
            threading.Thread(target=revoke).start()
            time.sleep(0.5)
            self.assertFalse(revoked.is_set(), "revoke must wait for the grant row held FOR SHARE")
            return []

        row = self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, START, guard=guard)
        self.assertIs(row.state, State.DISPATCHING)
        self.assertTrue(revoked.wait(5))

    def test_worker_recovers_a_crash_after_the_provider_committed(self):
        clock = Clock()
        provider = FakeProvider(clock, dispatch_script=["crash_after_commit"])
        worker = lambda owner: Worker(self.store, ConnectorsById(fake=provider), Authority(), clock, owner=owner,
                                      lease_seconds=30)
        self.store.enqueue(replace(operation(), workflow_version=VERSIONS[0], connector_version=VERSIONS[1]),
                           clock())
        with self.assertRaises(SimulatedCrash):
            worker("w1").dispatch_once()
        self.assertIs(self.store.get("t1", "op_1").state, State.DISPATCHING)
        self.assertIsNone(worker("w2").dispatch_once())
        clock.advance(31)
        row = worker("w2").verify_once()
        self.assertEqual((row.state, row.provider_ref, provider.writes), (State.VERIFIED, "ret_1", 1))
        self.assertEqual([event for _, event, _, _ in self.store.history("t1", "op_1")],
                         ["dispatch_claimed", "lease_expired", "verified"])

    def test_an_operation_prepared_by_the_ledger_is_claimed_by_the_store(self):
        with self.owner() as conn:
            conn.execute("INSERT INTO grants (tenant_id, id, client_id, customer_id, scopes, consented_at, expires_at) "
                         "VALUES ('t1', 'gr_1', 'cli_1', 'cus_1', '{refund.create}', now(), now() + interval '1 day')")
        ledger = Ledger(self.pool)
        agent = TenantContext(tenant_id="t1", principal_id="agent_1", role="agent", customer_id="cus_1",
                              grant_id="gr_1", client_id="cli_1")
        intent = ledger.accept_intent(agent, idempotency_key="k1", capability="refund.create",
                                      request={"order": "o1"})[0]
        plan = ledger.save_plan(agent, intent["id"], document={"refund": 10}, workflow_version="refund@1",
                                connector_version="orders@1")
        prepared = ledger.prepare_operation(agent, intent["id"], operation_key="opk_1", request={"amount": 10},
                                            plan_id=plan["id"], approval_id=None, write_connector_id="orders",
                                            verify_connector_id="orders",
                                            pin={"write": "orders", "verify": "orders"})[0]
        now = datetime.now(timezone.utc) + timedelta(seconds=1)
        self.assertEqual(self.store.enqueue(self.store.get("t1", prepared["id"]), now).id, prepared["id"])
        claimed, lease = self.store.claim("dispatch", now, 30, "w1")
        self.assertEqual((claimed.id, claimed.request["connector_pin"]),
                         (prepared["id"], {"write": "orders", "verify": "orders"}))
        row = self.store.transition(lease, State.PREPARED, Event.DISPATCH_CLAIMED, now)
        self.assertIs(row.state, State.DISPATCHING)


if __name__ == "__main__":
    unittest.main()
