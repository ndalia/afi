import json
import unittest
from unittest.mock import patch

from gateway.auth import DEMO_PRINCIPALS
from tests.connections.harness import AGENT, OPERATOR, REVIEWER, VIEWER, LabHarness, readiness


class ConnectionLabTest(unittest.TestCase):
    def setUp(self):
        self.h = LabHarness()
        self.client = self.h.client

    def tearDown(self):
        self.h.close()

    def assertNoSecrets(self, value):
        text = json.dumps(value)
        for secret in self.h.secret_values:
            self.assertNotIn(secret, text)

    def checks(self, run):
        return {c["name"]: c for c in run["check_run"]["results"]}

    # -- connection lifecycle and checks --
    def test_draft_is_tenant_owned_and_redacted(self):
        conn = self.h.create()
        self.assertEqual(conn["state"], "authorization_required")
        self.assertEqual(conn["tenant_id"], "maison_demo")
        self.assertEqual(conn["website"]["id"], self.h.website_id)
        self.assertTrue(conn["website"]["verified"])
        self.assertEqual(conn["environment"], "fixture")
        conn = self.h.authorize(conn)
        self.assertNoSecrets(conn)
        self.assertNotIn("fixture-oms", json.dumps(conn))
        other = DEMO_PRINCIPALS["demo-other-agent-key"]
        with self.assertRaises(Exception) as caught:
            self.h.app.state.connections.get(other, conn["id"])
        self.assertEqual(getattr(caught.exception, "status_code", None), 404)
        self.assertEqual(self.client.get("/v1/connections/" + conn["id"], headers=AGENT).status_code, 403)

    def test_request_cannot_choose_tenant_or_send_a_secret_value(self):
        body = {"website_id": "web_x", "environment": "fixture", "provider": "p", "base_url": "http://127.0.0.1:1",
                "test_resources": {"customer_id": "a", "order_id": "b", "denied_customer_id": "c"},
                "tenant_id": "other_demo"}
        self.assertEqual(self.h.post("/v1/connections", body).status_code, 422)
        conn = self.h.create()
        r = self.h.post(f"/v1/connections/{conn['id']}/authorization",
                        {"secret_ref": "fixture-oms", "secret": "tok", "expected_revision": conn["revision"]})
        self.assertEqual(r.status_code, 422)
        r = self.h.post(f"/v1/connections/{conn['id']}/authorization",
                        {"secret_ref": "not-provisioned", "expected_revision": conn["revision"]})
        self.assertIn(r.status_code, (404, 422))

    def test_viewer_cannot_create_and_stale_revision_is_rejected(self):
        body = {"website_id": "web_x", "environment": "fixture", "provider": "p", "base_url": "http://127.0.0.1:1",
                "test_resources": {"customer_id": "a", "order_id": "b", "denied_customer_id": "c"}}
        self.assertEqual(self.h.post("/v1/connections", body, headers=VIEWER).status_code, 403)
        conn = self.h.authorize(self.h.create())
        r = self.h.post(f"/v1/connections/{conn['id']}/checks", {"expected_revision": conn["revision"] - 1})
        self.assertEqual(r.status_code, 409)

    def test_fixture_environment_requires_loopback(self):
        conn = self.h.authorize(self.h.create(base_url="https://oms.example.com"))
        run = self.h.check(conn)
        self.assertEqual(self.checks(run)["configuration"]["status"], "failed")
        self.assertEqual(run["connection"]["state"], "degraded")
        self.assertEqual(run["check_run"]["observed"]["provider_calls"], 0)

    def test_checks_are_get_only_and_do_not_enable_writes(self):
        conn = self.h.authorize(self.h.create())
        run = self.h.check(conn)
        checks = self.checks(run)
        for name in ("reachability", "authentication", "account_match", "scopes", "schema", "sample_read"):
            self.assertEqual(checks[name]["status"], "passed", checks[name])
        self.assertEqual(set(run["check_run"]["observed"]["methods"]), {"GET"})
        self.assertFalse(run["check_run"]["mutating"])
        self.assertEqual(self.h.provider_returns(), [])
        ready = readiness(run["connection"])
        self.assertEqual(ready["orders.track"]["state"], "needs_mapping")
        self.assertEqual(ready["returns.create"]["state"], "write_disabled")
        self.assertEqual(self.h.publish(run["connection"], "returns.create").status_code, 409)
        self.assertNoSecrets(run)

    def test_check_run_survives_a_concurrent_connection_change(self):
        from unittest import mock
        import gateway.connections.service as service
        conn = self.h.authorize(self.h.create())
        conns = self.h.app.state.connections
        original = service.run_checks

        def bump_then_check(doc, *args):
            with conns.db.tx() as c:
                current = conns.db.connection(c, doc["tenant_id"], doc["id"])
                current["revision"] += 1
                conns.db.save_connection(c, current)
            return original(doc, *args)

        with mock.patch.object(service, "run_checks", bump_then_check):
            r = self.h.post(f"/v1/connections/{conn['id']}/checks", {"expected_revision": conn["revision"]})
        self.assertEqual(r.status_code, 409, r.text)
        run_id = r.json()["detail"]["check_run_id"]
        stored = self.client.get(f"/v1/connections/{conn['id']}/checks/{run_id}", headers=OPERATOR)
        self.assertEqual(stored.status_code, 200, stored.text)
        self.assertEqual(stored.json()["connection_revision"], conn["revision"])
        self.assertIsNone(self.client.get(f"/v1/connections/{conn['id']}", headers=OPERATOR).json()["last_check"])

    def test_missing_credential_and_rejected_credential(self):
        conn = self.h.create()
        run = self.h.check(conn)
        self.assertEqual(run["connection"]["state"], "authorization_required")
        conn = self.h.authorize(run["connection"], ref="fixture-revoked")
        run = self.h.check(conn)
        self.assertEqual(self.checks(run)["authentication"]["status"], "failed")
        self.assertEqual(run["connection"]["state"], "authorization_required")
        self.assertTrue(all(r["state"] == "unavailable" for r in run["connection"]["readiness"]))

    def test_missing_write_scope_reports_needs_scope(self):
        conn = self.h.declare_writes(self.h.authorize(self.h.create(), ref="fixture-readonly"))
        run = self.h.check(conn)
        ready = readiness(run["connection"])
        self.assertEqual(ready["returns.create"]["state"], "needs_scope")
        self.assertIn("returns:write", json.dumps(ready["returns.create"]))
        self.assertEqual(ready["orders.track"]["state"], "needs_mapping")

    def test_wrong_account_degrades_and_published_capability_fails_closed(self):
        conn = self.h.ready_connection(("orders.track",))
        caps = self.client.get("/v1/capabilities", headers=AGENT).json()
        self.assertIn("orders.track", json.dumps(caps))
        conn = self.h.authorize(conn, ref="fixture-other-account")
        run = self.h.check(conn)
        self.assertEqual(self.checks(run)["account_match"]["status"], "failed")
        self.assertEqual(run["connection"]["state"], "degraded")
        r = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "wrong-acct-1"},
                             json={"capability": "orders.track", "input": {"order_id": "ord_1001"}})
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (403, "capability_not_enabled"), r.text)

    def test_cross_customer_sample_is_denied(self):
        run = self.h.check(self.h.authorize(self.h.create()))
        self.assertIn("denied", json.dumps(self.checks(run)["sample_read"]).lower())

    def test_unsupported_verifier_keeps_writes_disabled(self):
        conn = self.h.authorize(self.h.create())
        r = self.client.patch(f"/v1/connections/{conn['id']}", headers=OPERATOR,
                              json={"expected_revision": conn["revision"], "idempotent_writes": True})
        run = self.h.check(r.json())
        self.assertEqual(readiness(run["connection"])["returns.create"]["state"], "write_disabled")

    def test_malformed_provider_output_fails_schema(self):
        conn = self.h.authorize(self.h.create())
        self.h.fault(operation="get_order", mode="malformed")
        run = self.h.check(conn)
        self.assertEqual(run["check_run"]["status"], "failed")
        self.assertNotEqual(run["connection"]["state"], "connected")

    def test_product_only_connection_validates_products_before_publishing(self):
        conn = self.h.authorize(self.h.create(), ref="fixture-products")
        self.h.fault(operation="search_products", mode="malformed")
        bad = self.h.check(conn)
        self.assertEqual(self.checks(bad)["sample_read"]["code"], "invalid_product_schema")
        self.assertNotEqual(readiness(bad["connection"])["products.search"]["state"], "needs_mapping")
        self.assertEqual(self.h.publish(bad["connection"], "products.search").status_code, 409)
        good = self.h.check(bad["connection"])
        self.assertEqual(self.checks(good)["sample_read"]["status"], "passed", self.checks(good)["sample_read"])
        ready = readiness(good["connection"])
        self.assertEqual(ready["products.search"]["state"], "needs_mapping")
        self.assertEqual(ready["orders.track"]["state"], "needs_scope")

    def test_reconfiguration_keeps_one_client_per_connection(self):
        conn = self.h.ready_connection()
        registry = self.h.app.state.registry
        registry.tenant("maison_demo")
        before = [k for k in registry._instances if k[0] == conn["id"]]
        self.assertEqual(len(before), 1)
        current = self.client.get(f"/v1/connections/{conn['id']}", headers=OPERATOR).json()
        changed = self.client.patch(f"/v1/connections/{conn['id']}", headers=OPERATOR,
                                    json={"expected_revision": current["revision"], "timeout_ms": 4000})
        self.assertEqual(changed.status_code, 200, changed.text)
        checked = self.h.check(changed.json())
        for capability in ("orders.track", "returns.create"):
            self.assertEqual(self.h.publish(checked["connection"], capability).status_code, 200)
            checked["connection"] = self.client.get(f"/v1/connections/{conn['id']}", headers=OPERATOR).json()
        registry.tenant("maison_demo")
        after = [k for k in registry._instances if k[0] == conn["id"]]
        self.assertEqual(len(after), 1)
        self.assertNotEqual(after, before)

    # -- lab --
    def test_walkthrough_preview_execute_verify_replay(self):
        conn = self.h.ready_connection()
        read = self.h.lab("read-1", connection_id=conn["id"], mode="read", preset="own_order")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json()["status"], "completed")
        preview = self.h.lab("prev-1", connection_id=conn["id"], mode="preview", preset="eligible_return").json()
        self.assertEqual(preview["status"], "planned", preview)
        self.assertEqual(self.h.provider_returns(), [])
        body = {"connection_id": conn["id"], "mode": "execute", "preview_run_id": preview["id"],
                "plan_hash": preview["plan_hash"]}
        self.assertEqual(self.client.post("/v1/lab/runs", headers={**REVIEWER, "Idempotency-Key": "x"},
                                          json=body).status_code, 403)
        wrong = self.h.lab("exec-wrong", **dict(body, plan_hash="0" * 64))
        self.assertEqual((wrong.status_code, wrong.json()["detail"]["code"]), (409, "plan_hash_mismatch"))
        execute = self.h.lab("exec-1", **body)
        self.assertIn(execute.status_code, (200, 201), execute.text)
        run = execute.json()
        self.assertEqual(run["status"], "verified", run)
        returns = self.h.provider_returns()
        self.assertEqual(len(returns), 1)
        replay = self.h.lab("exec-1", **body).json()
        self.assertEqual(replay["id"], run["id"])
        again = self.h.lab("exec-2", **body).json()
        self.assertEqual(again["intent"]["id"], run["intent"]["id"])
        self.assertEqual(len(self.h.provider_returns()), 1)
        intent = self.client.get("/v1/intents/" + run["intent"]["id"], headers=OPERATOR).json()
        self.assertEqual(intent["status"], "succeeded")
        self.assertEqual(self.h.lab("exec-1", **dict(body, mode="preview")).status_code, 409)
        report = self.client.get(f"/v1/lab/runs/{run['id']}/report", headers=OPERATOR).json()
        self.assertNoSecrets(report)
        conn_report = self.client.get(f"/v1/connections/{conn['id']}/report", headers=OPERATOR).json()
        self.assertNoSecrets(conn_report)

    def test_preview_never_executes_when_approval_is_turned_off_after_the_lab_check(self):
        conn = self.h.ready_connection()
        policy = self.client.get("/v1/policies", headers=OPERATOR).json()
        update = self.client.patch("/v1/policies", headers=OPERATOR,
                                   json={"version": policy["version"], "require_return_approval": False})
        self.assertEqual(update.status_code, 200, update.text)
        stale = {**policy, "require_return_approval": True}
        with patch("gateway.engine.Engine.policy", return_value=stale):  # the lab's check saw approval on
            preview = self.h.lab("race-prev", connection_id=conn["id"], mode="preview",
                                 preset="eligible_return").json()
        self.assertEqual(preview["status"], "planned", preview)
        intent = self.client.get("/v1/intents/" + preview["intent"]["id"], headers=OPERATOR).json()
        self.assertEqual(intent["status"], "pending_approval")
        self.assertEqual(self.h.provider_returns(), [])

    def test_owner_decision_one_operator_may_preview_and_approve_own_execute(self):
        # Owner decision for the lab: one operator holding lab_executor + reviewer may approve their own preview.
        conn = self.h.ready_connection()
        preview = self.h.lab("self-prev", connection_id=conn["id"], mode="preview", preset="eligible_return").json()
        body = {"connection_id": conn["id"], "mode": "execute", "preview_run_id": preview["id"],
                "plan_hash": preview["plan_hash"]}
        for headers in (REVIEWER, VIEWER):
            refused = self.client.post("/v1/lab/runs", headers={**headers, "Idempotency-Key": "self-x"}, json=body)
            self.assertEqual(refused.status_code, 403, refused.text)
        self.assertEqual(self.h.provider_returns(), [])
        run = self.h.lab("self-exec", **body).json()
        self.assertEqual(run["status"], "verified", run)
        self.assertEqual(run["actor_id"], preview["actor_id"])
        self.assertEqual(run["actor_id"], DEMO_PRINCIPALS["demo-operator-key"].principal_id)
        self.assertEqual(len(self.h.provider_returns()), 1)

    def test_preview_is_stale_after_connection_revision_changes(self):
        conn = self.h.ready_connection()
        preview = self.h.lab("prev-s", connection_id=conn["id"], mode="preview", preset="eligible_return").json()
        r = self.client.patch(f"/v1/connections/{conn['id']}", headers=OPERATOR,
                              json={"expected_revision": conn["revision"], "timeout_ms": 4000})
        conn = self.h.check(r.json())["connection"]
        for capability in ("orders.track", "returns.create"):
            conn = self.h.publish(conn, capability).json()
        run = self.h.lab("exec-s", connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                         plan_hash=preview["plan_hash"])
        self.assertEqual((run.status_code, run.json()["detail"]["code"]), (409, "stale_binding_revision"), run.text)
        self.assertEqual(self.h.provider_returns(), [])

    def test_ambiguous_commit_stays_uncertain_or_reconciles_with_one_effect(self):
        conn = self.h.ready_connection()
        preview = self.h.lab("prev-a", connection_id=conn["id"], mode="preview", preset="eligible_return").json()
        self.h.fault(operation="create_return", mode="commit_then_timeout", delay_seconds=0)
        run = self.h.lab("exec-a", connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                         plan_hash=preview["plan_hash"]).json()
        self.assertIn(run["status"], ("verified", "verification_pending"), run)
        self.assertEqual(len(self.h.provider_returns()), 1)

    def test_disconnect_preserves_history_and_unpublishes_runtime(self):
        conn = self.h.ready_connection(("orders.track",))
        r = self.h.post(f"/v1/connections/{conn['id']}/disconnect", {"expected_revision": conn["revision"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["state"], "disconnected")
        events = self.client.get(f"/v1/connections/{conn['id']}/events", headers=OPERATOR).json()
        self.assertGreaterEqual(len(events["events"] if isinstance(events, dict) else events), 4)
        run = self.h.lab("read-d", connection_id=conn["id"], mode="read", preset="own_order")
        self.assertEqual(run.status_code, 409, run.text)
        self.assertEqual(run.json()["detail"]["readiness"]["reason"], "connection_disconnected")


if __name__ == "__main__":
    unittest.main()
