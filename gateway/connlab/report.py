"""Redacted lab and connection reports.

Reports carry references, versions, check outcomes, intent/operation ids and receipt
evidence. They never carry credential values or references; a final pass replaces any
provisioned secret value that slipped into a field and counts the redactions.
"""
import json

NOT_MEASURED = "not_measured"


def redact(value, secrets: list[str]) -> dict:
    text = json.dumps(value, sort_keys=True)
    count = 0
    for secret in sorted(set(s for s in secrets if s), key=len, reverse=True):
        needle = json.dumps(secret)[1:-1]  # the secret as it appears inside the serialized report
        count += text.count(needle)
        text = text.replace(needle, "[redacted]")
    out = json.loads(text)
    out["redactions"] = count
    return out


def check_summary(run: dict | None) -> dict | None:
    if run is None:
        return None
    results = run["results"]
    return {"id": run["id"], "status": run["status"], "connection_revision": run["connection_revision"],
            "finished_at": run["finished_at"], "mutating": run["mutating"],
            "provider_calls": run["observed"].get("provider_calls"),
            "http_methods": run["observed"].get("methods"),
            "passed": [r["name"] for r in results if r["status"] == "passed"],
            "failed": [{"name": r["name"], "code": r["code"]} for r in results if r["status"] == "failed"],
            "warnings": [{"name": r["name"], "code": r["code"]} for r in results if r["status"] == "warning"],
            "skipped": [{"name": r["name"], "code": r["code"]} for r in results if r["status"] == "skipped"]}


def next_steps(run: dict) -> list[str]:
    status = run["status"]
    if status == "verification_pending":
        return ["Reconcile the intent (POST /v1/intents/{id}/reconcile); do not resubmit the action."]
    if status == "planned":
        return ["Review the plan; approve it with mode=execute and the same plan_hash, or leave it to expire."]
    if status == "refused":
        return [f"Resolve {run['error']['code']} and run the lab again."]
    return []


def run_report(run: dict, connection: dict, check_run: dict | None, secrets: list[str]) -> dict:
    report = {
        "kind": "lab_run_report", "run_id": run["id"], "created_at": run["created_at"],
        "finished_at": run.get("finished_at"), "actor_id": run["actor_id"], "mode": run["mode"],
        "environment": run["environment"], "test_only": run["environment"] != "live",
        "website": connection["website"], "connection": {"id": connection["id"], "revision": run["connection_revision"],
                                                         "current_revision": connection["revision"],
                                                         "state": connection["state"]},
        "account_id": run.get("account_id"), "adapter": run["adapter"], "policy_version": run.get("policy_version"),
        "capability": run.get("capability"), "preset": run.get("preset"),
        "request": {"capability": run.get("capability"), "input_keys": sorted((run.get("input") or {}).keys()),
                    "customer_ref": run.get("customer_ref")},
        "status": run["status"], "error": run.get("error"),
        "intent": run.get("intent"), "plan": run.get("plan"), "operation_id": run.get("operation_id"),
        "receipt": run.get("receipt"), "verification": run.get("verification"),
        "bound_connector": run.get("bound_connector"),
        "provider_effects": {"gateway_verified_operations": run.get("gateway_verified_operations", 0),
                             "provider_write_count": NOT_MEASURED,
                             "note": "The gateway does not read the provider ledger; count it independently."},
        "cost": NOT_MEASURED, "latency_ms": run.get("latency_ms", NOT_MEASURED),
        "checks": check_summary(check_run), "uncertainty": run.get("uncertainty"),
        "next_steps": next_steps(run)}
    return redact(report, secrets)


def connection_report(connection: dict, check_run: dict | None, runs: list[dict], events: list[dict],
                      secrets: list[str]) -> dict:
    report = {
        "kind": "connection_report", "connection": {k: connection[k] for k in (
            "id", "website", "adapter", "environment", "provider", "source", "state", "state_reason", "revision",
            "account", "expected_account_id", "credential", "created_at", "updated_at")},
        "test_only": connection["environment"] != "live",
        "readiness": connection["readiness"], "checks": check_summary(check_run),
        "runs": [{"id": r["id"], "mode": r["mode"], "capability": r.get("capability"), "status": r["status"],
                  "connection_revision": r["connection_revision"], "intent_id": (r.get("intent") or {}).get("id"),
                  "operation_id": r.get("operation_id"), "receipt_id": (r.get("receipt") or {}).get("id"),
                  "error": (r.get("error") or {}).get("code"), "at": r["created_at"]} for r in runs],
        "events": [{"type": e["type"], "actor_id": e["actor_id"], "revision": e["revision"], "at": e["at"]}
                   for e in events],
        "provider_effects": {"gateway_verified_operations": len({r["operation_id"] for r in runs
                                                                  if r.get("operation_id") and r["status"] == "verified"}),
                             "provider_write_count": NOT_MEASURED},
        "cost": NOT_MEASURED}
    return redact(report, secrets)
