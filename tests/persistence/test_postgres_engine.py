"""The gateway on the PostgreSQL ledger (GATEWAY_DATABASE_URL set): same HTTP behavior as the SQLite
demo, but every write is dispatched by the durable outbox worker, never inline by the request."""
from dataclasses import replace
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.company import load_profiles
from gateway.config import Settings

from .support import PostgresTestCase, requires_postgres

try:
    from gateway.persistence.engine_store import PostgresEngineStore, demo_grants, provision
    from gateway.persistence.ledger import create_pool
    from gateway.persistence.migrate import migrate
    from gateway.persistence.operation_store import PostgresOperationStore
except ImportError:  # optional `postgres` extra not installed; requires_postgres skips the tests
    migrate = None

AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER_AGENT = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


@requires_postgres
class PostgresEngineTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture_path = str(Path(directory.name) / "fixture.sqlite3")
        self.start()

    def start(self, **overrides):
        settings = Settings(db_path=self.fixture_path, database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0)
        self.app = create_app(settings=replace(settings, **overrides))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.worker = self.app.state.worker

    def submit(self, order_id="ord_1001", key=None, reason="Wrong item"):
        response = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": key or str(uuid4())},
                                    json={"capability": "returns.create",
                                          "input": {"order_id": order_id, "reason": reason},
                                          "constraints": {"max_fee_cents": 0}})
        return response

    def approve(self, intent):
        response = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                    json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def get(self, intent, headers=AGENT):
        return self.client.get(f"/v1/intents/{intent['id']}", headers=headers)

    def provider_returns(self, order_id):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE tenant_id='maison_demo' AND order_id=?",
                                (order_id,)).fetchone()[0]

    def operation(self, intent):
        with self.owner() as conn:
            return conn.execute("SELECT id, state FROM operations WHERE intent_id = %s", (intent["id"],)).fetchone()

    def test_an_approved_return_is_sent_only_by_the_worker_and_then_verified(self):
        intent = self.submit().json()
        self.assertEqual(intent["status"], "pending_approval")
        approved = self.approve(intent)
        self.assertEqual(approved["status"], "verification_pending")
        self.assertEqual(self.provider_returns("ord_1001"), 0, "the request must not write inline")
        self.assertEqual(self.operation(intent)[1], "prepared")

        self.assertIsNotNone(self.worker.dispatch_once())
        self.assertIsNotNone(self.worker.verify_once())
        self.assertEqual(self.operation(intent)[1], "verified")
        done = self.get(intent).json()
        self.assertEqual((done["status"], done["receipt"]["verification"]), ("succeeded", "verified"))
        self.assertEqual(self.get(intent).json(), done)
        self.assertEqual(self.provider_returns("ord_1001"), 1)

    def test_events_record_the_request_that_caused_them_and_worker_events_none(self):
        intent = self.client.post("/v1/intents",
                                  headers={**AGENT, "Idempotency-Key": "trace-pg", "X-Request-ID": "agent-call-1"},
                                  json={"capability": "returns.create",
                                        "input": {"order_id": "ord_1001", "reason": "Wrong item"}}).json()
        self.client.post(f"/v1/intents/{intent['id']}/approval",
                         headers={**OPERATOR, "X-Request-ID": "operator-call-1"},
                         json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
        self.worker.dispatch_once()
        events = self.get(intent).json()["events"]
        self.assertEqual(events[0]["request_id"], "agent-call-1")
        self.assertIn("operator-call-1", {event["request_id"] for event in events})
        with self.owner() as conn:
            worker_events = conn.execute(
                "SELECT request_id FROM intent_events WHERE intent_id = %s "
                "AND type IN ('operation.dispatching', 'operation.awaiting_verification')", (intent["id"],)).fetchall()
        self.assertTrue(worker_events)
        self.assertEqual({row[0] for row in worker_events}, {None})

    def test_a_spent_provider_budget_holds_the_next_write_unsent(self):
        self.start(limit_provider_writes_per_minute=1)
        first, second = (self.approve(self.submit(order_id).json()) for order_id in ("ord_1001", "ord_1004"))
        self.worker.dispatch_once()
        self.worker.dispatch_once()
        with self.owner() as conn:
            held = conn.execute("SELECT state, last_error_class, attempt_count FROM operations WHERE intent_id = %s",
                                (second["id"],)).fetchone()
        self.assertEqual(tuple(held), ("prepared", "provider_budget_exhausted", 0))
        self.assertEqual((self.provider_returns("ord_1001"), self.provider_returns("ord_1004")), (1, 0))

    def switch_writes(self, enabled):
        response = self.client.put("/v1/controls/writes", headers=OPERATOR, json={"writes_enabled": enabled})
        self.assertEqual(response.status_code, 200, response.text)

    def held(self, intent):
        with self.owner() as conn:
            return conn.execute("SELECT state, last_error_class FROM operations WHERE intent_id = %s",
                                (intent["id"],)).fetchone()

    def test_a_paused_tenant_holds_its_prepared_return_and_sends_it_once_after(self):
        self.worker.policy = replace(self.worker.policy, hold_delay_seconds=0)
        intent = self.approve(self.submit().json())
        self.switch_writes(False)
        self.worker.dispatch_once()
        self.assertEqual(self.held(intent), ("prepared", "writes_disabled"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)
        self.assertEqual(self.get(intent).json()["status"], "verification_pending")
        refused = self.submit("ord_1002")
        self.assertEqual((refused.status_code, refused.json()["detail"]["code"]), (503, "writes_disabled"))

        self.switch_writes(True)
        self.assertIsNotNone(self.worker.dispatch_once())
        self.worker.verify_once()
        self.assertEqual(self.get(intent).json()["status"], "succeeded")
        self.assertEqual(self.provider_returns("ord_1001"), 1)

    def test_a_first_pause_waits_for_a_dispatch_guard_in_flight(self):
        # No write_controls row exists yet; the pause must still wait for the guard's tenant lock.
        with self.owner() as guard:
            with guard.transaction():
                guard.execute("SELECT 1 FROM tenants WHERE id = 'maison_demo' FOR SHARE")
                pause = threading.Thread(target=self.switch_writes, args=(False,))
                pause.start()
                pause.join(0.5)
                waited = pause.is_alive()
        self.assertTrue(waited, "the pause must wait for the in-flight dispatch guard")
        pause.join(5)
        self.assertFalse(pause.is_alive())
        status = self.client.get("/v1/controls/writes", headers=OPERATOR).json()
        self.assertFalse(status["writes_enabled"])

    def test_the_global_switch_holds_prepared_returns_across_a_restart(self):
        intent = self.approve(self.submit().json())
        self.client.__exit__(None, None, None)
        self.start(writes_enabled=False)
        self.worker.dispatch_once()
        self.assertEqual(self.held(intent), ("prepared", "writes_disabled"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)

    def test_an_ambiguous_write_is_verified_never_sent_again(self):
        intent = self.approve(self.submit("ord_1004").json())
        self.worker.dispatch_once()
        operation_id, state = self.operation(intent)
        self.assertEqual(state, "unknown")
        self.assertEqual(self.get(intent).json()["status"], "verification_pending")
        self.assertIsNone(self.worker.dispatch_once())
        self.worker.reconcile("maison_demo", operation_id)
        self.assertEqual(self.get(intent).json()["status"], "succeeded")
        self.assertEqual(self.provider_returns("ord_1004"), 1)

    def test_a_prepared_return_survives_a_restart_and_is_sent_once(self):
        intent = self.approve(self.submit().json())
        self.client.__exit__(None, None, None)
        self.start()
        self.worker.dispatch_once()
        self.worker.verify_once()
        self.assertEqual(self.get(intent).json()["status"], "succeeded")
        self.assertEqual(self.provider_returns("ord_1001"), 1)

    def test_the_background_worker_settles_the_intent(self):
        self.client.__exit__(None, None, None)
        self.start(worker_poll_seconds=0.05)
        intent = self.approve(self.submit().json())
        deadline = time.monotonic() + 10
        while self.get(intent).json()["status"] != "succeeded":
            self.assertLess(time.monotonic(), deadline, "the worker did not settle the intent")
            time.sleep(0.05)
        self.assertEqual(self.provider_returns("ord_1001"), 1)

    def test_a_retry_replays_and_a_changed_request_conflicts(self):
        key = str(uuid4())
        first = self.submit(key=key).json()
        self.assertEqual(self.submit(key=key).json()["id"], first["id"])
        changed = self.submit(key=key, reason="Too small")
        self.assertEqual((changed.status_code, changed.json()["detail"]["code"]), (409, "idempotency_conflict"))

    def test_another_tenant_cannot_read_the_intent(self):
        intent = self.submit().json()
        self.assertEqual(self.get(intent, OTHER_AGENT).status_code, 404)

    def test_policy_saves_publish_a_new_version_and_refuse_a_stale_one(self):
        saved = self.client.patch("/v1/policies", headers=OPERATOR, json={"version": 1, "return_window_days": 14})
        self.assertEqual((saved.status_code, saved.json()["version"]), (200, 2))
        stale = self.client.patch("/v1/policies", headers=OPERATOR, json={"version": 1, "return_window_days": 7})
        self.assertEqual((stale.status_code, stale.json()["detail"]["code"]), (409, "policy_version_conflict"))
        self.assertEqual(self.client.get("/v1/policies", headers=OPERATOR).json()["return_window_days"], 14)
        with self.owner() as conn:
            versions = conn.execute("SELECT version, published_by FROM policy_versions WHERE tenant_id = 'maison_demo' "
                                    "ORDER BY version").fetchall()
        self.assertEqual(versions, [(1, "provisioning"), (2, "operator_demo")])

    def test_the_operation_records_the_grant_that_authorized_it(self):
        intent = self.approve(self.submit().json())
        with self.owner() as conn:
            row = conn.execute("SELECT grant_id, request->>'grant_id' FROM operations WHERE intent_id = %s",
                               (intent["id"],)).fetchone()
        self.assertEqual((row[0], row[1]), ("grant_demo_alice", "grant_demo_alice"))
        self.assertNotIn("grant_id", intent)

    def test_a_grant_revoked_before_dispatch_blocks_the_write(self):
        intent = self.approve(self.submit().json())
        with self.owner() as conn:
            conn.execute("UPDATE grants SET revoked_at = now() "
                         "WHERE tenant_id = 'maison_demo' AND id = 'grant_demo_alice'")
        self.worker.dispatch_once()
        self.assertEqual(self.operation(intent)[1], "aborted")
        denied = self.get(intent).json()
        self.assertEqual((denied["status"], denied["error"]["code"]), ("denied", "delegation_revoked"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)

    def test_a_policy_change_after_approval_aborts_the_dispatch(self):
        intent = self.approve(self.submit().json())
        self.client.patch("/v1/policies", headers=OPERATOR, json={"version": 1, "return_window_days": 14})
        self.worker.dispatch_once()
        self.assertEqual(self.operation(intent)[1], "aborted")
        denied = self.get(intent).json()
        self.assertEqual((denied["status"], denied["error"]["code"]), ("denied", "policy_changed"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)

    def test_reads_are_cached_in_the_ledger_for_every_replica(self):
        def search():
            return self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                                    json={"capability": "products.search", "input": {"query": "serum"}})
        self.assertEqual(search().status_code, 200)
        self.assertEqual(search().status_code, 200)
        metrics = self.client.get("/v1/metrics", headers=OPERATOR).json()
        self.assertEqual((metrics["cache_misses"], metrics["cache_hits"]), (1, 1))


    def test_an_order_that_became_ineligible_after_approval_is_not_sent(self):
        intent = self.approve(self.submit().json())
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE orders SET status='in_transit' WHERE tenant_id='maison_demo' AND id='ord_1001'")
        self.worker.dispatch_once()
        self.assertEqual(self.operation(intent)[1], "aborted")
        denied = self.get(intent).json()
        self.assertEqual((denied["status"], denied["error"]["code"]), ("denied", "order_not_delivered"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)

    def test_a_capability_disabled_after_approval_holds_the_operation(self):
        intent = self.approve(self.submit().json())
        engine = self.app.state.engine
        enabled, engine.enabled_capabilities = engine.enabled_capabilities, lambda tenant_id: frozenset()
        self.worker.dispatch_once()
        with self.owner() as conn:
            held = conn.execute("SELECT state, last_error_class FROM operations WHERE intent_id = %s",
                                (intent["id"],)).fetchone()
        self.assertEqual(held, ("prepared", "connector_unavailable"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)
        engine.enabled_capabilities = enabled

    def test_dispatch_facts_are_read_in_the_transition_transaction(self):
        # One pooled connection: preflight must not need a second one.
        pool = create_pool(self.app_url, min_size=1, max_size=1)
        self.addCleanup(pool.close)
        engine, worker = self.app.state.engine, self.worker
        engine.store = PostgresEngineStore(pool)
        worker.store = PostgresOperationStore(pool)
        intent = self.approve(self.submit().json())
        self.assertIsNotNone(worker.dispatch_once())
        self.assertIn(self.operation(intent)[1], {"awaiting_verification", "verified"})

    def test_concurrent_retries_under_one_key_replay_one_intent(self):
        key, barrier, results = str(uuid4()), threading.Barrier(8), []

        def submit():
            barrier.wait()
            response = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": key},
                                        json={"capability": "products.search", "input": {"query": "serum"}})
            results.append((response.status_code, response.json().get("id")))

        threads = [threading.Thread(target=submit) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(len(results), 8)
        self.assertEqual({status for status, _ in results}, {200})
        self.assertEqual(len({intent_id for _, intent_id in results}), 1)

    def test_startup_skips_pinning_a_return_connector_that_is_disabled(self):
        self.client.__exit__(None, None, None)
        profile = load_profiles(None)["maison_demo"]
        disabled = profile.model_copy(update={"connectors": tuple(
            c.model_copy(update={"enabled": False}) for c in profile.connectors)})
        path = Path(self.fixture_path).with_name("maison.json")
        path.write_text(disabled.model_dump_json())
        self.start(company_config=str(path))
        self.assertNotIn("returns.create", self.app.state.profiles["maison_demo"].available_capabilities())

    def slow_evidence(self, seconds):
        reader = self.app.state.engine.registry.tenant("maison_demo").reader("returns.create")
        original = reader.order_evidence

        def slow(*args, **kwargs):
            time.sleep(seconds)
            return original(*args, **kwargs)
        return patch.object(reader, "order_evidence", slow)

    def test_an_approval_that_expires_during_preflight_does_not_authorize_the_write(self):
        self.client.__exit__(None, None, None)
        self.start(approval_ttl_seconds=1)
        intent = self.approve(self.submit().json())
        with self.slow_evidence(1.2):
            self.worker.dispatch_once()
        self.assertEqual(self.operation(intent)[1], "aborted")
        self.assertEqual(self.get(intent).json()["error"]["code"], "approval_expired")
        self.assertEqual(self.provider_returns("ord_1001"), 0)

    def test_a_preflight_that_outlasts_the_lease_holds_instead_of_sending(self):
        intent = self.approve(self.submit().json())
        self.worker.lease_seconds = 0.3
        with self.slow_evidence(0.5):
            self.worker.dispatch_once()
        with self.owner() as conn:
            held = conn.execute("SELECT state, last_error_class FROM operations WHERE intent_id = %s",
                                (intent["id"],)).fetchone()
        self.assertEqual(held, ("prepared", "connector_unavailable"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)

    def test_an_ineligible_order_read_after_the_lease_is_still_denied(self):
        intent = self.approve(self.submit().json())
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE orders SET status='in_transit' WHERE tenant_id='maison_demo' AND id='ord_1001'")
        self.worker.lease_seconds = 0.3
        with self.slow_evidence(0.5):
            self.worker.dispatch_once()
        self.assertEqual(self.operation(intent)[1], "aborted")
        denied = self.get(intent).json()
        self.assertEqual((denied["status"], denied["error"]["code"]), ("denied", "order_not_delivered"))
        self.assertEqual(self.provider_returns("ord_1001"), 0)


@requires_postgres
class UnprovisionedLedgerTest(PostgresTestCase):
    def test_startup_refuses_a_ledger_without_its_tenants_and_versions(self):
        migrate(self.owner_url)
        self.grant_app_role()
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(db_path=str(Path(directory) / "fixture.sqlite3"), database_url=self.app_url,
                                worker_poll_seconds=0)
            with self.assertRaisesRegex(RuntimeError, "not provisioned for: tenant maison_demo"):
                create_app(settings=settings)


@requires_postgres
class DemoGrantProvisioningTest(PostgresTestCase):
    def test_demo_grants_are_seeded_for_mock_tenants_only(self):
        migrate(self.owner_url)
        profiles = [p.model_copy(update={"environment": "sandbox"}) if p.tenant_id == "other_demo" else p
                    for p in load_profiles(None).values()]
        provision(self.owner_url, {p.tenant_id: p.display_name for p in profiles}, [], demo_grants(profiles))
        with self.owner() as conn:
            seeded = conn.execute("SELECT tenant_id, id FROM grants ORDER BY id").fetchall()
        self.assertEqual([(r[0], r[1]) for r in seeded], [("maison_demo", "grant_demo_alice")])
