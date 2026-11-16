"""Runs one gateway process against a file database and dies at a chosen external-write boundary.

Usage: python _crash_child.py <db_path> <pending|before_write|after_write> [order_id]
Prints the intent JSON before approving so the parent can find it after the crash.
"""
import json
import os
import sys

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.commerce.demo import DemoConnector

CRASH = 70
db_path, mode = sys.argv[1], sys.argv[2]
order_id = sys.argv[3] if len(sys.argv) > 3 else "ord_1001"
original = DemoConnector.create_return


def crash_before_write(self, ctx, request):
    os._exit(CRASH)


def crash_after_write(self, ctx, request):
    original(self, ctx, request)
    os._exit(CRASH)


if mode == "before_write":
    DemoConnector.create_return = crash_before_write
elif mode == "after_write":
    DemoConnector.create_return = crash_after_write

with TestClient(create_app(settings=Settings(db_path=db_path))) as client:
    intent = client.post("/v1/intents", headers={"Authorization": "Bearer demo-agent-key", "Idempotency-Key": f"crash-{mode}-{order_id}"},
                         json={"capability": "returns.create", "input": {"order_id": order_id, "reason": "Wrong item"},
                               "constraints": {"max_fee_cents": 0}}).json()
    print(json.dumps(intent), flush=True)
    if mode != "pending":
        client.post(f"/v1/intents/{intent['id']}/approval", headers={"Authorization": "Bearer demo-operator-key"},
                    json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
