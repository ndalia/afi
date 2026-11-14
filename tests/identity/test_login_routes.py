"""Full browser login, scoped consent, common execution, and revocation with signed fake OIDC tokens."""
import base64
import hashlib
import importlib.util
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.db import Store
from gateway.identity.runtime import (CUSTOMER_COOKIE, LOGIN_COOKIE, OPERATOR_COOKIE,
                                      IdentityRuntime, IdentitySettings, secret_hash)
from gateway.identity.store import SQLIdentityStore, SQLiteGrantStore

AVAILABLE = importlib.util.find_spec("authlib") is not None
if AVAILABLE:
    from cryptography.hazmat.primitives.asymmetric import rsa
    import httpx2
    import jwt
    from gateway.identity.oidc import OIDCClient, OIDCConfig

ISSUER = "https://idp.test"
ORIGIN = "https://afi.test"


@skipUnless(AVAILABLE, "install the identity extra")
class LoginRouteTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key(), as_dict=True)
        cls.jwk.update(kid="test-key", alg="RS256", use="sig")

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Store(str(Path(self.temp.name) / "identity.db"))
        self.addCleanup(self.db.close)
        self.store = SQLIdentityStore(self.db)
        self.grants = SQLiteGrantStore(self.db)
        self.store.put_account(ISSUER, "operator-sub", "operator", "maison_demo", permissions=["viewer", "reviewer", "policy_editor"])
        self.store.put_account(ISSUER, "customer-sub", "customer", "maison_demo", customer_id="cus_alice")
        self.store.put_account(ISSUER, "other-sub", "customer", "other_demo", customer_id="cus_bob")
        self.store.put_client("maison_demo", "my-agent", "My assistant", ["products.search", "orders.track", "returns.create"])
        settings = IdentitySettings(issuer=ISSUER, client_id="afi-login", public_origin=ORIGIN)
        self.oidc = OIDCClient(settings.oidc_config(), transport=httpx2.MockTransport(self.provider))
        self.runtime = IdentityRuntime(settings, self.oidc, self.store, self.grants)
        self.subject, self.nonce, self.challenge = "operator-sub", "", ""
        self.app = create_app(settings=Settings(db_path=":memory:", log_access=False), identity_runtime=self.runtime)
        self.client = TestClient(self.app, base_url=ORIGIN)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def provider(self, request):
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx2.Response(200, json={"issuer": ISSUER, "authorization_endpoint": ISSUER+"/authorize",
                "token_endpoint": ISSUER+"/token", "jwks_uri": ISSUER+"/jwks", "id_token_signing_alg_values_supported": ["RS256"]})
        if path == "/jwks":
            return httpx2.Response(200, json={"keys": [self.jwk]})
        if path == "/token":
            fields = parse_qs(request.content.decode())
            verifier = fields["code_verifier"][0]
            self.assertEqual(base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(), self.challenge)
            now = int(time.time())
            token = jwt.encode({"iss":ISSUER, "aud":"afi-login", "sub":self.subject, "iat":now, "exp":now+600,
                                "nonce":self.nonce, "tenant_id":"attacker-tenant", "roles":["admin"]},
                               self.key, algorithm="RS256", headers={"kid":"test-key"})
            return httpx2.Response(200, json={"access_token":"provider-token-never-exposed", "token_type":"Bearer", "id_token":token})
        raise AssertionError("Unexpected identity endpoint")

    def login(self, role, subject=None):
        self.subject = subject or ("operator-sub" if role=="operator" else "customer-sub")
        response = self.client.get("/auth/login", params={"role":role}, follow_redirects=False)
        self.assertEqual(response.status_code, 303, response.text)
        fields = parse_qs(urlsplit(response.headers["location"]).query)
        self.nonce, self.challenge = fields["nonce"][0], fields["code_challenge"][0]
        response = self.client.get("/auth/callback", params={"state":fields["state"][0], "code":"test-code"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303, response.text)
        self.assertNotIn("provider-token", response.text)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        return fields

    def customer_headers(self):
        session = self.client.get("/v1/customer-session").json()
        return {"Origin":ORIGIN, "X-CSRF-Token":session["csrf_token"], "Idempotency-Key":"consent-one"}

    def consent(self, **changes):
        return self.client.post("/v1/delegations", headers=self.customer_headers(), json={
            "client_id":"my-agent", "scopes":["orders.track", "returns.create"],
            "allowed_resources":["order:ord_1001"], "expires_in_seconds":3600,
            "consent_version":"afi-v1", "confirmed":True, **changes})

    def test_operator_login_uses_local_membership_cookie_and_csrf_not_provider_roles(self):
        self.login("operator")
        response = self.client.get("/v1/session")
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        session=response.json()
        self.assertEqual(session["tenant_id"],"maison_demo")
        self.assertEqual(session["permissions"],["policy_editor","reviewer","viewer"])
        self.assertNotIn("token", session)
        body={"writes_enabled":False}
        self.assertEqual(self.client.put("/v1/controls/writes",json=body).status_code,403)
        headers={"Origin":ORIGIN,"X-CSRF-Token":session["csrf_token"]}
        self.assertEqual(self.client.put("/v1/controls/writes",json=body,headers=headers).status_code,200)
        self.assertEqual(self.client.post("/auth/logout",headers=headers).status_code,200)
        self.assertEqual(self.client.get("/v1/session").status_code,401)

    def test_callback_is_browser_bound_and_consumed_once(self):
        fields=self.login("operator")
        replay=self.client.get("/auth/callback",params={"state":fields["state"][0],"code":"test-code"})
        self.assertEqual(replay.status_code,401)
        other=TestClient(self.app,base_url=ORIGIN)
        response=self.client.get("/auth/login",params={"role":"operator"},follow_redirects=False)
        state=parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
        self.assertEqual(other.get("/auth/callback",params={"state":state,"code":"test-code"}).status_code,401)

    def test_unprovisioned_identity_gets_no_role_or_session(self):
        self.subject="outsider"
        response=self.client.get("/auth/login",follow_redirects=False)
        fields=parse_qs(urlsplit(response.headers["location"]).query)
        self.nonce,self.challenge=fields["nonce"][0],fields["code_challenge"][0]
        response=self.client.get("/auth/callback",params={"state":fields["state"][0],"code":"test-code"})
        self.assertEqual(response.status_code,403)
        self.assertEqual(self.client.get("/v1/session").status_code,401)

    def test_customer_consent_yields_one_time_scoped_agent_key_and_revocation_blocks_replay(self):
        self.login("customer")
        self.assertEqual(self.client.get("/v1/session").status_code,401)
        clients=self.client.get("/v1/delegation-clients").json()["clients"]
        self.assertEqual([c["client_id"] for c in clients],["my-agent"])
        response=self.consent()
        self.assertEqual(response.status_code,200,response.text)
        grant=response.json()["grant"]
        token=response.json()["agent_token"]
        self.assertTrue(token.startswith("afi_agent_"))
        self.assertIsNone(self.consent().json()["agent_token"])
        self.assertEqual(self.consent(scopes=["products.search"]).status_code,409)
        self.store.put_client("maison_demo","my-agent","My assistant",["orders.track"])
        self.assertEqual(self.consent(scopes=["orders.track"]).status_code,409)
        self.store.put_client("maison_demo","my-agent","My assistant",["orders.track","returns.create"])
        headers={"Authorization":"Bearer "+token,"Idempotency-Key":"read-one"}
        body={"capability":"orders.track","input":{"order_id":"ord_1001"}}
        result=self.client.post("/v1/intents",headers=headers,json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["status"],"succeeded")
        forbidden=self.client.post("/v1/intents",headers={**headers,"Idempotency-Key":"other-order"},
                                   json={"capability":"orders.track","input":{"order_id":"ord_1003"}})
        self.assertEqual(forbidden.status_code,404,forbidden.text)
        with self.db.tx() as conn:
            self.assertNotIn(token,str([tuple(r) for r in conn.execute("SELECT * FROM auth_delegation_tokens").fetchall()]))
        revoked=self.client.delete("/v1/delegations/"+grant["id"],headers=self.customer_headers())
        self.assertEqual(revoked.status_code,200,revoked.text)
        self.assertEqual(self.client.post("/v1/intents",headers=headers,json=body).status_code,403)
        self.assertEqual(self.client.get("/v1/intents/"+result.json()["id"],headers=headers).status_code,403)

    def test_customer_cannot_self_assign_business_or_client_scopes(self):
        self.login("customer")
        response=self.consent(client_id="unregistered")
        self.assertEqual(response.status_code,403)
        response=self.consent(confirmed=False)
        self.assertEqual(response.status_code,422)
        headers=self.customer_headers()
        headers["Origin"]="https://attacker.test"
        self.assertEqual(self.client.post("/v1/delegations",headers=headers,json={}).status_code,422)
        self.assertEqual(self.client.delete("/v1/delegations/not-owned",headers=headers).status_code,403)

    def test_disabled_membership_invalidates_cookie_and_demo_credentials_do_not_fallback(self):
        self.login("operator")
        self.assertEqual(self.client.get("/v1/workspace",headers={"Authorization":"Bearer demo-operator-key"}).status_code,401)
        self.store.disable_account(ISSUER,"operator-sub","operator")
        self.assertEqual(self.client.get("/v1/session").status_code,401)

    def test_new_confirmed_consent_can_replace_an_expired_grant(self):
        self.login("customer")
        first=self.consent(expires_in_seconds=60).json()
        self.runtime.clock=lambda: time.time()+61
        headers=self.customer_headers()
        headers["Idempotency-Key"]="renewed-consent"
        response=self.client.post("/v1/delegations",headers=headers,json={
            "client_id":"my-agent","scopes":["orders.track"],"expires_in_seconds":3600,
            "consent_version":"afi-v1","confirmed":True})
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotEqual(response.json()["grant"]["id"],first["grant"]["id"])
        old=self.client.get("/v1/capabilities",headers={"Authorization":"Bearer "+first["agent_token"]})
        self.assertIn(old.status_code,(401,403))

    def test_public_inspection_requires_operator_and_never_claims_private_connection(self):
        self.assertEqual(self.client.post("/v1/websites/inspect",json={"url":"https://example.com"}).status_code,401)
        self.login("operator")
        session=self.client.get("/v1/session").json()
        response=self.client.post("/v1/websites/inspect",json={"url":"https://127.0.0.1"},headers={
            "Origin":ORIGIN,"X-CSRF-Token":session["csrf_token"]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()["private_access"])
        self.assertFalse(response.json()["write_ready"])
        self.assertIsNotNone(response.json()["error"])
