from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import time

from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.persistence import (ApprovalMismatch, IdempotencyConflict, NotFound, PermissionDenied,
                                     PolicyVersionConflict, PreconditionFailed, TenantContext)
    from gateway.persistence.admin import provision_tenant, register_version
    from gateway.persistence.ledger import Ledger, create_pool
    from gateway.persistence.migrate import migrate

AGENT = dict(principal_id="agent_1", role="agent", customer_id="cus_1", grant_id="gr_1", client_id="cli_1")


@requires_postgres
class LedgerTest(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        for tenant in ("t_a", "t_b"):
            provision_tenant(self.owner_url, tenant, tenant, policy={"refund_limit": 100}, published_by="setup")
        with self.owner() as conn:
            for tenant in ("t_a", "t_b"):
                conn.execute("INSERT INTO grants (tenant_id, id, client_id, customer_id, scopes, consented_at, expires_at) "
                             "VALUES (%s, 'gr_1', 'cli_1', 'cus_1', '{refund.create}', now(), now() + interval '1 day')",
                             (tenant,))
        register_version(self.owner_url, "workflow", "refund@1", "sha256:w1")
        register_version(self.owner_url, "connector", "orders@1", "sha256:c1")
        self.pool = create_pool(self.app_url, max_size=12)
        self.addCleanup(self.pool.close)
        self.ledger = Ledger(self.pool)
        self.a = TenantContext(tenant_id="t_a", **AGENT)
        self.b = TenantContext(tenant_id="t_b", **AGENT)
        self.op_a = TenantContext(tenant_id="t_a", principal_id="ops_1", role="operator")
        self.worker = TenantContext.for_worker("t_a", "w1")

    def intent(self, key="k1", ctx=None, request=None):
        return self.ledger.accept_intent(ctx or self.a, idempotency_key=key, capability="refund.create",
                                         request=request or {"order": "o1", "amount": 10})[0]

    def planned(self, key="k1"):
        intent = self.intent(key)
        plan = self.ledger.save_plan(self.a, intent["id"], document={"refund": 10}, workflow_version="refund@1",
                                     connector_version="orders@1")
        return intent, plan

    def prepared(self, key="k1"):
        intent, plan = self.planned(key)
        return self.ledger.prepare_operation(self.a, intent["id"], operation_key="opk_" + key, request={"amount": 10},
                                             plan_id=plan["id"], approval_id=None, write_connector_id="orders",
                                             verify_connector_id="orders")[0]

    def test_application_role_cannot_read_or_write_another_tenant(self):
        intent = self.intent()
        with self.assertRaises(NotFound):
            self.ledger.get_intent(self.b, intent["id"])
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', 't_b', true)")
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM intents").fetchone()["n"], 0)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("INSERT INTO intent_events (tenant_id, intent_id, seq, type) VALUES ('t_a', %s, 99, 'x')",
                             (intent["id"],))
        with self.pool.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM intents").fetchone()["n"], 0,
                             "no tenant setting means no rows")

    def test_pooled_connections_do_not_leak_tenant_setting(self):
        self.intent()
        pool = create_pool(self.app_url, min_size=1, max_size=1)
        self.addCleanup(pool.close)
        with pool.connection() as conn:
            conn.execute("SET app.tenant_id = 't_a'")
        with pool.connection() as conn:
            self.assertIsNone(conn.execute("SELECT current_setting('app.tenant_id', true) AS t").fetchone()["t"] or None)
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM intents").fetchone()["n"], 0)

    def test_agent_cannot_read_another_customers_intent_in_same_tenant(self):
        intent = self.intent()
        other = TenantContext(tenant_id="t_a", principal_id="agent_1", role="agent", customer_id="cus_2")
        with self.assertRaises(NotFound):
            self.ledger.get_intent(other, intent["id"])

    def test_concurrent_same_key_creates_one_intent_and_changed_payload_conflicts(self):
        barrier = threading.Barrier(8)

        def accept(_):
            barrier.wait()
            return self.ledger.accept_intent(self.a, idempotency_key="race", capability="refund.create",
                                             request={"order": "o1", "amount": 10})

        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(accept, range(8)))
        self.assertEqual(len({row["id"] for row, _ in results}), 1)
        self.assertEqual(sum(created for _, created in results), 1)
        with self.assertRaises(IdempotencyConflict):
            self.intent("race", request={"order": "o1", "amount": 11})
        self.assertEqual([e["type"] for e in self.ledger.events(self.a, results[0][0]["id"])], ["intent.accepted"])

    def test_events_are_ordered_without_gaps_under_concurrency(self):
        intent = self.intent()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: self.ledger.append_event(self.a, intent["id"], "note", {"i": i}), range(20)))
        self.assertEqual([e["seq"] for e in self.ledger.events(self.a, intent["id"])], list(range(1, 22)))

    def test_rolled_back_transaction_leaves_nothing(self):
        intent = self.intent()
        with self.assertRaises(RuntimeError), self.ledger._tx(self.a) as conn:
            self.ledger._append(conn, self.a, intent["id"], "half", {})
            raise RuntimeError("crash mid-transaction")
        self.assertEqual(len(self.ledger.events(self.a, intent["id"])), 1)
        self.assertEqual(self.ledger.get_intent(self.a, intent["id"])["event_seq"], 1)

    def test_stale_policy_edit_is_rejected_and_pending_approvals_go_stale(self):
        intent, plan = self.planned()
        approval = self.ledger.request_approval(self.a, plan["id"], constraints={"max": 10}, ttl_seconds=600)
        self.assertEqual(self.ledger.publish_policy(self.op_a, expected_version=1, document={"refund_limit": 50}), 2)
        with self.assertRaises(PolicyVersionConflict):
            self.ledger.publish_policy(self.op_a, expected_version=1, document={"refund_limit": 999})
        with self.assertRaises(PermissionDenied):
            self.ledger.publish_policy(self.a, expected_version=2, document={})
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', 't_a', true)")
            self.assertEqual(conn.execute("SELECT status FROM approvals WHERE id = %s", (approval["id"],)).fetchone()["status"],
                             "stale")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE policy_versions SET document = '{}' WHERE version = 1")
        with self.owner() as conn, self.assertRaises(psycopg.errors.RestrictViolation):
            conn.execute("UPDATE policy_versions SET document = '{}' WHERE version = 1")
        with self.assertRaises(PolicyVersionConflict):
            self.ledger.prepare_operation(self.a, intent["id"], operation_key="opk", request={}, plan_id=plan["id"],
                                          approval_id=None, write_connector_id="orders", verify_connector_id="orders")

    def test_approval_binds_exact_plan_hash_and_expiry(self):
        intent, plan = self.planned()
        approval = self.ledger.request_approval(self.a, plan["id"], constraints={"max": 10}, ttl_seconds=600)
        with self.assertRaises(ApprovalMismatch):
            self.ledger.decide_approval(self.op_a, approval["id"], plan_hash="other", approve=True)
        approved = self.ledger.decide_approval(self.op_a, approval["id"], plan_hash=plan["plan_hash"], approve=True)
        self.assertEqual(approved["status"], "approved")
        op, created = self.ledger.prepare_operation(
            self.a, intent["id"], operation_key="opk", request={"amount": 10}, plan_id=plan["id"],
            approval_id=approval["id"], write_connector_id="orders", verify_connector_id="orders",
            pin={"connector": "orders", "fingerprint": "sha256:c1"})
        self.assertTrue(created)
        self.assertEqual((op["workflow_version"], op["connector_version"], op["grant_id"], op["pin"]),
                         ("refund@1", "orders@1", "gr_1", {"connector": "orders", "fingerprint": "sha256:c1"}))

        intent2, plan2 = self.planned("k2")
        short = self.ledger.request_approval(self.a, plan2["id"], constraints={}, ttl_seconds=1)
        time.sleep(1.1)
        self.assertEqual(self.ledger.decide_approval(self.op_a, short["id"], plan_hash=plan2["plan_hash"],
                                                     approve=True)["status"], "expired")

    def test_operation_and_outbox_are_durable_together_and_idempotent(self):
        op = self.prepared()
        intent_id = op["intent_id"]
        again, created = self.ledger.prepare_operation(
            self.a, intent_id, operation_key="opk_k1", request={"amount": 10},
            plan_id=self.ledger.save_plan(self.a, intent_id, document={"refund": 10}, workflow_version="refund@1",
                                          connector_version="orders@1")["id"],
            approval_id=None, write_connector_id="orders", verify_connector_id="orders")
        self.assertEqual((again["id"], created), (op["id"], False))
        self.pool.close()  # simulate a process restart: a new pool sees the accepted work
        self.ledger = Ledger(create_pool(self.app_url))
        self.addCleanup(self.ledger.pool.close)
        claims = self.ledger.claim_outbox("w1", "dispatch", lease_seconds=30, limit=10)
        self.assertEqual([c.operation["id"] for c in claims], [op["id"]])

    def test_concurrent_claims_lease_each_entry_once(self):
        ops = {self.prepared(f"k{i}")["id"] for i in range(10)}
        barrier = threading.Barrier(5)

        def claim(worker):
            barrier.wait()
            return self.ledger.claim_outbox(f"w{worker}", "dispatch", lease_seconds=30, limit=3)

        with ThreadPoolExecutor(5) as pool:
            claimed = [c.operation["id"] for batch in pool.map(claim, range(5)) for c in batch]
        self.assertEqual(sorted(claimed), sorted(ops))

    def test_fencing_token_rejects_a_worker_whose_lease_expired(self):
        op = self.prepared()
        first = self.ledger.claim_outbox("w1", "dispatch", lease_seconds=1, limit=1)[0]
        time.sleep(1.1)
        second = self.ledger.claim_outbox("w2", "dispatch", lease_seconds=30, limit=1)[0]
        self.assertEqual((first.lease_token, second.lease_token), (1, 2))
        self.assertFalse(self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                                          lease_token=first.lease_token))
        self.assertTrue(self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                                         lease_token=second.lease_token, attempt_count=1))
        self.assertFalse(self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                                          lease_token=second.lease_token), "stale expected state")

    def test_revoke_that_commits_first_blocks_dispatch(self):
        op = self.prepared()
        claim = self.ledger.claim_outbox("w1", "dispatch", lease_seconds=30, limit=1)[0]
        with self.owner() as revoker, ThreadPoolExecutor(1) as pool:
            with revoker.transaction():
                revoker.execute("SELECT 1 FROM grants WHERE tenant_id = 't_a' AND id = 'gr_1' FOR UPDATE")
                revoker.execute("UPDATE grants SET revoked_at = now() WHERE tenant_id = 't_a' AND id = 'gr_1'")
                dispatch = pool.submit(self.ledger.transition_operation, self.worker, op["id"], "prepared",
                                       "dispatching", lease_token=claim.lease_token)
                time.sleep(0.5)
                self.assertFalse(dispatch.done(), "dispatch waits on the revoking transaction")
            with self.assertRaises(PreconditionFailed):
                dispatch.result(timeout=10)
        self.assertEqual(self.ledger.get_operation(self.worker, op["id"])["state"], "prepared")

    def test_agents_cannot_drive_operations_or_read_other_customers_evidence(self):
        op = self.prepared()
        self.ledger.record_evidence(self.worker, op["id"], outcome="absent", connector_id="orders", document={})
        with self.assertRaises(PermissionDenied):
            self.ledger.transition_operation(self.a, op["id"], "prepared", "aborted")
        with self.assertRaises(PermissionDenied):
            self.ledger.record_evidence(self.a, op["id"], outcome="matched", connector_id="orders", document={})
        other = TenantContext(tenant_id="t_a", **{**AGENT, "customer_id": "cus_2"})
        with self.assertRaises(NotFound):
            self.ledger.evidence(other, op["id"])
        with self.assertRaises(IdempotencyConflict):
            self.ledger.accept_intent(other, idempotency_key="k1", capability="refund.create",
                                      request={"order": "o1", "amount": 10})
        self.assertEqual(len(self.ledger.evidence(self.a, op["id"])), 1)

    def test_replanning_under_a_new_policy_makes_a_new_plan(self):
        intent, plan = self.planned()
        self.ledger.publish_policy(self.op_a, expected_version=1, document={"refund_limit": 50})
        again = self.ledger.save_plan(self.a, intent["id"], document={"refund": 10}, workflow_version="refund@1",
                                      connector_version="orders@1")
        self.assertNotEqual(again["id"], plan["id"])
        self.assertEqual(again["policy_version"], 2)

    def test_lease_that_expires_during_the_guard_is_refused(self):
        op = self.prepared()
        claim = self.ledger.claim_outbox("w1", "dispatch", lease_seconds=1, limit=1)[0]
        self.assertFalse(self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                                          lease_token=claim.lease_token,
                                                          guard=lambda row: time.sleep(1.5) or []))
        self.assertEqual(self.ledger.get_operation(self.worker, op["id"])["state"], "prepared")

    def test_a_failing_guard_writes_nothing(self):
        op = self.prepared()
        claim = self.ledger.claim_outbox("w1", "dispatch", lease_seconds=30, limit=1)[0]
        seen = []
        with self.assertRaises(PreconditionFailed) as failed:
            self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                             lease_token=claim.lease_token, attempt_count=1,
                                             guard=lambda row: seen.append(row["state"]) or ["budget exhausted"])
        self.assertEqual((seen, failed.exception.reasons), (["prepared"], ["budget exhausted"]))
        after = self.ledger.get_operation(self.worker, op["id"])
        self.assertEqual((after["state"], after["attempt_count"], after["first_dispatched_at"]), ("prepared", 0, None))
        self.assertTrue(self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                                         lease_token=claim.lease_token, guard=lambda row: []))

    def test_uncertain_write_queues_verification_not_redispatch(self):
        op = self.prepared()
        claim = self.ledger.claim_outbox("w1", "dispatch", lease_seconds=30, limit=1)[0]
        self.assertTrue(self.ledger.transition_operation(self.worker, op["id"], "prepared", "dispatching",
                                                         lease_token=claim.lease_token))
        self.assertTrue(self.ledger.transition_operation(self.worker, op["id"], "dispatching", "unknown",
                                                         lease_token=claim.lease_token, last_error_class="timeout"))
        self.assertEqual(self.ledger.claim_outbox("w1", "dispatch", lease_seconds=30, limit=5), [])
        verify = self.ledger.claim_outbox("w1", "verify", lease_seconds=30, limit=5)
        self.assertEqual([c.operation["id"] for c in verify], [op["id"]])
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        self.assertTrue(self.ledger.schedule(self.worker, op["id"], later, lease_token=verify[0].lease_token))
        self.assertEqual(self.ledger.claim_outbox("w1", "verify", lease_seconds=30, limit=5), [])
        self.ledger.record_evidence(self.worker, op["id"], outcome="matched", connector_id="orders",
                                    document={"refund_id": "rf_1"})
        self.assertTrue(self.ledger.transition_operation(self.worker, op["id"], "unknown", "verified"))
        self.assertFalse(self.ledger.transition_operation(self.worker, op["id"], "verified", "verified"))
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', 't_a', true)")
            with self.assertRaises(psycopg.errors.RestrictViolation):
                conn.execute("UPDATE operations SET state = 'failed' WHERE id = %s", (op["id"],))
        self.assertEqual([e["outcome"] for e in self.ledger.evidence(self.worker, op["id"])], ["matched"])
        final = self.ledger.get_operation(self.worker, op["id"])
        self.assertEqual((final["lease_owner"], final["lease_expires_at"], final["lease_token"]), (None, None, 2),
                         "release keeps the monotonic fencing token")
