"""Read-only counterfactuals over the local demo ledger, never provider reads."""
from datetime import datetime, timedelta

from .db import SqliteEngineStore
from .receipts import POLICY_REASONS

NOTICE = "Simulated replay on local demo data. Nothing is saved and no provider is called."
POLICY_CODES = {"return_window_closed", "fee_constraint_exceeded"}


def replay_intent(doc, events, draft, delivered_at):
    denial = next((e["data"] for e in reversed(events) if e["type"] == "policy.denied"), {})
    error = doc.get("error") or {}
    code = denial.get("code") or error.get("code")
    status = doc["status"]
    outcome = "denied" if status == "denied" else (
        "approved" if doc.get("plan") and status in {"succeeded", "pending_approval", "approved"} else "other")
    actual = {"outcome": outcome, "code": code,
              "reason": POLICY_REASONS.get(code, error.get("message") or status.replace("_", " ").capitalize()),
              "policy_version": (doc.get("plan") or {}).get("policy_version", doc.get("policy_version"))}
    simulated = {k: actual[k] for k in ("outcome", "code", "reason")}
    change = "unchanged"
    if outcome == "other" or (outcome == "denied" and code not in POLICY_CODES):
        simulated["reason"] = "Unchanged — not decided by return policy. " + actual["reason"]
    else:
        try:
            delivered = datetime.fromisoformat(delivered_at)
            requested = datetime.fromisoformat(doc["created_at"])
            maximum = doc["constraints"]["max_fee_cents"]
            if delivered.tzinfo is None or requested.tzinfo is None or not isinstance(maximum, int):
                raise ValueError
            age = requested - delivered
            if age > timedelta(days=draft["return_window_days"]):
                simulated = {"outcome": "denied", "code": "return_window_closed", "reason":
                             f"Delivered {age.days} days before the request; draft window is {draft['return_window_days']} days"}
            elif draft["return_fee_cents"] > maximum:
                simulated = {"outcome": "denied", "code": "fee_constraint_exceeded", "reason":
                             f"Draft fee ${draft['return_fee_cents'] / 100:.2f} exceeds the customer's authorized maximum ${maximum / 100:.2f}"}
            else:
                pause = "Would pause" if draft["require_return_approval"] else "Would not pause"
                simulated = {"outcome": "approved", "code": None, "reason":
                             f"Within the draft window at the time of request; fee is authorized. {pause} for operator approval."}
            if outcome != simulated["outcome"]:
                change = f"{outcome}_to_{simulated['outcome']}"
        except (TypeError, ValueError, KeyError):
            change = "not_replayable"
            simulated = {"outcome": "other", "code": "missing_evidence",
                         "reason": "Cannot replay: delivery date, request date or authorized fee evidence is missing or unusable."}
    return {"intent_id": doc["id"], "order_id": doc.get("input", {}).get("order_id"),
            "created_at": doc["created_at"], "actual": actual, "simulated": simulated, "change": change}


def simulate(store, tenant_id, draft):
    if not isinstance(store, SqliteEngineStore):
        raise ValueError("Policy simulation is available only on the local SQLite demo ledger, not external stores.")
    with store.tx() as tx:
        version = tx.policy(tenant_id)["version"]
        rows = []
        for doc in tx.recent_intents(tenant_id, 200):
            if doc["capability"] != "returns.create":
                continue
            events = tx.events(tenant_id, doc["id"])
            delivered = (doc.get("evidence") or {}).get("delivered_at")
            if not delivered:
                delivered = next((e["data"].get("delivered_at") or
                                  (e["data"].get("evidence") or {}).get("delivered_at")
                                  for e in reversed(events) if e["data"].get("delivered_at") or
                                  (e["data"].get("evidence") or {}).get("delivered_at")), None)
            if not delivered:
                order = tx.conn.execute("SELECT delivered_at FROM orders WHERE tenant_id=? AND id=?",
                                        (tenant_id, doc.get("input", {}).get("order_id"))).fetchone()
                delivered = order[0] if order else None
            rows.append(replay_intent(doc, events, draft, delivered))
    rows.sort(key=lambda r: r["change"] not in {"approved_to_denied", "denied_to_approved"})
    summary = {key: sum(r["change"] == key for r in rows) for key in
               ("approved_to_denied", "denied_to_approved", "unchanged", "not_replayable")}
    return {"simulated": True, "notice": NOTICE, "draft": draft, "current_policy_version": version,
            "summary": {"replayed": len(rows), **summary}, "rows": rows}
