"""Grant lifecycle and revalidation without an HTTP request."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from gateway.identity import Grant, IdentityError, InMemoryGrantStore, check_grant, revalidate

from .support import NOW

GRANT = Grant("grant_1", "maison_demo", "agent_alice", "cus_alice", frozenset({"orders.track", "returns.create"}),
              consented_at=NOW - timedelta(days=1), expires_at=NOW + timedelta(days=30))
SCOPE = {"tenant_id": "maison_demo", "client_id": "agent_alice", "customer_id": "cus_alice"}


class GrantTests(TestCase):
    def assert_denied(self, grant, code, status=403, **kwargs):
        with self.assertRaises(IdentityError) as caught:
            check_grant(grant, **{**SCOPE, "now": NOW, **kwargs})
        self.assertEqual((caught.exception.status, caught.exception.code), (status, code))

    def test_active_grant_authorizes_granted_capability(self):
        self.assertIs(check_grant(GRANT, **SCOPE, now=NOW, capability="returns.create"), GRANT)

    def test_missing_scope_is_rejected(self):
        self.assert_denied(GRANT, "scope_required", capability="products.search")

    def test_cross_tenant_client_or_customer_ids_never_match(self):
        for field, value in (("tenant_id", "other_demo"), ("client_id", "agent_bob"), ("customer_id", "cus_bob")):
            with self.subTest(field=field):
                self.assert_denied(GRANT, "delegation_not_found", **{field: value})
        self.assert_denied(None, "delegation_not_found")

    def test_revoked_expired_and_future_grants_are_rejected(self):
        self.assert_denied(replace(GRANT, revoked_at=NOW), "delegation_revoked")
        self.assert_denied(replace(GRANT, expires_at=NOW), "delegation_expired")
        self.assert_denied(replace(GRANT, consented_at=NOW + timedelta(seconds=1),
                                   expires_at=NOW + timedelta(days=1)), "delegation_not_active")
        future_revocation = replace(GRANT, revoked_at=NOW + timedelta(hours=1))
        self.assertIs(check_grant(future_revocation, **SCOPE, now=NOW), future_revocation)

    def test_resource_allow_list_hides_other_resources(self):
        narrowed = replace(GRANT, allowed_resources=frozenset({"order:ord_1001"}))
        check_grant(narrowed, **SCOPE, now=NOW, resource="order:ord_1001")
        self.assert_denied(narrowed, "not_found", status=404, resource="order:ord_1002")

    def test_grant_invariants(self):
        with self.assertRaises(ValueError):
            replace(GRANT, expires_at=GRANT.consented_at)
        with self.assertRaises(ValueError):
            replace(GRANT, consented_at=datetime(2026, 1, 1))
        with self.assertRaises(TypeError):
            replace(GRANT, scopes={"orders.track"})

    def test_revalidate_works_from_a_stored_grant_id(self):
        store = InMemoryGrantStore([GRANT])
        allowed = revalidate(store, "maison_demo", "grant_1", "returns.create", NOW)
        self.assertEqual((allowed.allowed, allowed.code), (True, "allowed"))
        self.assertEqual(revalidate(store, "other_demo", "grant_1", "returns.create", NOW).code, "delegation_not_found")
        self.assertEqual(revalidate(store, "maison_demo", "grant_1", "products.search", NOW).code, "scope_required")

    def test_revocation_between_plan_and_execution_blocks_the_worker(self):
        store = InMemoryGrantStore([GRANT])
        planned = revalidate(store, "maison_demo", "grant_1", "returns.create", NOW)
        store.revoke("maison_demo", "grant_1", NOW + timedelta(minutes=1))
        executing = revalidate(store, "maison_demo", "grant_1", "returns.create", NOW + timedelta(minutes=2))
        self.assertTrue(planned.allowed)
        self.assertEqual((executing.allowed, executing.code), (False, "delegation_revoked"))

    def test_revocation_is_tenant_scoped_and_never_moves_later(self):
        store = InMemoryGrantStore([GRANT])
        self.assertIsNone(store.revoke("other_demo", "grant_1", NOW))
        store.revoke("maison_demo", "grant_1", NOW)
        store.revoke("maison_demo", "grant_1", NOW + timedelta(days=1))
        self.assertEqual(store.get("maison_demo", "grant_1").revoked_at, NOW)
        self.assertIsNone(store.get("other_demo", "grant_1"))
        self.assertEqual(NOW.tzinfo, timezone.utc)
