"""Slice A, read → preview → execute → verify, black-box, with effects counted at the provider.

Three processes per test: the storefront API (bot 01's fake provider behind accounts and scopes),
the gateway (``uvicorn gateway.app:app``, SQLite or PostgreSQL 16) and this test, which acts only
through the gateway's HTTP API with demo principals. Effects are the provider's own return rows
(``/_admin/returns``) and per-operation request counts (``/_admin/attempts``); gateway tables are
never consulted. See docs/acceptance-matrix.md, "Slice A".
"""
import unittest
from unittest import TestCase

from e2e.harness import Fleet
from persistence.support import ADMIN_URL, requires_postgres

ORDER, OTHER_CUSTOMERS_ORDER, MISSING_ORDER = "ord_1001", "ord_1003", "ord_9999"
REASON = "too small"


class SliceAEffects:
    postgres_dsn = None

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()

    def gateway(self, credential="tok-maison", **options):
        return self.fleet.start_gateway(self.api.origin, credential, self.postgres_dsn, **options)

    def preview(self, gw, order=ORDER, key=None):
        response = gw.submit("returns.create", {"order_id": order, "reason": REASON}, key=key)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def execute(self, gw, intent):
        response = gw.approve(intent)
        self.assertEqual(response.status_code, 200, response.text)
        return gw.settle(intent)

    def assert_no_effect(self, *, write_attempts=0):
        self.assertEqual(self.api.returns(), [])
        self.assertEqual(self.api.attempts("create_return"), write_attempts)

    # Read, preview, execute, replay ------------------------------------------------------------
    def test_authorized_read_is_served_from_the_provider(self):
        gw = self.gateway()
        response = gw.submit("orders.track", {"order_id": ORDER})
        self.assertEqual((response.status_code, response.json()["status"]), (200, "succeeded"), response.text)
        self.assertEqual(response.json()["receipt"]["provider"], "Fixture Storefront API")
        self.assertGreaterEqual(self.api.attempts("get_order") + self.api.attempts("order_evidence"), 1)
        self.assertNotIn("internal_margin_cents", response.text)
        self.assert_no_effect()

    def test_preview_creates_no_provider_effect(self):
        gw = self.gateway()
        key = "slice-a-preview"
        intent = self.preview(gw, key=key)
        self.assertEqual(intent["status"], "pending_approval", intent)
        self.assertTrue(intent["approval"]["plan_hash"])
        self.assertEqual(self.preview(gw, key=key)["id"], intent["id"])
        self.assert_no_effect()

    def test_approved_execute_creates_exactly_one_effect_and_replays_create_none(self):
        gw = self.gateway()
        key = "slice-a-execute"
        intent = self.preview(gw, key=key)
        done = self.execute(gw, intent)
        self.assertEqual(done["status"], "succeeded", done)
        [record] = self.api.returns()
        self.assertEqual((record["tenant_id"], record["customer_id"], record["order_id"], record["reason"],
                          record["fee_cents"], record["currency"]),
                         ("maison_demo", "cus_alice", ORDER, REASON, 0, "USD"))
        self.assertIn(record["id"], str(done["receipt"]))
        self.assertEqual(self.api.attempts("create_return"), 1)

        replayed_approval = gw.approve(intent)
        self.assertEqual(replayed_approval.json()["status"], "succeeded", replayed_approval.text)
        self.assertEqual(self.preview(gw, key=key)["id"], intent["id"])
        second = self.preview(gw)  # same order, new key: a second return must not be planned
        self.assertNotEqual(second["status"], "succeeded", second)
        if second["status"] == "pending_approval":
            self.assertNotEqual(self.execute(gw, second)["status"], "succeeded")
        self.assertEqual([r["id"] for r in self.api.returns()], [record["id"]])
        self.assertEqual(self.api.attempts("create_return"), 1)

    # Credentials, accounts, scopes ----------------------------------------------------------------
    def assert_safe_credential_failure(self, credential):
        gw = self.gateway(credential)
        for capability, inputs in (("orders.track", {"order_id": ORDER}),
                                   ("returns.create", {"order_id": ORDER, "reason": REASON})):
            with self.subTest(capability=capability):
                response = gw.submit(capability, inputs)
                self.assertEqual(response.status_code, 503, response.text)
                self.assertEqual(response.json()["detail"]["code"], "connector_unavailable")
                self.assertNotIn(credential, response.text)
        workspace = gw.workspace()
        self.assertEqual(workspace.status_code, 200, workspace.text)
        self.assertNotIn(credential, workspace.text)
        self.assertNotIn(credential, gw.log())
        self.assert_no_effect()

    def test_wrong_credential_fails_safely_without_echo_or_effect(self):
        self.assert_safe_credential_failure("tok-not-issued-by-this-provider")

    def test_expired_credential_fails_safely_without_echo_or_effect(self):
        self.assert_safe_credential_failure("tok-maison-expired")

    def test_missing_read_scope_serves_nothing(self):
        self.assert_safe_credential_failure("tok-maison-noorders")

    def test_another_store_account_reads_nothing_and_writes_nothing(self):
        gw = self.gateway("tok-other-store")
        track = gw.submit("orders.track", {"order_id": ORDER})
        missing = gw.submit("orders.track", {"order_id": MISSING_ORDER})
        self.assertEqual(track.json()["status"], "denied", track.text)
        self.assertEqual(track.json()["error"], missing.json()["error"])
        self.assertNotEqual(self.preview(gw)["status"], "pending_approval")
        self.assert_no_effect()

    def test_missing_write_scope_reads_but_the_write_is_rejected_once_without_effect(self):
        gw = self.gateway("tok-maison-readonly")
        self.assertEqual(gw.submit("orders.track", {"order_id": ORDER}).json()["status"], "succeeded")
        done = self.execute(gw, self.preview(gw))
        self.assertEqual(done["status"], "failed", done)
        self.assert_no_effect(write_attempts=1)

    # Customer authority -------------------------------------------------------------------------
    def test_another_customers_order_is_withheld_like_a_missing_one(self):
        gw = self.gateway()
        forbidden = gw.submit("orders.track", {"order_id": OTHER_CUSTOMERS_ORDER})
        missing = gw.submit("orders.track", {"order_id": MISSING_ORDER})
        self.assertEqual(forbidden.json()["status"], "denied", forbidden.text)
        self.assertEqual(forbidden.json()["error"], missing.json()["error"])
        self.assertNotIn("cus_bob", forbidden.text)
        self.assertEqual(self.preview(gw, OTHER_CUSTOMERS_ORDER)["status"], "denied")
        self.assert_no_effect()

    def test_provider_returning_another_customers_order_is_not_shown(self):
        gw = self.gateway()
        self.api.fault("get_order", "foreign_record", times=5)
        self.api.fault("order_evidence", "foreign_record", times=5)
        response = gw.submit("orders.track", {"order_id": OTHER_CUSTOMERS_ORDER})
        self.assertNotEqual(response.json().get("status"), "succeeded", response.text)
        self.assertNotIn("cus_bob", response.text)
        self.assert_no_effect()

    # Provider faults ------------------------------------------------------------------------------
    def test_malformed_read_output_is_not_shown_as_a_result(self):
        gw = self.gateway()
        self.api.fault("get_order", "malformed", times=5)
        self.api.fault("order_evidence", "malformed", times=5)
        response = gw.submit("orders.track", {"order_id": ORDER})
        self.assertNotEqual(response.json().get("status"), "succeeded", response.text)
        self.assertNotIn("unexpected", response.text)
        self.assert_no_effect()

    def test_malformed_write_output_stays_unresolved_and_is_never_resent(self):
        gw = self.gateway()
        intent = self.preview(gw)
        self.api.fault("create_return", "malformed")
        done = self.execute(gw, intent)
        self.assertEqual(done["status"], "verification_pending", done)
        reconciled = gw.reconcile(intent)
        self.assertEqual(reconciled.json()["status"], "verification_pending", reconciled.text)
        self.assertEqual(self.api.returns(), [])
        self.assertEqual(self.api.attempts("create_return"), 1)
        self.assertGreaterEqual(self.api.attempts("find_return"), 1)

    def test_throttled_read_fails_safely(self):
        gw = self.gateway()
        self.api.throttle("get_order", times=5)
        self.api.throttle("order_evidence", times=5)
        response = gw.submit("orders.track", {"order_id": ORDER})
        self.assertNotEqual(response.json().get("status") if response.status_code == 200 else None,
                            "succeeded", response.text)
        self.assert_no_effect()

    def test_throttled_write_is_rejected_once_and_not_retried(self):
        gw = self.gateway()
        intent = self.preview(gw)
        self.api.throttle("create_return", times=1, retry_after=30)
        done = self.execute(gw, intent)
        self.assertEqual(done["status"], "failed", done)
        self.assert_no_effect(write_attempts=1)

    @unittest.expectedFailure
    def test_throttled_write_reports_provider_throttled(self):
        """F-06: a 429 is reported as ``provider_conflict``. docs/website-integrations.md §7 names
        ``provider_throttled``. The mapping is in gateway/engine.py (bot 02's slot)."""
        gw = self.gateway()
        intent = self.preview(gw)
        self.api.throttle("create_return", times=1)
        self.assertEqual(self.execute(gw, intent)["error"]["code"], "provider_throttled")

    @unittest.expectedFailure
    def test_missing_write_scope_reports_insufficient_scope(self):
        """F-07: a 403 ``insufficient_scope`` is reported as ``provider_conflict``; credential
        failures on reads are all ``connector_unavailable``. §7 names ``insufficient_scope``."""
        gw = self.gateway("tok-maison-readonly")
        self.assertEqual(self.execute(gw, self.preview(gw))["error"]["code"], "insufficient_scope")

    def test_committed_write_with_lost_response_is_reconciled_after_restart_without_a_second_effect(self):
        gw = self.gateway()
        intent = self.preview(gw)
        self.api.fault("create_return", "commit_then_timeout", delay_seconds=1.0)
        pending = self.execute(gw, intent)
        [record] = self.api.returns()
        if pending["status"] != "succeeded":  # the PostgreSQL worker may already have verified it
            self.assertEqual(pending["status"], "verification_pending", pending)
            self.assertEqual(pending["error"]["code"], "provider_outcome_unknown")
            self.assertEqual(gw.approve(intent).json()["status"], "verification_pending")
            gw.stop()
            gw = self.gateway()
            self.assertEqual(gw.reconcile(intent).json()["status"], "succeeded")
        done = gw.get(intent).json()
        self.assertEqual(done["status"], "succeeded", done)
        self.assertIn(record["id"], str(done["receipt"]))
        self.assertEqual([r["id"] for r in self.api.returns()], [record["id"]])
        self.assertEqual(self.api.attempts("create_return"), 1)


class SliceAEffectsSQLiteTests(SliceAEffects, TestCase):
    """Gateway on SQLite: writes are sent inline by the approval request."""


@requires_postgres
class SliceAEffectsPostgresTests(SliceAEffects, TestCase):
    """Gateway on a fresh PostgreSQL database: the background outbox worker sends every write."""
    postgres_dsn = ADMIN_URL

    def test_without_a_grant_row_the_worker_refuses_the_write_and_nothing_reaches_the_provider(self):
        """F-05: on PostgreSQL a sandbox tenant gets no demo grant rows, so the demo agent's approved
        write is denied as ``delegation_revoked``. Fail-closed, but Slice A cannot write on PostgreSQL
        with demo principals until an owner decides how fixture-mode grants are provisioned."""
        gw = self.gateway(seed_demo_grant=False)
        done = self.execute(gw, self.preview(gw))
        self.assertEqual((done["status"], done["error"]["code"]), ("denied", "delegation_revoked"), done)
        self.assert_no_effect()
