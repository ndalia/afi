"""Agent/operator authentication against mocked tokens and stored grants."""
from dataclasses import replace
from datetime import timedelta
from unittest import TestCase

from gateway.identity import (AgentAuthenticator, Grant, IdentityError, InMemoryGrantStore, OperatorAuthenticator,
                              OperatorPermission, require_distinct_audiences)
from gateway.identity.demo import DemoIdentity

from .support import AGENT_POLICY, NOW, OPERATOR_AUDIENCE, OPERATOR_POLICY, claims, sign, verifier

GRANT = Grant("grant_1", "maison_demo", "agent_alice", "cus_alice", frozenset({"orders.track", "products.search"}),
              consented_at=NOW - timedelta(days=1), expires_at=NOW + timedelta(days=30))
ROLES = {"gateway-viewer": frozenset({OperatorPermission.VIEWER}),
         "gateway-reviewer": frozenset({OperatorPermission.VIEWER, OperatorPermission.REVIEWER})}


def operator_claims(**overrides):
    return claims(**{"audience": OPERATOR_AUDIENCE, "sub": "op_1", "client_id": "console",
                     "roles": ["gateway-reviewer"], "scope": None, "azp": None, **overrides})


class AgentAuthenticatorTests(TestCase):
    def setUp(self):
        self.grants = InMemoryGrantStore([GRANT])
        self.clock = NOW
        self.agents = AgentAuthenticator(verifier, AGENT_POLICY, self.grants, clock=lambda: self.clock)

    def code(self, fn, *args, **kwargs):
        with self.assertRaises(IdentityError) as caught:
            fn(*args, **kwargs)
        return caught.exception.code

    def test_context_scopes_are_token_scopes_intersected_with_grant(self):
        context = self.agents.authenticate(sign(claims()))
        self.assertEqual((context.role, context.principal_id, context.customer_id, context.grant_id),
                         ("agent", "agent_alice", "cus_alice", "grant_1"))
        self.assertEqual(context.scopes, frozenset({"orders.track"}))
        self.assertEqual(context.permissions, frozenset())

    def test_token_for_ungranted_customer_or_tenant_is_rejected(self):
        self.assertEqual(self.code(self.agents.authenticate, sign(claims(sub="cus_bob"))), "delegation_not_found")
        self.assertEqual(self.code(self.agents.authenticate, sign(claims(tenant_id="other_demo"))), "delegation_not_found")

    def test_revoked_grant_blocks_authentication_with_a_still_valid_token(self):
        token = sign(claims())
        self.grants.revoke("maison_demo", "grant_1", NOW)
        self.assertEqual(self.code(self.agents.authenticate, token), "delegation_revoked")

    def test_recheck_catches_revocation_after_authentication(self):
        context = self.agents.authenticate(sign(claims()))
        self.agents.recheck(context, capability="orders.track")
        self.grants.revoke("maison_demo", "grant_1", NOW)
        self.assertEqual(self.code(self.agents.recheck, context, capability="orders.track"), "delegation_revoked")

    def test_recheck_catches_expiry_scope_narrowing_and_grant_replacement(self):
        context = self.agents.authenticate(sign(claims()))
        self.grants.put(replace(GRANT, scopes=frozenset({"products.search"})))
        self.assertEqual(self.code(self.agents.recheck, context, capability="orders.track"), "scope_required")
        self.grants.put(replace(GRANT, id="grant_2"))
        self.assertEqual(self.code(self.agents.recheck, context), "delegation_revoked")
        self.grants.put(replace(GRANT, expires_at=NOW + timedelta(minutes=5)))
        self.clock = NOW + timedelta(minutes=5)
        self.assertEqual(self.code(self.agents.recheck, context), "delegation_expired")

    def test_recheck_rejects_a_context_whose_token_has_expired(self):
        context = self.agents.authenticate(sign(claims()))
        self.clock = NOW + timedelta(seconds=600 + AGENT_POLICY.leeway_seconds - 1)
        self.agents.recheck(context, capability="orders.track")
        self.clock += timedelta(seconds=1)
        self.assertEqual(self.code(self.agents.recheck, context, capability="orders.track"), "invalid_token")
        self.assertEqual(self.code(self.agents.recheck, replace(context, expires_at=None)), "invalid_token")

    def test_grant_expiring_before_the_token_is_reported_as_delegation_expiry(self):
        self.grants.put(replace(GRANT, expires_at=NOW + timedelta(minutes=2)))
        context = self.agents.authenticate(sign(claims()))
        self.clock = NOW + timedelta(minutes=3)
        self.assertEqual(self.code(self.agents.recheck, context), "delegation_expired")

    def test_recheck_never_widens_beyond_the_token(self):
        context = self.agents.authenticate(sign(claims(scope="orders.track")))
        self.assertEqual(self.code(self.agents.recheck, context, capability="products.search"), "scope_required")

    def test_operator_token_cannot_act_as_agent(self):
        self.assertEqual(self.code(self.agents.authenticate, sign(operator_claims())), "invalid_token")

    def test_pilot_authenticator_has_no_demo_key_fallback(self):
        for key in ("demo-agent-key", "demo-operator-key"):
            self.assertEqual(self.code(self.agents.authenticate, key), "invalid_token")


class OperatorAuthenticatorTests(TestCase):
    def setUp(self):
        self.operators = OperatorAuthenticator(verifier, OPERATOR_POLICY, ROLES, clock=lambda: NOW)

    def test_roles_map_to_explicit_permissions(self):
        context = self.operators.authenticate(sign(operator_claims()))
        self.assertEqual((context.role, context.principal_id, context.customer_id, context.scopes),
                         ("operator", "op_1", None, frozenset()))
        self.assertIs(context.require(OperatorPermission.REVIEWER), context)
        with self.assertRaises(IdentityError) as caught:
            context.require(OperatorPermission.POLICY_EDITOR)
        self.assertEqual((caught.exception.status, caught.exception.code), (403, "permission_required"))

    def test_permission_names_are_the_agreed_set(self):
        self.assertEqual({permission.value for permission in OperatorPermission}, {
            "viewer", "reviewer", "policy_editor", "connector_admin", "knowledge_publisher",
            "policy_publisher", "lab_reader", "lab_previewer", "lab_executor", "trace_exporter",
            "capability_admin", "optimization_reviewer"})

    def test_viewer_cannot_review(self):
        context = self.operators.authenticate(sign(operator_claims(roles=["gateway-viewer"])))
        with self.assertRaises(IdentityError):
            context.require(OperatorPermission.REVIEWER)

    def test_unknown_roles_and_agent_tokens_are_not_operators(self):
        with self.assertRaises(IdentityError) as caught:
            self.operators.authenticate(sign(operator_claims(roles=["customer"])))
        self.assertEqual(caught.exception.code, "operator_required")
        with self.assertRaises(IdentityError) as caught:
            self.operators.authenticate(sign(claims()))
        self.assertEqual(caught.exception.code, "invalid_token")

    def test_agent_and_operator_audiences_must_differ(self):
        require_distinct_audiences(AGENT_POLICY, OPERATOR_POLICY)
        with self.assertRaises(ValueError):
            require_distinct_audiences(AGENT_POLICY, AGENT_POLICY)


class DemoIdentityTests(TestCase):
    def test_demo_identities_are_refused_outside_demo_mode(self):
        with self.assertRaises(RuntimeError):
            DemoIdentity(demo_mode=False)

    def test_demo_keys_map_to_grant_backed_contexts(self):
        demo = DemoIdentity(demo_mode=True)
        agent = demo.authenticate("demo-agent-key")
        operator = demo.authenticate("demo-operator-key")
        self.assertEqual((agent.tenant_id, agent.customer_id, agent.grant_id),
                         ("maison_demo", "cus_alice", "grant_demo_alice"))
        self.assertEqual(operator.permissions, frozenset(OperatorPermission))
        with self.assertRaises(IdentityError) as caught:
            demo.authenticate("guess")
        self.assertEqual(caught.exception.code, "invalid_token")

    def test_demo_grant_revocation_is_enforced(self):
        demo = DemoIdentity(demo_mode=True)
        demo.grants.revoke("maison_demo", "grant_demo_alice", NOW)
        with self.assertRaises(IdentityError) as caught:
            demo.authenticate("demo-agent-key")
        self.assertEqual(caught.exception.code, "delegation_revoked")
