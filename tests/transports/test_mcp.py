"""Actual SDK client/server messages over ASGI; no hand-written protocol mocks."""
from contextlib import asynccontextmanager
from dataclasses import replace
import importlib.util
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch

import httpx

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings

AVAILABLE = importlib.util.find_spec("mcp") is not None
if AVAILABLE:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

URL = "http://127.0.0.1:8000/mcp/"
AGENT = "demo-agent-key"
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


@skipUnless(AVAILABLE, "Install the mcp extra to test the MCP transport")
class McpTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:", mcp_enabled=True, log_access=False))

    @asynccontextmanager
    async def connect(self, token=AGENT):
        async with self.app.router.lifespan_context(self.app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app),
                                         headers={"Authorization": f"Bearer {token}",
                                                  "X-Request-ID": "mcp-correlation"}) as http:
                async with Client(streamable_http_client(URL, http_client=http)) as client:
                    yield client

    async def api(self, path, body=None, method=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as http:
            return await http.request(method or ("GET" if body is None else "POST"), path,
                                      json=body, headers=OPERATOR)

    async def submit(self, client, capability="orders.track", inputs=None, key="request-1", **extras):
        return await client.call_tool("afi_request", {"request": {
            "capability": capability, "input": {"order_id": "ord_1001"} if inputs is None else inputs,
            "constraints": {"max_fee_cents": 0}, **extras}, "idempotency_key": key})

    def data(self, result):
        self.assertFalse(result.is_error, result)
        return result.structured_content

    def error_text(self, result):
        self.assertTrue(result.is_error, result)
        return " ".join(block.text for block in result.content if hasattr(block, "text"))

    async def test_sdk_discovery_and_output_schemas_expose_no_operator_power(self):
        async with self.connect() as client:
            tools = (await client.list_tools()).tools
            self.assertEqual({t.name for t in tools}, {"afi_capabilities", "afi_request", "afi_request_status",
                                                       "afi_agent_request", "afi_agent_status", "afi_agent_continue",
                                                       "afi_agent_cancel", "afi_search_knowledge"})
            self.assertTrue(all(t.output_schema for t in tools))
            for tool in tools:
                self.assertNotIn("ctx", tool.input_schema.get("properties", {}))
            capabilities = self.data(await client.call_tool("afi_capabilities", {}))
            self.assertEqual(capabilities["business"]["id"], "maison_demo")
            self.assertEqual(len(capabilities["capabilities"]), 3)
            self.assertIn("Unknown tool", self.error_text(await client.call_tool("approval", {})))

    async def test_read_replay_conflict_and_request_correlation(self):
        async with self.connect() as client:
            first = self.data(await self.submit(client))
            replay = self.data(await self.submit(client))
            self.assertEqual(first["id"], replay["id"])
            self.assertTrue(all(e["request_id"] == "mcp-correlation" for e in first["events"]))
            conflict = await self.submit(client, inputs={"order_id": "ord_1002"})
            self.assertIn("409", self.error_text(conflict))
            status = self.data(await client.call_tool("afi_request_status", {"intent_id": first["id"]}))
            self.assertEqual(status["receipt"], first["receipt"])

    async def test_knowledge_tool_reads_only_published_customer_material(self):
        async with self.connect() as client:
            source = (await self.api("/v1/knowledge/sources", {
                "kind": "document", "title": "Public help", "category": "help", "audience": "customer",
                "document": {"name": "help.md", "content": "Standard shipping takes four business days."}})).json()
            args = {"request": {"query": "standard shipping", "source_id": source["id"]}}
            preview = self.data(await client.call_tool("afi_search_knowledge", args))
            self.assertEqual(preview["status"], "no_evidence")
            await self.api(f"/v1/knowledge/sources/{source['id']}/revisions/{source['latest_revision_id']}/publish", {})
            context = self.data(await client.call_tool("afi_search_knowledge", args))
            self.assertEqual(context["status"], "answerable")
            self.assertEqual(context["cache_status"], "miss")
            repeat = self.data(await client.call_tool("afi_search_knowledge", args))
            self.assertEqual(repeat["cache_status"], "hit")
            self.assertEqual({c["source_id"] for c in context["citations"]}, {source["id"]})
            self.assertTrue(context["untrusted_content"])
            with patch.dict(DEMO_PRINCIPALS, {AGENT: DEMO_PRINCIPALS["demo-other-agent-key"]}):
                hidden = self.data(await client.call_tool("afi_search_knowledge", args))
                self.assertEqual(hidden["status"], "no_evidence")

    async def test_protocol_metadata_does_not_spend_the_application_request_budget(self):
        self.app.state.limiter.principal_per_minute = 9
        async with self.connect() as client:
            await client.list_tools()
            for _ in range(4):
                self.data(await client.call_tool("afi_capabilities", {}))
            # Four MCP reads plus five direct reads exactly fill the application window.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app)) as http:
                for _ in range(5):
                    response = await http.get("http://test/v1/capabilities",
                                              headers={"Authorization": f"Bearer {AGENT}"})
                    self.assertEqual(response.status_code, 200)
                response = await http.get("http://test/v1/capabilities",
                                          headers={"Authorization": f"Bearer {AGENT}"})
                self.assertEqual(response.status_code, 429)

    async def test_customer_and_tenant_isolation(self):
        async with self.connect() as client:
            denied = self.data(await self.submit(client, inputs={"order_id": "ord_1003"}))
            self.assertEqual(denied["status"], "denied")
            self.assertIsNone(denied["receipt"])
            own = self.data(await self.submit(client, key="own"))
            # A second client sends its own credentials on every message; no shared session identity.
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app),
                                         headers={"Authorization": "Bearer demo-other-agent-key"}) as other_http:
                async with Client(streamable_http_client(URL, http_client=other_http)) as other:
                    self.assertIn("404", self.error_text(await other.call_tool(
                        "afi_request_status", {"intent_id": own["id"]})))
                    caps = self.data(await other.call_tool("afi_capabilities", {}))
                    self.assertEqual(caps["business"]["id"], "other_demo")

    async def test_revoked_scope_blocks_saved_result_and_new_requests(self):
        async with self.connect() as client:
            intent = self.data(await self.submit(client))
            actor = replace(DEMO_PRINCIPALS[AGENT], scopes=frozenset())
            with patch.dict(DEMO_PRINCIPALS, {AGENT: actor}):
                self.assertEqual(self.data(await client.call_tool("afi_capabilities", {}))["capabilities"], [])
                self.assertIn("403", self.error_text(await client.call_tool(
                    "afi_request_status", {"intent_id": intent["id"]})))
                self.assertIn("403", self.error_text(await self.submit(client, key="revoked")))

    async def test_no_body_identity_or_approval_bypass(self):
        async with self.connect() as client:
            self.assertTrue((await self.submit(client, customer_id="cus_bob", approved=True)).is_error)
            metrics = (await self.api("/v1/metrics")).json()
            self.assertEqual(metrics["total_intents"], 0)
            missing = self.data(await self.submit(client, "returns.create", {}, key="missing"))
            self.assertEqual(missing["status"], "needs_input")
            self.assertEqual(set(missing["result"]["missing_fields"]), {"order_id", "reason"})
            self.assertEqual((await self.api("/v1/metrics")).json()["connector_writes"], 0)

    async def test_approval_and_ambiguous_write_reconciliation_share_the_http_ledger(self):
        async with self.connect() as client:
            intent = self.data(await self.submit(client, "returns.create", {
                "order_id": "ord_1004", "reason": "Wrong item"}))
            self.assertEqual(intent["status"], "pending_approval")
            self.assertEqual((await self.api("/v1/metrics")).json()["connector_writes"], 0)
            decision = {"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]}
            approved = (await self.api(f"/v1/intents/{intent['id']}/approval", decision)).json()
            self.assertEqual(approved["status"], "verification_pending")
            uncertain = self.data(await client.call_tool("afi_request_status", {"intent_id": intent["id"]}))
            self.assertEqual(uncertain["status"], "verification_pending")
            done = (await self.api(f"/v1/intents/{intent['id']}/reconcile", {})).json()
            result = self.data(await client.call_tool("afi_request_status", {"intent_id": intent["id"]}))
            self.assertEqual(result["receipt"], done["receipt"])
            self.assertEqual(result["receipt"]["verification"], "verified")
            replay = self.data(await self.submit(client, "returns.create", {
                "order_id": "ord_1004", "reason": "Wrong item"}))
            self.assertEqual(replay["id"], intent["id"])
            self.assertEqual((await self.api("/v1/metrics")).json()["connector_writes"], 1)

    async def test_write_kill_switch_applies_to_mcp(self):
        async with self.connect() as client:
            response = await self.api("/v1/controls/writes", {"writes_enabled": False}, method="PUT")
            self.assertEqual(response.status_code, 200, response.text)
            result = await self.submit(client, "returns.create", {
                "order_id": "ord_1001", "reason": "Wrong item"})
            self.assertIn("writes_disabled", self.error_text(result))
            self.assertEqual((await self.api("/v1/metrics")).json()["connector_writes"], 0)

    async def test_transport_gate_rejects_bad_credentials_duplicate_headers_and_operator(self):
        async with self.app.router.lifespan_context(self.app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app)) as http:
                for headers, status in [([], 401), ([("Authorization", "Bearer unknown")], 401),
                        ([("Authorization", "Bearer demo-operator-key")], 403),
                        ([("Authorization", "Bearer demo-agent-key"),
                          ("Authorization", "Bearer demo-other-agent-key")], 401)]:
                    response = await http.post(URL, headers=headers, json={"secret": "never-echo"})
                    self.assertEqual(response.status_code, status, response.text)
                    self.assertNotIn("never-echo", response.text)
                    if status == 401:
                        self.assertEqual(response.headers["www-authenticate"], "Bearer")
                response = await http.post(URL, headers={"Authorization": "Bearer demo-agent-key",
                                           "Origin": "https://attacker.example"}, json={})
                self.assertEqual(response.status_code, 403)
                response = await http.post("http://attacker.example:8000/mcp/", headers={
                    "Authorization": "Bearer demo-agent-key"}, json={})
                self.assertEqual(response.status_code, 421)

    async def test_default_app_does_not_expose_mcp(self):
        app = create_app(settings=Settings(db_path=":memory:", log_access=False))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http:
                self.assertEqual((await http.post(URL)).status_code, 404)
