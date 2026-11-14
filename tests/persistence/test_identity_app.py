"""Configured non-demo app uses OIDC sessions, PostgreSQL grants and a separate HTTP provider.

OIDC signature verification is exercised independently in identity/test_oidc and
identity/test_login_routes; these tests seed already-verified session records.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from unittest import skipUnless

import httpx
from fastapi.testclient import TestClient

from tests.persistence.support import PostgresTestCase, requires_postgres
from fake_provider.test_http_provider import ADMIN, free_port, http_profile
from gateway.app import create_app
from gateway.config import Settings
from gateway.identity.runtime import CUSTOMER_COOKIE, OPERATOR_COOKIE, secret_hash
from gateway.identity.store import SQLIdentityStore


@requires_postgres
@skipUnless(importlib.util.find_spec("authlib") is not None, "install the identity extra")
class ConfiguredIdentityAppTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        from gateway.persistence.migrate import migrate
        migrate(self.owner_url)
        self.grant_app_role()
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = f"http://127.0.0.1:{free_port()}"
        process = subprocess.Popen([sys.executable,"-m","gateway.commerce.fake_provider","--port",
            self.base.rsplit(":",1)[1],"--db",self.temp.name+"/provider.db","--tenant-token",
            "maison_demo=tok-maison","--admin-token",ADMIN],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait,10)
        self.addCleanup(process.terminate)
        self.admin = {"Authorization":"Bearer "+ADMIN}
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            try:
                if httpx.get(self.base+"/_admin/returns",headers=self.admin,timeout=.5).status_code==200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.05)
        else:
            self.fail("Independent fixture provider did not start")
        company=Path(self.temp.name)/"company.json"
        company.write_text(json.dumps(http_profile("maison_demo",self.base)))
        identity=Path(self.temp.name)/"identity.json"
        identity.write_text(json.dumps({"issuer":"https://idp.test","client_id":"afi-login","public_origin":"https://afi.test"}))
        credentials=patch.dict(os.environ,{"MAISON_DEMO_OMS_TOKEN":"tok-maison"})
        credentials.start()
        self.addCleanup(credentials.stop)
        self.app=create_app(settings=Settings(demo=False,company_config=str(company),identity_config=str(identity),
            database_url=self.app_url,migration_database_url=self.owner_url,worker_poll_seconds=0,log_access=False))
        self.client=TestClient(self.app,base_url="https://afi.test")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        from psycopg_pool import ConnectionPool
        self.owner_pool=ConnectionPool(self.owner_url,min_size=1,max_size=1)
        self.addCleanup(self.owner_pool.close)
        owner=SQLIdentityStore(self.owner_pool)
        owner.put_account("https://idp.test","operator","operator","maison_demo",permissions=["viewer","reviewer","policy_editor"])
        owner.put_account("https://idp.test","customer","customer","maison_demo",customer_id="cus_alice")
        owner.put_client("maison_demo","assistant","Assistant",["orders.track","returns.create"])
        now=int(time.time())
        for role,sub,cookie in (("operator","operator",OPERATOR_COOKIE),("customer","customer",CUSTOMER_COOKIE)):
            sid="test-session-"+role
            self.app.state.identity.store.create_session(secret_hash(sid),"https://idp.test",sub,role,"csrf-"+role,now,now+3600)
            self.client.cookies.set(cookie,sid,domain="afi.test",path="/")
        self.owner_store=owner

    def consent(self):
        response=self.client.post("/v1/delegations",headers={"Origin":"https://afi.test","X-CSRF-Token":"csrf-customer",
            "Idempotency-Key":"pg-consent"},json={"client_id":"assistant","scopes":["orders.track","returns.create"],
            "allowed_resources":["order:ord_1001"],"expires_in_seconds":3600,"confirmed":True,"consent_version":"afi-v1"})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def test_delegated_request_and_operator_approval_reach_verified_independent_provider(self):
        self.assertEqual(self.client.get("/v1/session",headers={"Authorization":"Bearer demo-operator-key"}).status_code,401)
        consent=self.consent()
        headers={"Authorization":"Bearer "+consent["agent_token"],"Idempotency-Key":"return-one"}
        body={"capability":"returns.create","input":{"order_id":"ord_1001","reason":"Wrong item"}}
        submitted=self.client.post("/v1/intents",headers=headers,json=body)
        self.assertEqual(submitted.status_code,200,submitted.text)
        doc=submitted.json()
        self.assertEqual(doc["status"],"pending_approval")
        decision=self.client.post(f"/v1/intents/{doc['id']}/approval",json={"decision":"approve","plan_hash":doc["approval"]["plan_hash"]},
            headers={"Origin":"https://afi.test","X-CSRF-Token":"csrf-operator"})
        self.assertEqual(decision.status_code,200,decision.text)
        for _ in range(4):
            self.app.state.worker.dispatch_once()
            self.app.state.worker.verify_once()
        final=self.client.get(f"/v1/intents/{doc['id']}",headers=headers)
        self.assertEqual(final.json()["status"],"succeeded",final.text)
        effects=httpx.get(self.base+"/_admin/returns",headers=self.admin).raise_for_status().json()
        self.assertEqual(len(effects),1)
        self.assertEqual(final.json()["receipt"]["resource"]["return_id"],effects[0]["id"])
        self.assertEqual(self.client.post("/v1/intents",headers=headers,json=body).json()["id"],doc["id"])
        revoked=self.client.delete("/v1/delegations/"+consent["grant"]["id"],
            headers={"Origin":"https://afi.test","X-CSRF-Token":"csrf-customer"})
        self.assertEqual(revoked.status_code,200,revoked.text)
        self.assertEqual(self.client.get(f"/v1/intents/{doc['id']}",headers=headers).status_code,403)

    def test_revocation_before_worker_dispatch_produces_no_external_effect(self):
        consent=self.consent()
        headers={"Authorization":"Bearer "+consent["agent_token"],"Idempotency-Key":"pending-return"}
        doc=self.client.post("/v1/intents",headers=headers,json={"capability":"returns.create",
            "input":{"order_id":"ord_1001","reason":"Wrong item"}}).json()
        self.client.post(f"/v1/intents/{doc['id']}/approval",json={"decision":"approve","plan_hash":doc["approval"]["plan_hash"]},
            headers={"Origin":"https://afi.test","X-CSRF-Token":"csrf-operator"}).raise_for_status()
        self.client.delete("/v1/delegations/"+consent["grant"]["id"],
            headers={"Origin":"https://afi.test","X-CSRF-Token":"csrf-customer"}).raise_for_status()
        for _ in range(3):
            self.app.state.worker.dispatch_once()
            self.app.state.worker.verify_once()
        final=self.client.get(f"/v1/intents/{doc['id']}")
        self.assertEqual(final.json()["status"],"denied",final.text)
        self.assertEqual(httpx.get(self.base+"/_admin/returns",headers=self.admin).json(),[])
