"""Independent MCP client -> gateway process -> HTTP provider process -> verified effect."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase, skipUnless

import httpx

from fake_provider.test_http_provider import ADMIN, free_port, http_profile

AVAILABLE = importlib.util.find_spec("mcp") is not None
if AVAILABLE:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client


@skipUnless(AVAILABLE, "Install the mcp extra for cross-process MCP tests")
class McpHttpCompanyTests(TestCase):
    def start(self, command, env):
        process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.terminate)
        return process

    def wait_ready(self, url, headers=None):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                if httpx.get(url, headers=headers, timeout=0.5).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        self.fail(f"Fixture service did not become ready: {url}")

    def test_mcp_return_on_independent_provider_has_one_effect_after_timeout_and_replay(self):
        with TemporaryDirectory() as temp:
            provider_url = f"http://127.0.0.1:{free_port()}"
            gateway_url = f"http://127.0.0.1:{free_port()}"
            env = {**os.environ, "GATEWAY_DEMO": "true", "GATEWAY_DATABASE_URL": "",
                   "GATEWAY_MCP_ENABLED": "true", "GATEWAY_WRITES_ENABLED": "true",
                   "GATEWAY_DB_PATH": f"{temp}/gateway.db", "GATEWAY_LOG_ACCESS": "false",
                   "MAISON_DEMO_OMS_TOKEN": "tok-maison"}
            self.start([sys.executable, "-m", "gateway.commerce.fake_provider", "--port",
                        provider_url.rsplit(":", 1)[1], "--db", f"{temp}/provider.db",
                        "--tenant-token", "maison_demo=tok-maison", "--admin-token", ADMIN], env)
            admin = {"Authorization": f"Bearer {ADMIN}"}
            self.wait_ready(provider_url + "/_admin/returns", admin)
            profile_path = Path(temp) / "company.json"
            profile_path.write_text(json.dumps(http_profile("maison_demo", provider_url)))
            env["GATEWAY_COMPANY_CONFIG"] = str(profile_path)
            self.start([sys.executable, "-m", "uvicorn", "gateway.app:app", "--host", "127.0.0.1",
                        "--port", gateway_url.rsplit(":", 1)[1]], env)
            self.wait_ready(gateway_url + "/healthz")

            def effects():
                return httpx.get(provider_url + "/_admin/returns", headers=admin).raise_for_status().json()

            async def journey():
                async with httpx2.AsyncClient(headers={"Authorization": "Bearer demo-agent-key"},
                                             timeout=10) as http:
                    async with Client(streamable_http_client(gateway_url + "/mcp/", http_client=http)) as client:
                        self.assertEqual(len((await client.list_tools()).tools), 3)
                        args = {"request": {"capability": "returns.create", "input": {
                            "order_id": "ord_1004", "reason": "Wrong item"},
                            "constraints": {"max_fee_cents": 0}}, "idempotency_key": "mcp-provider-timeout"}
                        pending = await client.call_tool("afi_request", args)
                        self.assertFalse(pending.is_error, pending)
                        doc = pending.structured_content
                        self.assertEqual(doc["status"], "pending_approval")
                        self.assertEqual(effects(), [])
                        operator = {"Authorization": "Bearer demo-operator-key"}
                        httpx.post(provider_url + "/_admin/faults", headers=admin,
                                   json={"operation": "create_return", "mode": "commit_then_timeout",
                                         "delay_seconds": 0.6}).raise_for_status()
                        approved = httpx.post(gateway_url + f"/v1/intents/{doc['id']}/approval", headers=operator,
                                              json={"decision": "approve", "plan_hash": doc["approval"]["plan_hash"]})
                        self.assertEqual(approved.status_code, 200, approved.text)
                        self.assertEqual(approved.json()["status"], "verification_pending")
                        replay = await client.call_tool("afi_request", args)
                        self.assertFalse(replay.is_error, replay)
                        self.assertEqual(replay.structured_content["id"], doc["id"])
                        self.assertEqual(len(effects()), 1)
                        reconciled = httpx.post(gateway_url + f"/v1/intents/{doc['id']}/reconcile",
                                                headers=operator, json={}).raise_for_status().json()
                        self.assertEqual(reconciled["status"], "succeeded")
                        final = await client.call_tool("afi_request_status", {"intent_id": doc["id"]})
                        self.assertFalse(final.is_error, final)
                        receipt = final.structured_content["receipt"]
                        self.assertEqual(receipt["provider"], "Fake OMS")
                        self.assertEqual(receipt["verification"], "verified")
                        [record] = effects()
                        self.assertEqual(receipt["resource"]["return_id"], record["id"])
                        self.assertEqual((record["order_id"], record["customer_id"], record["fee_cents"]),
                                         ("ord_1004", "cus_alice", 0))
            asyncio.run(journey())
