#!/usr/bin/env python3
"""Run local mock workflows against an already-running gateway.

This creates demo returns. Run with a fresh database for the full narrative.
It never contacts a real merchant or payment provider.
"""
import argparse
import json
import sys
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlparse


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    if urlparse(args.url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("This demo script only sends known demo credentials to localhost.")
    base = args.url.rstrip("/")

    def call(path, body=None, *, operator=False, method=None, key=None):
        headers = {"Authorization": "Bearer " + ("demo-operator-key" if operator else "demo-agent-key"),
                   "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        request = Request(base + path, data=None if body is None else json.dumps(body).encode(),
                          headers=headers, method=method or ("GET" if body is None else "POST"))
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    def report(label, intent):
        print(f"\n{label}: {intent['status']} ({intent['id']})")
        if intent.get("receipt"):
            print("Receipt:", json.dumps(intent["receipt"], indent=2))
        elif intent.get("error"):
            print("Reason:", json.dumps(intent["error"]))

    def submit(capability, inputs, key=None):
        return call("/v1/intents", {"capability": capability, "input": inputs,
                                    "constraints": {"max_fee_cents": 0}}, key=key or str(uuid4()))

    print("Agent Gateway local demonstration")
    capabilities = call("/v1/capabilities")
    print("Business:", capabilities["business"]["name"])
    print("Capabilities:", ", ".join(c["id"] for c in capabilities["capabilities"]))
    report("Product search", submit("products.search", {"query": "serum"}))
    key = str(uuid4())
    first = submit("orders.track", {"order_id": "ord_1001"}, key)
    report("Order tracking", first)
    repeated = submit("orders.track", {"order_id": "ord_1001"}, key)
    if repeated["id"] != first["id"]:
        raise RuntimeError("Idempotency replay returned a different intent")
    print("Idempotency replay returned the same intent.")

    for order, label in (("ord_1001", "Approved return"), ("ord_1004", "Ambiguous provider write")):
        intent = submit("returns.create", {"order_id": order, "reason": "Local demo return"})
        report(label + " submitted", intent)
        if intent["status"] != "pending_approval":
            print("This fixture may already have a return. Use a fresh database for a clean walkthrough.")
            continue
        intent = call(f"/v1/intents/{intent['id']}/approval",
                      {"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]}, operator=True)
        report(label, intent)
        if intent["status"] == "verification_pending":
            intent = call(f"/v1/intents/{intent['id']}/reconcile", {}, operator=True)
            report("Reconciled authoritative result", intent)
    report("Outside return window", submit("returns.create", {"order_id": "ord_1002", "reason": "Local demo"}))
    print("\nCurrent metrics:")
    print(json.dumps(call("/v1/metrics", operator=True), indent=2))


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode()}", file=sys.stderr)
        sys.exit(1)
    except URLError as exc:
        print(f"Cannot reach the gateway: {exc.reason}. Start it with make dev.", file=sys.stderr)
        sys.exit(1)
