"""Official MCP SDK client -> gateway process (agent fixture, MCP on) -> storefront API process.

The company-agent tools run over real Streamable HTTP. Approval and reconciliation happen only on
the operator HTTP routes. Effects are counted only at the provider.
"""
import asyncio
import importlib.util
from unittest import TestCase, skipUnless

from e2e.harness import Fleet
from transports.test_http_client import OPERATOR, start_gateway, write_step

AVAILABLE = importlib.util.find_spec("mcp") is not None
if AVAILABLE:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

RETURN = {"kind": "structured", "capability": "returns.create", "input": {"order_id": "ord_1001"}}


@skipUnless(AVAILABLE, "Install the mcp extra for cross-process MCP tests")
class McpCompanyAgentHttpTests(TestCase):
    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.gw = start_gateway(self.fleet, self.api, agent_fixture=True, GATEWAY_MCP_ENABLED="true")

    def operator(self, path, body=None):
        response = self.gw.http.post(path, headers=OPERATOR, json=body or {})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_clarify_approve_uncertain_and_verified_effect_over_mcp_alone(self):
        async def journey():
            async with httpx2.AsyncClient(headers={"Authorization": "Bearer demo-agent-key"}, timeout=15) as http:
                async with Client(streamable_http_client(self.gw.origin + "/mcp/", http_client=http)) as client:
                    names = {t.name for t in (await client.list_tools()).tools}
                    self.assertTrue({"afi_agent_request", "afi_agent_status", "afi_agent_continue",
                                     "afi_agent_cancel"} <= names)
                    self.assertFalse(any("approv" in n or "reconcile" in n for n in names))

                    async def call(tool, args):
                        result = await client.call_tool(tool, args)
                        self.assertFalse(result.is_error, result)
                        return result.structured_content

                    request = {"request": {"outcome": RETURN, "constraints": {"max_fee_cents": 0}},
                               "request_key": "mcp-http-agent"}
                    view = await call("afi_agent_request", request)
                    self.assertEqual(view["status"], "needs_input")
                    view = await call("afi_agent_continue", {
                        "request_id": view["id"], "continuation_key": "mcp-http-agent-c1",
                        "continuation": {"revision": 1, "answers": {"reason": "Too small"}}})
                    self.assertEqual(view["status"], "awaiting_approval")
                    self.assertEqual(self.api.returns(), [])
                    intent_id = write_step(view)["intent_id"]
                    intent = self.gw.http.get(f"/v1/intents/{intent_id}", headers=OPERATOR).json()
                    self.api.fault("create_return", "commit_then_timeout", delay_seconds=1.0)
                    self.api.fault("find_return", "unavailable", times=100)
                    self.operator(f"/v1/intents/{intent_id}/approval",
                                  {"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
                    pending = await call("afi_agent_status", {"request_id": view["id"]})
                    self.assertEqual((pending["status"], pending["effects"][0]["state"]),
                                     ("verification_pending", "unknown"))
                    replay = await call("afi_agent_request", request)  # Same key: same request, no new write.
                    self.assertEqual(replay["id"], view["id"])
                    await asyncio.sleep(1.2)
                    self.api.admin.delete("/_admin/faults").raise_for_status()
                    self.operator(f"/v1/intents/{intent_id}/reconcile")
                    done = await call("afi_agent_status", {"request_id": view["id"]})
                    [record] = self.api.returns()
                    self.assertEqual(done["status"], "completed")
                    self.assertEqual(done["effects"][0]["resource"]["return_id"], record["id"])
                    self.assertEqual(done["receipt"]["version"], "company-agent-receipt/v1")
                    self.assertEqual(self.api.attempts("create_return"), 1)
                    self.assertEqual((record["order_id"], record["customer_id"]), ("ord_1001", "cus_alice"))
        asyncio.run(journey())
