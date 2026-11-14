"""Stored consent governs execution independently of the submitting access token."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings
from gateway.engine import Engine
from gateway.identity import AgentContext, Grant, InMemoryGrantStore
from gateway.models import ApprovalRequest, IntentRequest


class EngineDelegationTests(TestCase):
    def setUp(self):
        app = create_app(settings=Settings(db_path=":memory:", log_access=False))
        self.addCleanup(app.state.store.close)
        now = datetime.now(timezone.utc)
        self.grant = Grant("consent_external", "maison_demo", "external_client", "cus_alice",
                           frozenset({"products.search", "orders.track", "returns.create"}),
                           now - timedelta(minutes=1), now + timedelta(hours=1))
        self.grants = InMemoryGrantStore([self.grant])
        self.actor = AgentContext(self.grant.tenant_id, self.grant.client_id, self.grant.customer_id,
                                  self.grant.id, self.grant.scopes, now + timedelta(seconds=30))
        self.operator = DEMO_PRINCIPALS["demo-operator-key"]
        self.engine = Engine(app.state.engine.store, app.state.settings, app.state.engine.registry,
                             grant_store=self.grants)

    def submit(self, capability="orders.track", order_id="ord_1001", key=None, actor=None):
        inputs = {"order_id": order_id}
        if capability == "returns.create":
            inputs["reason"] = "Wrong item"
        return self.engine.create(actor or self.actor, IntentRequest(capability=capability, input=inputs),
                                  key or str(uuid4()))

    def approve(self, intent):
        return self.engine.approve(self.operator, intent["id"], ApprovalRequest(
            decision="approve", plan_hash=intent["approval"]["plan_hash"]))

    def expect_http(self, status, action):
        with self.assertRaises(HTTPException) as caught:
            action()
        self.assertEqual(caught.exception.status_code, status)
        return caught.exception.detail["code"]

    def test_non_demo_client_can_plan_and_execute_under_its_stored_consent(self):
        intent = self.submit("returns.create")
        self.assertEqual(intent["status"], "pending_approval")
        # The operator executes on the recorded consent; the original token need not remain live.
        self.actor = replace(self.actor, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        result = self.approve(intent)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["receipt"]["verification"], "verified")

    def test_revocation_blocks_cached_read_replay_and_saved_result(self):
        key = "original-read"
        intent = self.submit(key=key)
        self.grants.revoke(self.grant.tenant_id, self.grant.id, datetime.now(timezone.utc))
        for action in (lambda: self.submit(), lambda: self.submit(key=key),
                       lambda: self.engine.get(self.actor, intent["id"])):
            self.assertEqual(self.expect_http(403, action), "delegation_revoked")
        self.assertEqual(self.engine.metrics(self.operator)["total_intents"], 1)

    def test_expired_or_restricted_consent_blocks_approval(self):
        for change in ({"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
                       {"revoked_at": datetime.now(timezone.utc)},
                       {"scopes": frozenset({"orders.track"})},
                       {"allowed_resources": frozenset({"order:ord_1002"})}):
            with self.subTest(change=change):
                self.grants.put(self.grant)
                intent = self.submit("returns.create")
                self.grants.put(replace(self.grant, **change))
                result = self.approve(intent)
                self.assertEqual(result["status"], "denied")
                self.assertEqual(result["error"]["code"], "delegation_revoked")
        self.assertEqual(self.engine.metrics(self.operator)["connector_writes"], 0)

    def test_resource_allowlist_applies_before_provider_read_and_cache(self):
        intent = self.submit()
        self.grants.put(replace(self.grant, allowed_resources=frozenset({"order:ord_1002"})))
        reader = self.engine.registry.tenant(self.grant.tenant_id).reader("orders.track")
        with patch.object(reader, "order_evidence", side_effect=AssertionError("must reject before provider")):
            self.expect_http(404, lambda: self.submit())
            self.expect_http(404, lambda: self.engine.get(self.actor, intent["id"]))

    def test_grant_binding_cannot_change_tenant_client_or_customer(self):
        for field, value in (("tenant_id", "other_demo"), ("client_id", "other_client"),
                             ("customer_id", "cus_bob"), ("grant_id", "other_consent")):
            with self.subTest(field=field):
                self.expect_http(403, lambda: self.submit(actor=replace(self.actor, **{field: value})))
        self.assertEqual(self.engine.metrics(self.operator)["total_intents"], 0)

    def test_replacement_consent_cannot_reauthorize_an_old_plan_or_receipt(self):
        intent = self.submit("returns.create")
        read = self.submit(key="saved-read")
        replacement = replace(self.grant, id="new_consent")
        self.grants.put(replacement)
        new_actor = replace(self.actor, grant_id=replacement.id)
        self.expect_http(404, lambda: self.engine.get(new_actor, read["id"]))
        self.expect_http(404, lambda: self.submit(key="saved-read", actor=new_actor))
        self.assertEqual(self.approve(intent)["status"], "denied")
        self.assertEqual(self.engine.metrics(self.operator)["connector_writes"], 0)

    def test_revocation_between_approval_and_inline_dispatch_aborts_before_write(self):
        intent = self.submit("returns.create")
        execute = self.engine._execute
        def revoke_then_execute(*args):
            self.grants.revoke(self.grant.tenant_id, self.grant.id, datetime.now(timezone.utc))
            return execute(*args)
        with patch.object(self.engine, "_execute", side_effect=revoke_then_execute):
            result = self.approve(intent)
        self.assertEqual(result["status"], "denied")
        self.assertEqual(result["error"]["code"], "delegation_revoked")
        with self.engine.store.tx() as conn:
            operation = conn.intent_operation(self.grant.tenant_id, intent["id"])
            self.assertEqual(conn.operation_state(self.grant.tenant_id, intent["id"])[0], "aborted")
        self.assertIsNotNone(operation)

    def test_worker_facts_recheck_consent_even_without_provider_reads(self):
        intent = self.submit("returns.create")
        operation = SimpleNamespace(tenant_id=self.grant.tenant_id, intent_id=intent["id"],
                                    workflow_version="v1", connector_version="v1", lease_expires_at=None)
        now = datetime.now(timezone.utc)
        self.assertTrue(self.engine.facts(operation, now, read_provider=False).grant_active)
        self.grants.revoke(self.grant.tenant_id, self.grant.id, now)
        facts = self.engine.facts(operation, now, read_provider=False)
        self.assertFalse(facts.grant_active)
        self.assertEqual(facts.grant_scopes, frozenset())
