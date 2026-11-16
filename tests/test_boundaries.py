"""Focused checks for execution, verification, and transport boundaries."""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings
from gateway.db import canonical


AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
OTHER = {"Authorization": "Bearer demo-other-agent-key"}


class ExecutionBoundaryTests(TestCase):
    def client_for(self, **settings):
        app = create_app(settings=Settings(db_path=":memory:", **settings))
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return app, client

    @staticmethod
    def submit_return(client, *, max_fee_cents=0):
        return client.post(
            "/v1/intents",
            headers={**AGENT, "Idempotency-Key": str(uuid4())},
            json={"capability": "returns.create",
                  "input": {"order_id": "ord_1001", "reason": "Wrong item"},
                  "constraints": {"max_fee_cents": max_fee_cents}},
        )

    @staticmethod
    def approve(client, intent):
        return client.post(
            f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
            json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]},
        )

    def metrics(self, client):
        response = client.get("/v1/metrics", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def writes(self, client):
        return self.metrics(client)["connector_writes"]

    def unresolved_operations(self, client):
        return self.metrics(client)["operations_unresolved"]

    def test_expired_approval_never_executes(self):
        _, client = self.client_for(approval_ttl_seconds=0)
        intent = self.submit_return(client).json()
        self.assertEqual(intent["status"], "pending_approval")
        response = self.approve(client, intent)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(response.json()["error"]["code"], "approval_expired")
        self.assertEqual(self.writes(client), 0)

    def test_modified_plan_input_or_constraints_invalidates_approval(self):
        changes = (("plan", "fee_cents", 500), ("input", "reason", "Changed reason"),
                   ("constraints", "max_fee_cents", 500))
        for section, field, value in changes:
            with self.subTest(section=section):
                app, client = self.client_for()
                intent = self.submit_return(client).json()
                with app.state.store.tx() as conn:
                    document = json.loads(conn.execute(
                        "SELECT document FROM intents WHERE id=?", (intent["id"],)).fetchone()[0])
                    document[section][field] = value
                    conn.execute("UPDATE intents SET document=? WHERE id=?",
                                 (canonical(document), intent["id"]))
                response = self.approve(client, intent)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["error"]["code"], "plan_changed")
                self.assertEqual(response.json()["approval"]["status"], "invalidated")
                self.assertEqual(self.writes(client), 0)

    def test_concurrent_approvals_create_one_operation_and_one_effect(self):
        app, client = self.client_for()
        intent = self.submit_return(client).json()
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(lambda _: self.approve(client, intent), range(4)))
        self.assertTrue(all(response.status_code == 200 for response in responses),
                        [response.text for response in responses])
        self.assertEqual(self.writes(client), 1)
        with app.state.store.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 1)
        saved = client.get(f"/v1/intents/{intent['id']}", headers=OPERATOR).json()
        self.assertEqual(saved["status"], "succeeded")

    def test_timeout_before_write_stays_uncertain_without_blind_retry(self):
        app, client = self.client_for()
        intent = self.submit_return(client).json()
        with patch.object(app.state.engine.registry.tenant("maison_demo").writer("returns.create"), "create_return", side_effect=TimeoutError) as create:
            approved = self.approve(client, intent)
            repeated = self.approve(client, intent)
            reconciled = client.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR)
        self.assertEqual(create.call_count, 1)
        for response in (approved, repeated, reconciled):
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "verification_pending")
            self.assertIsNone(response.json()["receipt"])
        self.assertEqual(reconciled.json()["error"]["code"], "verification_unavailable")
        self.assertEqual(self.writes(client), 0)

    def test_committed_write_can_be_reconciled_after_process_restart(self):
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / "restart.db")
            with TestClient(create_app(db_path=path)) as client:
                intent = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "restart-return"},
                                     json={"capability": "returns.create", "input": {
                                         "order_id": "ord_1004", "reason": "Wrong item"}}).json()
                response = self.approve(client, intent)
                self.assertEqual(response.json()["status"], "verification_pending", response.text)
                self.assertEqual((self.writes(client), self.unresolved_operations(client)), (0, 1))
            with TestClient(create_app(db_path=path)) as restarted:
                response = restarted.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "succeeded")
                self.assertEqual(self.writes(restarted), 1)

    def test_revoked_delegated_scope_is_rechecked_at_execution(self):
        _, client = self.client_for()
        intent = self.submit_return(client).json()
        revoked = replace(DEMO_PRINCIPALS["demo-agent-key"], scopes=frozenset({"orders.track"}))
        with patch.dict(DEMO_PRINCIPALS, {"demo-agent-key": revoked}):
            response = self.approve(client, intent)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(response.json()["error"]["code"], "delegation_revoked")
        self.assertEqual(self.writes(client), 0)

    def test_malformed_provider_evidence_cannot_be_reported_as_success(self):
        app, client = self.client_for()
        intent = self.submit_return(client).json()
        connector = app.state.engine.registry.tenant("maison_demo").writer("returns.create")
        with patch.object(connector, "find_return", return_value={"status": "created"}):
            response = self.approve(client, intent)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "verification_pending")
        self.assertEqual(result["error"]["code"], "verification_mismatch")
        self.assertIsNone(result["receipt"])
        # The company may hold the return, but nothing has confirmed it, so it counts as unresolved.
        self.assertEqual((self.writes(client), self.unresolved_operations(client)), (0, 1))
        recovered = client.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR)
        self.assertEqual(recovered.json()["status"], "succeeded", recovered.text)
        self.assertEqual((self.writes(client), self.unresolved_operations(client)), (1, 0))

    def test_provider_customer_currency_and_operation_key_must_match(self):
        for field, bad_value in (("customer_id", "cus_someone_else"),
                                 ("currency", "EUR"),
                                 ("operation_key", "op_unrelated"),
                                 ("fee_cents", False)):
            with self.subTest(field=field):
                app, client = self.client_for()
                intent = self.submit_return(client).json()
                connector = app.state.engine.registry.tenant("maison_demo").writer("returns.create")
                original = connector.find_return

                def mismatched(ctx, operation_key):
                    return {**original(ctx, operation_key).model_dump(), field: bad_value}

                with patch.object(connector, "find_return", side_effect=mismatched):
                    response = self.approve(client, intent)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "verification_pending")
                self.assertEqual(response.json()["error"]["code"], "verification_mismatch")
                self.assertIsNone(response.json()["receipt"])
                self.assertEqual((self.writes(client), self.unresolved_operations(client)), (0, 1))

    def test_fee_constraint_rejects_boolean_and_numeric_string(self):
        _, client = self.client_for()
        for value in (True, False, "0", "100"):
            with self.subTest(value=value):
                response = self.submit_return(client, max_fee_cents=value)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.writes(client), 0)

    def test_body_limit_covers_content_length_and_streamed_chunks(self):
        _, client = self.client_for()
        headers = {**AGENT, "Idempotency-Key": "large-body", "Content-Type": "application/json"}
        for content in (b"x" * 20_000, iter([b"x" * 9_000, b"y" * 9_000])):
            with self.subTest(content_type=type(content).__name__):
                response = client.post("/v1/intents", headers=headers, content=content)
                self.assertEqual(response.status_code, 413, response.text)
                self.assertEqual(response.json()["detail"]["code"], "body_too_large")
        self.assertEqual(self.writes(client), 0)

    def test_rate_limit_has_retry_after_and_isolated_principals(self):
        _, client = self.client_for(rate_limit_per_minute=2)
        for _ in range(2):
            self.assertEqual(client.get("/v1/capabilities", headers=AGENT).status_code, 200)
        blocked = client.get("/v1/capabilities", headers=AGENT)
        self.assertEqual(blocked.status_code, 429, blocked.text)
        self.assertTrue(1 <= int(blocked.headers["Retry-After"]) <= 61)
        self.assertEqual(client.get("/v1/capabilities", headers=OTHER).status_code, 200)
        self.assertEqual(client.get("/v1/metrics", headers=OPERATOR).status_code, 200)

    def test_operator_denial_records_actor_and_bound_plan(self):
        _, client = self.client_for()
        intent = self.submit_return(client).json()
        response = client.post(
            f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
            json={"decision": "deny", "plan_hash": intent["approval"]["plan_hash"]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "denied")
        events = [event for event in response.json()["events"] if event["type"] == "approval.denied"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["data"], {
            "operator_id": "operator_demo", "plan_hash": intent["approval"]["plan_hash"]})
        self.assertEqual(self.writes(client), 0)

    def test_revoked_read_scope_blocks_saved_results_and_capability_discovery(self):
        _, client = self.client_for()
        headers = {**AGENT, "Idempotency-Key": "read-scope-test"}
        body = {"capability": "orders.track", "input": {"order_id": "ord_1001"}}
        intent = client.post("/v1/intents", headers=headers, json=body).json()
        revoked = replace(DEMO_PRINCIPALS["demo-agent-key"], scopes=frozenset({"products.search"}))
        with patch.dict(DEMO_PRINCIPALS, {"demo-agent-key": revoked}):
            saved = client.get(f"/v1/intents/{intent['id']}", headers=AGENT)
            replay = client.post("/v1/intents", headers=headers, json=body)
            catalog = client.get("/v1/capabilities", headers=AGENT).json()
        self.assertEqual(saved.status_code, 403, saved.text)
        self.assertEqual(replay.status_code, 403, replay.text)
        self.assertEqual(saved.json()["detail"]["code"], "scope_required")
        self.assertEqual([item["id"] for item in catalog["capabilities"]], ["products.search"])
        self.assertNotIn("ord_1001", saved.text)

    def test_rebound_principal_cannot_read_or_replay_previous_customer_data(self):
        _, client = self.client_for()
        headers = {**AGENT, "Idempotency-Key": "rebound-principal-test"}
        body = {"capability": "orders.track", "input": {"order_id": "ord_1001"}}
        intent = client.post("/v1/intents", headers=headers, json=body).json()
        rebound = replace(DEMO_PRINCIPALS["demo-agent-key"], customer_id="cus_bob")
        with patch.dict(DEMO_PRINCIPALS, {"demo-agent-key": rebound}):
            saved = client.get(f"/v1/intents/{intent['id']}", headers=AGENT)
            replay = client.post("/v1/intents", headers=headers, json=body)
            changed = client.post("/v1/intents", headers=headers, json={
                "capability": "orders.track", "input": {"order_id": "ord_1003"}})
        for response in (saved, replay, changed):
            self.assertEqual(response.status_code, 404, response.text)
            self.assertNotIn("ord_1001", response.text)

    def test_transferred_order_blocks_saved_result_and_replay_but_safe_records_remain_readable(self):
        app, client = self.client_for()
        headers = {**AGENT, "Idempotency-Key": "order-transfer-test"}
        body = {"capability": "orders.track", "input": {"order_id": "ord_1001"}}
        intent = client.post("/v1/intents", headers=headers, json=body).json()
        incomplete = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "incomplete-transfer"},
                                 json={"capability": "returns.create", "input": {"order_id": "ord_1001"}}).json()
        denied = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "denied-transfer"},
                            json={"capability": "orders.track", "input": {"order_id": "ord_1003"}}).json()
        with app.state.store.tx() as conn:
            conn.execute("UPDATE orders SET customer_id=? WHERE tenant_id=? AND id=?",
                         ("cus_bob", "maison_demo", "ord_1001"))
        saved = client.get(f"/v1/intents/{intent['id']}", headers=AGENT)
        replay = client.post("/v1/intents", headers=headers, json=body)
        for response in (saved, replay):
            self.assertEqual(response.status_code, 404, response.text)
            self.assertNotIn("DEMO-ord_1001", response.text)
        for record, status in ((incomplete, "needs_input"), (denied, "denied")):
            response = client.get(f"/v1/intents/{record['id']}", headers=AGENT)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], status)
            self.assertIsNone(response.json()["receipt"])

    def test_non_demo_mode_refuses_startup(self):
        with self.assertRaisesRegex(RuntimeError, "only supports local demo mode"):
            create_app(settings=Settings(db_path=":memory:", demo=False))

    def test_importing_the_app_opens_no_database_until_the_app_is_loaded(self):
        root = str(Path(__file__).resolve().parents[1])
        script = ("import os, gateway.app; assert not os.path.exists('data'), 'import created data/'; "
                  "from gateway.app import app; "
                  "print(app.state.store.conn.execute('SELECT COUNT(*) FROM tenants').fetchone()[0])")
        with TemporaryDirectory() as directory:
            env = {**os.environ, "GATEWAY_DB_PATH": "./data/gateway.db", "PYTHONPATH": root}
            env.pop("GATEWAY_COMPANY_CONFIG", None)
            result = subprocess.run([sys.executable, "-c", script], cwd=directory, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "2")
            self.assertTrue((Path(directory) / "data" / "gateway.db").exists())


if __name__ == "__main__":
    main()
