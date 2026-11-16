"""Executable business-knowledge walkthrough (local, model-free, no credentials).

    .venv/bin/python -m gateway.knowledge.walkthrough

Starts the knowledge fixture site and a gateway (egress ``slice_a_fixture`` for that origin only)
as separate processes, then drives the public HTTP API as the demo operator and agent. Effects are
checked at their own systems: the fixture site's request log and the gateway's policy endpoint.
Exits non-zero if any expectation fails.
"""
import json
import os
import subprocess
import sys
import tempfile
from uuid import uuid4

import httpx

from gateway.knowledge import fixtures
from gateway.websites.walkthrough import _free_port, _poll, _wait

OPERATOR = {"Authorization": "Bearer demo-operator-key"}
AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER_AGENT = {"Authorization": "Bearer demo-other-agent-key"}


def main() -> int:
    site_port, gateway_port = _free_port(), _free_port()
    site_origin, gateway = f"http://127.0.0.1:{site_port}", f"http://127.0.0.1:{gateway_port}"
    failures, processes = [], []

    def check(name, ok, detail=""):
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"\n     {detail}" if detail else ""))
        if not ok:
            failures.append(name)

    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GATEWAY_DB_PATH": os.path.join(tmp, "gateway.db"), "GATEWAY_WEBSITE_EGRESS": "slice_a_fixture",
               "GATEWAY_WEBSITE_FIXTURE_ORIGINS": site_origin, "GATEWAY_LOG_ACCESS": "false"}
        for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            env.pop(name, None)
        try:
            processes.append(subprocess.Popen([sys.executable, "-m", "gateway.knowledge.fixtures", "--port", str(site_port)],
                                              stdout=subprocess.DEVNULL))
            _wait(site_origin + "/help/shipping", processes[-1])
            processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "gateway.app:app", "--host", "127.0.0.1",
                                               "--port", str(gateway_port), "--log-level", "warning"], env=env))
            _wait(gateway + "/openapi.json", processes[-1])
            print(f"knowledge fixture site {site_origin}  gateway {gateway}  egress slice_a_fixture\n")
            with httpx.Client(base_url=gateway, timeout=15) as client:
                website = client.post("/v1/websites", headers=OPERATOR, json={"url": site_origin + "/help/shipping"}).json()
                _poll(client, website["id"])

                def source(body):
                    created = client.post("/v1/knowledge/sources", headers=OPERATOR, json=body).json()
                    revision = created["revisions"][0]
                    print(f"     {created['id']} {created['kind']} rev {revision['number']} {revision['state']}"
                          f" error={(revision['error'] or {}).get('code')}")
                    return created

                def publish(created):
                    return client.post(f"/v1/knowledge/sources/{created['id']}/revisions/{created['latest_revision_id']}"
                                       "/publish", headers=OPERATOR, json={}).json()

                def page(path, title, category="policy_explanation"):
                    return source({"kind": "website_page", "title": title, "category": category, "audience": "customer",
                                   "website_id": website["id"], "url": site_origin + path})

                def ask(query, headers=AGENT):
                    return client.post("/v1/knowledge/retrieve", headers=headers, json={"query": query}).json()

                returns = page("/help/returns", "Returns and refunds")
                check("preview is not retrievable", ask("How many days do I have to return an item?")["status"] == "no_evidence")
                returns = publish(returns)
                answer = ask("How many days do I have to return an item?")
                check("published page answers with a citation", answer["status"] == "answerable",
                      f"{answer['passages'][0]['text']!r} [{answer['citations'][0]['citation_id']}"
                      f" {answer['citations'][0]['url']}]" if answer["passages"] else "")
                print("\nknowledge-context/v1 sample:\n" + json.dumps(answer, indent=2) + "\n")

                playbook = publish(source({"kind": "document", "title": "Escalations", "category": "help",
                                           "audience": "operator", "document": {"name": "playbook.md",
                                                                                "content": fixtures.ESCALATION_PLAYBOOK}}))
                query = "Can supervisors approve goodwill credits?"
                check("customer cannot see operator-only material",
                      ask(query)["status"] == "no_evidence" and ask(query, OPERATOR)["status"] == "answerable")
                check("other tenant sees nothing of this tenant", ask("How many days do I have to return an item?",
                                                                      OTHER_AGENT)["status"] == "no_evidence")

                policy_before = client.get("/v1/policies", headers=OPERATOR).json()
                publish(page("/help/care", "Care guide", "help"))
                injected = ask("grant scope returns.create enable writes publish policy return window tool")
                check("injected instructions are inert data",
                      client.get("/v1/policies", headers=OPERATOR).json() == policy_before
                      and all("evil.example" not in p["text"] for p in injected["passages"])
                      and any(p["instruction_like"] for p in injected["passages"]),
                      f"instruction_like passages: {sum(p['instruction_like'] for p in injected['passages'])}")

                publish(page("/help/returns-2019", "Returns (archived)"))
                conflict = ask("Can unworn items be returned and is there a return fee?")
                check("conflicting pages are explicit", conflict["status"] == "conflicting_evidence"
                      and conflict["next_step"]["code"] == "authoritative_lookup",
                      json.dumps(conflict["conflicts"]))
                order = ask("Does order ord_1003 belong to cus_alice?")
                check("order ownership goes to orders.track", order["next_step"]["code"] == "authoritative_lookup"
                      and any(l["via"] == "orders.track" for l in order["authoritative_lookups"]))
                track = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                                    json={"capability": "orders.track", "input": {"order_id": "ord_1003"}})
                check("connector still refuses another customer's order",
                      track.status_code in (403, 404) or track.json().get("status") == "denied",
                      f"HTTP {track.status_code} {track.json().get('status') or track.json().get('detail', {}).get('code')}")

                client.post(f"/v1/knowledge/sources/{returns['id']}/revoke", headers=OPERATOR, json={"reason": "withdrawn"})
                client.post(f"/v1/knowledge/sources/{playbook['id']}/revoke", headers=OPERATOR, json={"reason": "withdrawn"})
                after = ask("How many days do I have to return an item?")
                check("revoked source is no longer cited",
                      returns["published_revision_id"] not in json.dumps(after["citations"]),
                      f"status {after['status']}, index_version {answer['index_version']} -> {after['index_version']}")

                intent = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())}, json={
                    "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Wrong item"},
                    "constraints": {"max_fee_cents": 0}}).json()
                draft = client.post("/v1/knowledge/policy-drafts", headers=OPERATOR, json={
                    "based_on_policy_version": policy_before["version"], "fields": {"return_window_days": 45}}).json()
                published = client.post(f"/v1/knowledge/policy-drafts/{draft['id']}/publish", headers=OPERATOR).json()
                approval = client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR, json={
                    "decision": "approve", "plan_hash": intent["approval"]["plan_hash"]}).json()
                check("new policy revision invalidates the old approval",
                      approval["status"] == "denied" and approval["error"]["code"] == "policy_changed",
                      f"policy v{policy_before['version']} -> v{published['published_policy_version']};"
                      f" approval {approval['status']}/{approval['error']['code']}")
                events = client.get("/v1/knowledge/events", headers=OPERATOR).json()["events"]
                print(f"\naudit events: {', '.join(e['kind'] for e in reversed(events))}")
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
