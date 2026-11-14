"""A local fake issuer serves real RSA-signed ID tokens; no external identity calls."""
from dataclasses import replace
import importlib.util
import unittest
import hashlib
import base64
import time
from unittest import IsolatedAsyncioTestCase, TestCase
from urllib.parse import parse_qs, urlsplit

if importlib.util.find_spec("authlib") is None:
    raise unittest.SkipTest("install the identity extra for OIDC verification")

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx2 as httpx
import jwt

from gateway.identity.errors import IdentityError
from gateway.identity.oidc import OIDCClient, OIDCConfig


ISSUER = "https://issuer.example.test"
NONCE = "login-nonce-do-not-reuse"
VERIFIER = "v" * 64


class OIDCConfigTests(TestCase):
    def test_production_urls_require_https_and_no_embedded_credentials(self):
        for value in ("http://issuer.example.test", "https://user:secret@issuer.example.test",
                      "https://issuer.example.test/#fragment"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                OIDCConfig(value, "client", "https://gateway.example.test/callback")
        with self.assertRaises(ValueError):
            OIDCConfig(ISSUER, "client", "http://localhost/callback")

    def test_http_exception_is_explicit_and_loopback_only(self):
        OIDCConfig("http://127.0.0.1:9000", "client", "http://localhost/callback", local_test_mode=True)
        with self.assertRaises(ValueError):
            OIDCConfig("http://issuer.example.test", "client", "http://localhost/callback", local_test_mode=True)


class OIDCFlowTests(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key(), as_dict=True)
        cls.jwk.update(kid="issuer-key", alg="RS256", use="sig")

    def setUp(self):
        self.config = OIDCConfig(ISSUER, "gateway-login", "https://gateway.example.test/callback",
                                 client_secret="test-only-client-secret", required_role="operator")
        now = int(time.time())
        self.claims = {"iss": ISSUER, "aud": "gateway-login", "sub": "person-123", "iat": now,
                       "exp": now + 600, "nonce": NONCE, "email": "person@example.test",
                       "email_verified": True, "roles": ["operator"], "tenant_id": "untrusted-tenant"}
        self.metadata = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize",
                         "token_endpoint": ISSUER + "/token", "jwks_uri": ISSUER + "/jwks",
                         "id_token_signing_alg_values_supported": ["RS256"]}
        self.token = None
        self.token_response = None
        self.requests = []
        self.client = OIDCClient(self.config, transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        self.requests.append(request)
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.metadata)
        if request.url.path == "/token":
            body = parse_qs(request.content.decode())
            self.assertEqual(body["code"], ["test-code"])
            self.assertEqual(body["code_verifier"], [VERIFIER])
            self.assertEqual(body["redirect_uri"], [self.config.redirect_uri])
            self.assertEqual(body["grant_type"], ["authorization_code"])
            if self.token_response is not None:
                return httpx.Response(200, json=self.token_response)
            token = self.token or jwt.encode(self.claims, self.key, algorithm="RS256", headers={"kid": "issuer-key"})
            return httpx.Response(200, json={"access_token": "unused-provider-token", "token_type": "Bearer",
                                           "id_token": token})
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [self.jwk]})
        raise AssertionError("Unexpected provider destination")

    async def test_authorization_url_uses_configured_endpoint_nonce_state_and_s256(self):
        url = await self.client.begin("one-use-state", NONCE, VERIFIER)
        parsed = urlsplit(url)
        self.assertEqual(parsed.scheme + "://" + parsed.netloc + parsed.path, ISSUER + "/authorize")
        query = parse_qs(parsed.query)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(query["state"], ["one-use-state"])
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["nonce"], [NONCE])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["code_challenge"], [challenge])
        self.assertNotIn("client_secret", query)

    async def test_exchange_verifies_signature_and_returns_only_safe_identity_fields(self):
        identity = await self.client.complete("test-code", VERIFIER, NONCE)
        self.assertEqual(identity.subject, "person-123")
        self.assertEqual(identity.issuer, ISSUER)
        self.assertTrue(identity.email_verified)
        self.assertFalse(hasattr(identity, "tenant_id"))
        self.assertNotIn("test-only-client-secret", repr(self.config))

    async def test_invalid_claims_never_authenticate(self):
        now = int(time.time())
        for updates in ({"iss": "https://attacker.example.test"}, {"aud": "agent-api"},
                        {"nonce": "different"}, {"exp": now - 60}, {"iat": now + 60},
                        {"exp": now + 7200}, {"roles": ["customer"]}, {"sub": ""},
                        {"aud": ["gateway-login", "other-client"]},
                        {"azp": "other-client"}, {"iat": str(now)}, {"exp": True}):
            with self.subTest(updates=updates):
                saved = self.claims
                self.claims = {**saved, **updates}
                with self.assertRaises(IdentityError):
                    await self.client.complete("test-code", VERIFIER, NONCE)
                self.claims = saved

    async def test_invalid_signatures_and_algorithms_never_authenticate(self):
        for token in (jwt.encode(self.claims, self.other_key, algorithm="RS256", headers={"kid": "issuer-key"}),
                      jwt.encode(self.claims, "test-only-hmac-key-at-least-32-bytes", algorithm="HS256", headers={"kid": "issuer-key"}),
                      jwt.encode(self.claims, None, algorithm="none", headers={"kid": "issuer-key"})):
            self.token = token
            with self.subTest(token_header=jwt.get_unverified_header(token)), self.assertRaises(IdentityError):
                await self.client.complete("test-code", VERIFIER, NONCE)

    async def test_discovery_cannot_switch_issuer_or_inject_insecure_destinations(self):
        for updates in ({"issuer": "https://other.example.test"}, {"token_endpoint": "http://provider.test/token"},
                        {"jwks_uri": "https://user:password@issuer.example.test/jwks"},
                        {"token_endpoint": None}, {"id_token_signing_alg_values_supported": None}):
            with self.subTest(updates=updates):
                saved = self.metadata
                self.metadata = {**saved, **updates}
                with self.assertRaises(IdentityError):
                    await self.client.complete("test-code", VERIFIER, NONCE)
                self.metadata = saved

    async def test_provider_errors_and_missing_id_tokens_are_safe_failures(self):
        for response in ({"error": "invalid_grant", "error_description": "provider-secret"},
                         {"access_token": "provider-secret", "token_type": "Bearer"}):
            with self.subTest(response=response):
                self.token_response = response
                with self.assertRaises(IdentityError) as failure:
                    await self.client.complete("test-code", VERIFIER, NONCE)
                self.assertNotIn("provider-secret", str(failure.exception))

    async def test_unverified_email_is_not_promoted_by_truthy_string(self):
        self.claims["email_verified"] = "true"
        identity = await self.client.complete("test-code", VERIFIER, NONCE)
        self.assertFalse(identity.email_verified)

    async def test_required_role_is_optional_for_customer_login(self):
        self.client.config = replace(self.config, required_role=None)
        self.claims.pop("roles")
        identity = await self.client.complete("test-code", VERIFIER, NONCE)
        self.assertEqual(identity.subject, "person-123")
