"""OIDC-consented opaque delegation keys use the configured-origin MCP boundary."""
import importlib.util
from datetime import datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase, skipUnless

from gateway.app import create_app
from gateway.config import Settings
from gateway.db import Store
from gateway.identity.grants import Grant
from gateway.identity.runtime import IdentityRuntime, IdentitySettings, secret_hash
from gateway.identity.store import SQLIdentityStore, SQLiteGrantStore

AVAILABLE=importlib.util.find_spec("mcp") is not None
if AVAILABLE:
    import httpx2
    from mcp import Client
    from mcp.shared.exceptions import MCPError
    from mcp.client.streamable_http import streamable_http_client


@skipUnless(AVAILABLE,"install the mcp extra")
class DelegatedMcpTests(IsolatedAsyncioTestCase):
    async def test_real_delegation_key_uses_current_grant_and_configured_host(self):
        db=Store(":memory:")
        try:
            store=SQLIdentityStore(db)
            grants=SQLiteGrantStore(db)
            store.put_account("https://issuer.test","customer","customer","maison_demo",customer_id="cus_alice")
            store.put_client("maison_demo","assistant","Assistant",["orders.track"])
            now=datetime.now(timezone.utc)
            grant=Grant("grant_mcp","maison_demo","assistant","cus_alice",frozenset({"orders.track"}),
                        now,now+timedelta(hours=1),allowed_resources=frozenset({"order:ord_1001"}))
            grants.put(grant)
            token="afi_agent_test-only-opaque-secret"
            store.put_delegation_token(secret_hash(token),grant.tenant_id,grant.id,int(grant.expires_at.timestamp()))
            runtime=IdentityRuntime(IdentitySettings(issuer="https://issuer.test",client_id="afi-login",public_origin="https://afi.test"),
                                    None,store,grants)
            app=create_app(settings=Settings(db_path=":memory:",mcp_enabled=True,log_access=False),identity_runtime=runtime)
            async with app.router.lifespan_context(app):
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),headers={"Authorization":"Bearer "+token}) as http:
                    async with Client(streamable_http_client("https://afi.test/mcp/",http_client=http)) as client:
                        caps=await client.call_tool("afi_capabilities",{})
                        self.assertFalse(caps.is_error,caps)
                        self.assertEqual([c["id"] for c in caps.structured_content["capabilities"]],["orders.track"])
                        result=await client.call_tool("afi_request",{"request":{"capability":"orders.track","input":{"order_id":"ord_1001"}},
                                                                  "idempotency_key":"delegated-read"})
                        self.assertFalse(result.is_error,result)
                        self.assertEqual(result.structured_content["status"],"succeeded")
                        grants.revoke(grant.tenant_id,grant.id,datetime.now(timezone.utc))
                        with self.assertRaises(MCPError):
                            await client.call_tool("afi_request_status",{"intent_id":result.structured_content["id"]})
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http:
                    response=await http.post("https://afi.test/mcp/",headers={"Authorization":"Bearer demo-agent-key"},json={})
                    self.assertEqual(response.status_code,401)
        finally:
            db.close()
