"""Per-company analytics computed from the persisted ledger, never from in-memory counters.

Every figure comes from intents, their events and operations in the tenant's own store,
so it reads the same on SQLite and PostgreSQL. Traffic is labelled by the company's
environment: fixture (mock) traffic is never presented as customer adoption.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

MAX_INTENTS = 5000
ANALYTICS_EVENTS = ("intent.received", "approval.required", "approval.granted", "approval.denied",
                    "approval.withdrawn", "cache.hit", "cache.miss", "operation.failed", "verification.pending",
                    "verification.mismatch", "operation.verified", "intent.succeeded", "policy.denied",
                    "input.required")
TERMINAL = frozenset({"succeeded", "denied", "failed", "needs_input"})
UNRESOLVED_OPERATIONS = frozenset({"prepared", "dispatching", "awaiting_verification", "unknown", "escalated"})
TRAFFIC = {"mock": "fixture", "sandbox": "sandbox", "live": "live"}


def _time(value) -> datetime:
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def percentiles(values: list[float]) -> dict:
    """Nearest-rank p50/p95 in seconds; null when nothing was measured."""
    if not values:
        return {"count": 0, "p50_seconds": None, "p95_seconds": None}
    ordered = sorted(values)

    def rank(p):
        return round(ordered[max(0, -(-len(ordered) * p // 100) - 1)], 3)
    return {"count": len(ordered), "p50_seconds": rank(50), "p95_seconds": rank(95)}


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def summarize(rows: dict, *, days: int, environment: str, now: datetime | None = None, settle=None) -> dict:
    """``settle(state, error_class)`` gives the outcome of an operation the outbox worker settled before its
    intent was read (``Engine.settled_outcome``); without it, stored intent statuses are reported as they are."""
    now = now or datetime.now(timezone.utc)
    intents, events, operations = [dict(i) for i in rows["intents"]], rows["events"], rows["operations"]
    by_intent: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    for event in events:
        moment = event.get("started_at") if event["type"] == "intent.received" else None
        by_intent[event["intent_id"]].append((_time(moment or event["created_at"]), event["type"]))
    for timeline in by_intent.values():
        timeline.sort()

    for intent in intents:
        if settle is None or intent["status"] != "verification_pending" or not intent.get("operation_state"):
            continue
        outcome = settle(intent["operation_state"], intent.get("operation_error"))
        if outcome:
            intent["status"], intent["error_code"] = outcome
            if intent.get("operation_updated_at"):
                by_intent[intent["id"]].append((_time(intent["operation_updated_at"]), "operation.settled"))
                by_intent[intent["id"]].sort()
    statuses = Counter(i["status"] for i in intents)
    total = len(intents)
    capabilities: dict[str, Counter] = defaultdict(Counter)
    agents: dict[str, Counter] = defaultdict(Counter)
    reasons: dict[str, Counter] = defaultdict(Counter)
    outcome_seconds: dict[str, list[float]] = defaultdict(list)
    approval_wait: list[float] = []
    daily: dict[str, Counter] = defaultdict(Counter)
    for intent in intents:
        status = intent["status"]
        capabilities[intent["capability"]][status] += 1
        agents[intent["principal_id"]][status] += 1
        daily[_time(intent["created_at"]).date().isoformat()][status] += 1
        if status in ("denied", "failed", "needs_input") and intent.get("error_code"):
            reasons[status][intent["error_code"]] += 1
        timeline = by_intent.get(intent["id"], [])
        if status in TERMINAL and len(timeline) >= 2:
            outcome_seconds[intent["capability"]].append((timeline[-1][0] - timeline[0][0]).total_seconds())
        asked = next((t for t, kind in timeline if kind == "approval.required"), None)
        decided = next((t for t, kind in timeline if kind in ("approval.granted", "approval.denied", "approval.withdrawn")
                        and asked and t >= asked), None)
        if asked and decided:
            approval_wait.append((decided - asked).total_seconds())

    kinds = Counter(kind for timeline in by_intent.values() for _, kind in timeline)
    hits, misses = kinds["cache.hit"], kinds["cache.miss"]
    unresolved = [o for o in operations if o["state"] in UNRESOLVED_OPERATIONS]
    oldest = min((_time(o["created_at"]) for o in unresolved), default=None)
    return {
        "window_days": days,
        "since": (now - timedelta(days=days)).isoformat(),
        "generated_at": now.isoformat(),
        "environment": environment,
        "traffic_class": TRAFFIC.get(environment, environment),
        "truncated": total >= MAX_INTENTS,
        "requests": {
            "total": total,
            "by_status": dict(statuses),
            "fulfilled_rate": _rate(statuses["succeeded"], total),
            "denied_rate": _rate(statuses["denied"], total),
            "needs_input_rate": _rate(statuses["needs_input"], total),
            "failed_rate": _rate(statuses["failed"], total),
            "open": statuses["pending_approval"] + statuses["verification_pending"],
        },
        "by_capability": [{"capability": c, "total": sum(n.values()), "by_status": dict(n),
                           "time_to_outcome": percentiles(outcome_seconds.get(c, []))}
                          for c, n in sorted(capabilities.items())],
        "by_agent": [{"principal_id": a, "total": sum(n.values()), "by_status": dict(n)}
                     for a, n in sorted(agents.items(), key=lambda item: -sum(item[1].values()))],
        "reasons": {status: [{"code": code, "count": n} for code, n in counter.most_common(10)]
                    for status, counter in sorted(reasons.items())},
        "approvals": {"waiting": statuses["pending_approval"], "decided": len(approval_wait),
                      "wait": percentiles(approval_wait)},
        "cache": {"hits": hits, "misses": misses, "hit_rate": _rate(hits, hits + misses)},
        "provider": {"operation_failures": kinds["operation.failed"],
                     "verification_pending_events": kinds["verification.pending"],
                     "verification_mismatches": kinds["verification.mismatch"],
                     "unresolved_operations": len(unresolved),
                     "oldest_unresolved_seconds": round((now - oldest).total_seconds(), 3) if oldest else None},
        "daily": [{"date": day, "total": sum(n.values()), "succeeded": n["succeeded"]}
                  for day, n in sorted(daily.items())],
    }
