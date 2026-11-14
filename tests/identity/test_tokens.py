"""Claim validation for mocked, locally signed tokens."""
from dataclasses import replace
from unittest import TestCase

from gateway.identity import IdentityError, TokenPolicy, verify_bearer

from .support import AGENT_POLICY, NOW, OPERATOR_AUDIENCE, claims, sign, verifier


class TokenValidationTests(TestCase):
    def assert_rejected(self, token, reason, policy=AGENT_POLICY):
        with self.assertRaises(IdentityError) as caught:
            verify_bearer(token, verifier, policy, now=NOW)
        self.assertEqual((caught.exception.status, caught.exception.code), (401, "invalid_token"))
        self.assertEqual(caught.exception.reason, reason)
        if token:
            self.assertNotIn(token, str(caught.exception))
        return caught.exception

    def test_valid_token_yields_tenant_client_customer_and_scopes(self):
        verified = verify_bearer(sign(claims()), verifier, AGENT_POLICY, now=NOW)
        self.assertEqual((verified.tenant_id, verified.client_id, verified.subject),
                         ("maison_demo", "agent_alice", "cus_alice"))
        self.assertEqual(verified.scopes, frozenset({"orders.track", "returns.create"}))

    def test_wrong_signature_is_rejected_without_echoing_library_details(self):
        error = self.assert_rejected(sign(claims(), key=b"attacker-key"), "signature")
        self.assertIsNone(error.__cause__)

    def test_disallowed_algorithm_is_rejected(self):
        self.assert_rejected(sign(claims(), alg="none"), "signature")

    def test_malformed_token_is_rejected(self):
        self.assert_rejected("not-a-jwt", "signature")
        self.assert_rejected("", "missing_token")

    def test_wrong_issuer_is_rejected(self):
        self.assert_rejected(sign(claims(iss="https://evil.example.test/")), "issuer")

    def test_wrong_or_missing_audience_is_rejected(self):
        self.assert_rejected(sign(claims(aud="https://other.example.test")), "audience")
        self.assert_rejected(sign(claims(aud=None)), "audience")

    def test_audience_list_must_contain_the_gateway(self):
        token = sign(claims(aud=["https://other.example.test", AGENT_POLICY.audience]))
        self.assertEqual(verify_bearer(token, verifier, AGENT_POLICY, now=NOW).subject, "cus_alice")

    def test_operator_token_is_not_an_agent_token(self):
        self.assert_rejected(sign(claims(audience=OPERATOR_AUDIENCE)), "audience")

    def test_expired_token_is_rejected_after_leeway(self):
        instant = int(NOW.timestamp())
        self.assert_rejected(sign(claims(exp=instant - AGENT_POLICY.leeway_seconds)), "expired")
        inside_leeway = sign(claims(exp=instant - AGENT_POLICY.leeway_seconds + 1))
        verify_bearer(inside_leeway, verifier, AGENT_POLICY, now=NOW)

    def test_not_yet_valid_token_is_rejected(self):
        instant = int(NOW.timestamp())
        self.assert_rejected(sign(claims(nbf=instant + 120)), "not_yet_valid")
        self.assert_rejected(sign(claims(iat=instant + 120, exp=instant + 600)), "issued_in_future")

    def test_lifetime_and_timestamp_types_are_enforced(self):
        instant = int(NOW.timestamp())
        self.assert_rejected(sign(claims(iat=instant - 60, exp=instant + 86_400)), "lifetime_too_long")
        self.assert_rejected(sign(claims(exp=None)), "invalid_exp")
        self.assert_rejected(sign(claims(exp=str(instant + 600))), "invalid_exp")
        self.assert_rejected(sign(claims(exp=True)), "invalid_exp")

    def test_subject_tenant_and_client_are_required(self):
        self.assert_rejected(sign(claims(sub=None)), "missing_sub")
        self.assert_rejected(sign(claims(tenant_id=" ")), "missing_tenant_id")
        self.assert_rejected(sign(claims(azp=None)), "missing_azp")

    def test_scope_claim_accepts_space_delimited_or_list_only(self):
        token = sign(claims(scope=["orders.track"]))
        self.assertEqual(verify_bearer(token, verifier, AGENT_POLICY, now=NOW).scopes, frozenset({"orders.track"}))
        self.assert_rejected(sign(claims(scope={"orders.track": True})), "invalid_scope")

    def test_policy_rejects_unsafe_configuration(self):
        with self.assertRaises(ValueError):
            TokenPolicy(issuer="", audience="aud", tenant_claim="tenant_id")
        with self.assertRaises(ValueError):
            replace(AGENT_POLICY, leeway_seconds=3600)
