"""Connection lab walkthrough against the local fixture provider.

connect -> checks -> publish -> read -> preview (zero effects) -> approve and execute -> verify -> replay -> report

Starts local processes: the lab fixture provider (its own SQLite database), a fixture website and the gateway.
The gateway uses SQLite unless GATEWAY_DATABASE_URL (and GATEWAY_MIGRATION_DATABASE_URL to provision a fresh
ledger) point at PostgreSQL, in which case its outbox worker sends the approved write.
Provider effects are counted only through the provider's admin ledger, never from gateway output.
Fixture tokens below are local demo values, not credentials.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
PROVIDER_TOKEN, ADMIN_TOKEN = "fixture-maison-lab-token", "fixture-lab-admin-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(args: list[str], url: str, env: dict) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for _ in range(100):
        try:
            httpx.get(url, timeout=0.5)
            return process
        except httpx.HTTPError:
            if process.poll() is not None:
                raise SystemExit(process.stderr.read().decode())
            time.sleep(0.1)
    process.kill()
    process.wait(timeout=10)
    process.stderr.close()
    raise SystemExit(f"{args[1]} did not start")


class Walkthrough:
    def __init__(self, gateway: str, provider: str):
        self.gw = httpx.Client(base_url=gateway, headers=OPERATOR, timeout=10)
        self.provider = httpx.Client(base_url=provider, headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}, timeout=10)
        self.steps = []

    def provider_returns(self) -> int:
        return len(self.provider.get("/_admin/returns").raise_for_status().json())

    def call(self, method, path, body=None, key=None):
        headers = {"Idempotency-Key": key} if key else {}
        response = self.gw.request(method, path, json=body, headers=headers)
        if response.status_code >= 400:
            raise SystemExit(f"{method} {path} -> {response.status_code} {response.text}")
        return response.json()

    def step(self, name, detail):
        effects = self.provider_returns()
        self.steps.append({"step": name, "detail": detail, "provider_returns": effects})
        print(f"{len(self.steps):>2}. {name:<22} provider_returns={effects}  {detail}")
        return effects

    def settle(self, intent_id: str, timeout: float = 30) -> dict:
        """On SQLite the write runs inline; on PostgreSQL the outbox worker sends it after approval."""
        deadline = time.monotonic() + timeout
        intent = self.call("GET", f"/v1/intents/{intent_id}")
        while intent["status"] in ("approved", "executing", "verification_pending"):
            if time.monotonic() > deadline:
                raise SystemExit(f"intent {intent_id} did not settle: {intent['status']}")
            time.sleep(0.1)
            intent = self.call("GET", f"/v1/intents/{intent_id}")
        return intent

    def discover(self, site_url: str) -> dict:
        website = self.call("POST", "/v1/websites", {"url": site_url + "/storefront",
                                                     "descriptor": {"kind": "openapi", "url": site_url + "/openapi.json"}})
        deadline = time.monotonic() + 30
        while (website.get("latest_inspection") or {}).get("state") in (None, "queued", "running"):
            if time.monotonic() > deadline:
                raise SystemExit("website inspection did not finish")
            time.sleep(0.1)
            website = self.call("GET", f"/v1/websites/{website['id']}")
        latest = website["latest_inspection"]
        offered = [a["adapter_id"] for a in latest["next_actions"] if a["action"] == "connect_account"]
        self.step("discover", f"{website['id']} result={latest['result']} connect_account={offered}")
        return website

    def run(self, provider_url: str, site_url: str) -> dict:
        website = self.discover(site_url)
        conn = self.call("POST", "/v1/connections", {
            # Spec-derived writes are refused; the operator declares this connection so returns.create can publish.
            "website_id": website["id"], "source": "operator_declared",
            "environment": "fixture", "provider": "Lab fixture OMS",
            "base_url": provider_url, "expected_account_id": "acct_maison_demo",
            "test_resources": {"customer_id": "cus_alice", "order_id": "ord_1001", "denied_customer_id": "cus_bob"}})
        cid = conn["id"]
        conn = self.call("POST", f"/v1/connections/{cid}/authorization",
                         {"secret_ref": "fixture-oms", "expected_revision": conn["revision"]})
        conn = self.call("PATCH", f"/v1/connections/{cid}", {"expected_revision": conn["revision"],
                                                             "idempotent_writes": True, "lookup_by_operation": True})
        self.step("connect", f"{cid} state={conn['state']} revision={conn['revision']}")
        checked = self.call("POST", f"/v1/connections/{cid}/checks", {"expected_revision": conn["revision"]})
        conn, check = checked["connection"], checked["check_run"]
        summary = ", ".join(f"{c['name']}={c['status']}" for c in check["results"])
        self.step("checks", f"{check['status']} methods={check['observed']['methods']} [{summary}]")
        for capability in ("orders.track", "returns.create"):
            conn = self.call("POST", f"/v1/connections/{cid}/capability-bindings",
                             {"capability": capability, "action": "publish", "expected_revision": conn["revision"]})
        ready = {r["capability"]: r["state"] for r in conn["readiness"]}
        self.step("publish", f"readiness={ready}")
        read = self.call("POST", "/v1/lab/runs", {"connection_id": cid, "mode": "read", "preset": "own_order"},
                         key="walkthrough-read")
        self.step("read", f"{read['status']} order={read['result']['order']['status']} "
                          f"verification={read['verification']['kind']}")
        preview = self.call("POST", "/v1/lab/runs", {"connection_id": cid, "mode": "preview",
                                                    "preset": "eligible_return"}, key="walkthrough-preview")
        before = self.step("preview", f"{preview['status']} intent={preview['intent']['id']} "
                                      f"plan_hash={preview['plan_hash'][:12]}…")
        execute_body = {"connection_id": cid, "mode": "execute", "preview_run_id": preview["id"],
                        "plan_hash": preview["plan_hash"]}
        execute = self.call("POST", "/v1/lab/runs", execute_body, key="walkthrough-execute")
        intent = self.settle(execute["intent"]["id"])
        after = self.step("approve_and_execute", f"{execute['status']} intent={intent['status']} "
                                                 f"operation={(intent.get('receipt') or {}).get('operation_id')}")
        ledger = self.provider.get("/_admin/returns").raise_for_status().json()
        self.step("verify", f"intent={intent['status']} receipt={intent['receipt']['verification']} "
                            f"provider_record={ledger[0].get('id') if ledger else None}")
        replay = self.call("POST", "/v1/lab/runs", execute_body, key="walkthrough-execute")
        again = self.call("POST", "/v1/lab/runs", execute_body, key="walkthrough-execute-again")
        replayed = self.step("replay", f"same_key_replayed={replay.get('replayed', False)} "
                                       f"new_key_same_intent={again['intent']['id'] == execute['intent']['id']}")
        report = {"connection": self.call("GET", f"/v1/connections/{cid}/report"),
                  "execute_run": self.call("GET", f"/v1/lab/runs/{execute['id']}/report"),
                  "steps": self.steps,
                  "provider_effects": {"before_approval": before, "after_execute": after, "after_replay": replayed}}
        self.step("report", "redacted connection and run reports exported")
        ok = (website["latest_inspection"]["result"] == "integration_candidate" and before == 0 and after == 1
              and replayed == 1 and intent["status"] == "succeeded"
              and (intent.get("receipt") or {}).get("verification") == "verified")
        report["result"] = "pass" if ok else "fail"
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="data/connection-lab-report.json")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        secrets = Path(tmp) / "fixture-secrets.json"
        secrets.write_text(json.dumps({"maison_demo": {"fixture-oms": PROVIDER_TOKEN}}))
        provider_port, gateway_port, site_port = free_port(), free_port(), free_port()
        provider_url, gateway_url = f"http://127.0.0.1:{provider_port}", f"http://127.0.0.1:{gateway_port}"
        site_url = f"http://127.0.0.1:{site_port}"
        env = {**os.environ, "GATEWAY_DB_PATH": str(Path(tmp) / "gateway.db"), "GATEWAY_LOG_ACCESS": "false",
               "GATEWAY_CONNECTION_FIXTURE_SECRETS": str(secrets),
               "GATEWAY_WEBSITE_EGRESS": "slice_a_fixture", "GATEWAY_WEBSITE_FIXTURE_ORIGINS": site_url}
        processes = []
        try:
            processes.append(start(["-m", "gateway.connlab.fixture_provider", "--port", str(provider_port),
                                    "--db", str(Path(tmp) / "provider.db"),
                                    "--tenant-token", f"maison_demo={PROVIDER_TOKEN}",
                                    "--admin-token", ADMIN_TOKEN], provider_url + "/v1/account", env))
            processes.append(start(["-m", "gateway.websites.fixture_site", "--port", str(site_port),
                                    "--api-base-url", provider_url], site_url + "/storefront", env))
            processes.append(start(["-m", "uvicorn", "gateway.app:app", "--host", "127.0.0.1",
                                    "--port", str(gateway_port), "--log-level", "warning"],
                                   gateway_url + "/healthz", env))
            report = Walkthrough(gateway_url, provider_url).run(provider_url, site_url)
        finally:
            for process in processes:
                process.terminate()
                process.wait(timeout=10)
                process.stderr.close()
    text = json.dumps(report, indent=2)
    if PROVIDER_TOKEN in text or ADMIN_TOKEN in text:
        raise SystemExit("report contains a fixture token")
    out = Path(args.out) if Path(args.out).is_absolute() else ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n")
    print(f"\nresult={report['result']}  report={out}")
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
