"""Executable Slice A website-discovery walkthrough (local, model-free, no credentials).

    .venv/bin/python -m gateway.websites.walkthrough

Starts the fixture website and a gateway (egress configuration ``slice_a_fixture`` for
that one origin only) as separate processes, then drives the public HTTP API as the demo
operator. Exits non-zero if any expectation fails.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

import httpx

OPERATOR = {"Authorization": "Bearer demo-operator-key"}


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait(url, process, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"Process for {url} exited early with {process.returncode}")
        try:
            httpx.get(url, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise SystemExit(f"{url} did not start within {seconds}s")


def _poll(client, website_id, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        website = client.get(f"/v1/websites/{website_id}", headers=OPERATOR).json()
        if website["latest_inspection"]["state"] in ("completed", "interrupted"):
            return website
        time.sleep(0.2)
    raise SystemExit(f"Inspection for {website_id} did not finish within {seconds}s")


def main() -> int:
    site_port, gateway_port = _free_port(), _free_port()
    site_origin, gateway = f"http://127.0.0.1:{site_port}", f"http://127.0.0.1:{gateway_port}"
    failures, processes = [], []
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GATEWAY_DB_PATH": os.path.join(tmp, "gateway.db"), "GATEWAY_WEBSITE_EGRESS": "slice_a_fixture",
               "GATEWAY_WEBSITE_FIXTURE_ORIGINS": site_origin, "GATEWAY_LOG_ACCESS": "false"}
        try:
            processes.append(subprocess.Popen([sys.executable, "-m", "gateway.websites.fixture_site", "--port", str(site_port)],
                                              stdout=subprocess.DEVNULL))
            _wait(site_origin + "/storefront", processes[-1])
            processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "gateway.app:app", "--host", "127.0.0.1",
                                               "--port", str(gateway_port), "--log-level", "warning"], env=env))
            _wait(gateway + "/openapi.json", processes[-1])
            print(f"fixture website {site_origin}  gateway {gateway}  egress slice_a_fixture\n")
            with httpx.Client(base_url=gateway, timeout=10) as client:
                def step(name, body, expect_result, check=None):
                    response = client.post("/v1/websites", json=body, headers=OPERATOR)
                    if response.status_code != 202:
                        failures.append(f"{name}: HTTP {response.status_code} {response.text[:200]}")
                        print(f"FAIL {name}: HTTP {response.status_code}")
                        return None
                    website = _poll(client, response.json()["id"])
                    latest = website["latest_inspection"]
                    problems = [] if latest["result"] == expect_result else [f"result {latest['result']} != {expect_result}"]
                    problems += check(latest) if check else []
                    candidates = ", ".join(f"{c['adapter_id']}({c['implementation']}/{c['confidence']})"
                                           for c in latest["integration_candidates"]) or "none"
                    actions = ", ".join(a["action"] for a in latest["next_actions"])
                    print(f"{'PASS' if not problems else 'FAIL'} {name}\n     {website['id']} result={latest['result']}"
                          f" error={(latest['error'] or {}).get('code')} candidates={candidates}\n     next={actions}")
                    failures.extend(f"{name}: {p}" for p in problems)
                    return website

                def http_ready(latest):
                    http = next((c for c in latest["integration_candidates"] if c["adapter_id"] == "http"), None)
                    problems = [] if http and http["confidence"] == "descriptor_match" else ["no implemented http match"]
                    if latest["descriptor_analysis"]["write"]["status"] != "not_enabled" or latest["write_ready"]:
                        problems.append("a write was proposed as enabled")
                    return problems

                storefront = step("storefront + operator-supplied OpenAPI descriptor",
                                  {"url": site_origin + "/storefront",
                                   "descriptor": {"kind": "openapi", "url": site_origin + "/openapi.json"}},
                                  "integration_candidate", http_ready)
                step("storefront hints only (no descriptor)", {"url": site_origin + "/storefront/"}, "reachable",
                     lambda l: [] if all(c["implementation"] == "planned" for c in l["integration_candidates"]) else
                     ["a hint was treated as an implemented adapter"])
                step("differently shaped API", {"url": site_origin + "/marketing",
                     "descriptor": {"kind": "openapi", "url": site_origin + "/acme-openapi.json"}}, "reachable")
                step("redirect to cloud metadata", {"url": site_origin + "/redirect-private"}, "blocked_destination")
                step("redirect loop", {"url": site_origin + "/loop-a"}, "unreachable")
                step("non-HTML site", {"url": site_origin + "/status.json"}, "unsupported_site")
                step("malformed descriptor", {"url": site_origin + "/misleading",
                     "descriptor": {"kind": "openapi", "url": site_origin + "/malformed-openapi.json"}}, "reachable",
                     lambda l: [] if l["descriptor_analysis"]["status"] == "rejected" else ["descriptor not rejected"])
                step("private address literal", {"url": "https://10.0.0.1/"}, "blocked_destination")
                rejected = client.post("/v1/websites", json={"url": "http://127.0.0.1:1/"}, headers=OPERATOR)
                ok = rejected.status_code == 422 and rejected.json()["detail"]["code"] == "invalid_url"
                print(f"{'PASS' if ok else 'FAIL'} unlisted loopback origin rejected before any record (HTTP {rejected.status_code})")
                if not ok:
                    failures.append("unlisted loopback origin was not rejected")
                if storefront:
                    print("\nStorefront report (bounded, public evidence only):")
                    print(json.dumps(client.get(f"/v1/websites/{storefront['id']}", headers=OPERATOR).json(), indent=2)[:3000])
        finally:
            for process in reversed(processes):
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
    print("\n" + ("Walkthrough passed" if not failures else "Walkthrough FAILED:\n  " + "\n  ".join(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
