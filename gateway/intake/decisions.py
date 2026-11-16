"""Tenant-scoped planner decision records for operators. Codes and counts only: no outcome text, no prose.

Stored in the gateway's SQLite store (own table, no migration). The PostgreSQL table is a follow-up for bot 03.
"""
import json
from datetime import datetime, timezone
from uuid import uuid4

from gateway.intake.validation import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS intake_decisions (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, principal_id TEXT NOT NULL, revision INTEGER NOT NULL,
  input_digest TEXT NOT NULL, outcome_kind TEXT NOT NULL, decision TEXT NOT NULL, code TEXT,
  capabilities TEXT NOT NULL, step_kinds TEXT NOT NULL, notices TEXT NOT NULL, citations TEXT NOT NULL,
  planner_id TEXT NOT NULL, planner_version TEXT NOT NULL, evidence_class TEXT NOT NULL,
  model_calls INTEGER NOT NULL, known_cost_micros INTEGER, latency_ms REAL NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS intake_decisions_by_tenant ON intake_decisions (tenant_id, created_at);
"""
LIST_LIMIT = 200


class DecisionLog:
    def __init__(self, store, clock=lambda: datetime.now(timezone.utc)):
        self.store, self.clock = store, clock
        with store.tx() as conn:
            for statement in filter(str.strip, SCHEMA.split(";")):
                conn.execute(statement)

    def record(self, actor, ref, request, proposal, failure_code, latency_ms, *, model_calls=0, known_cost_micros=None):
        if proposal is None:
            decision, code, caps, kinds, notices, citations = "unavailable", failure_code, [], [], [], []
        else:
            decision, notices = proposal.kind, sorted({n.code for n in proposal.notices})
            citations = list(getattr(proposal, "citations", []))
            code = proposal.reason if proposal.kind == "unsupported" else None
            steps = getattr(proposal, "steps", [])
            caps = [s.capability or s.evaluator for s in steps] or (
                [proposal.normalized.capability] if getattr(proposal, "normalized", None) else [])
            kinds = [s.kind for s in steps]
        row = ("dec_" + uuid4().hex[:16], actor.tenant_id, actor.principal_id, request.revision,
               digest(request.model_dump(mode="json")), request.outcome.kind, decision, code, json.dumps(caps),
               json.dumps(kinds), json.dumps(notices), json.dumps(citations), ref.id, ref.version, ref.evidence_class,
               model_calls, known_cost_micros, latency_ms,
               self.clock().isoformat())
        with self.store.tx() as conn:
            conn.execute(f"INSERT INTO intake_decisions VALUES ({','.join('?' * len(row))})", row)

    def list(self, actor, limit: int = 50) -> list[dict]:
        with self.store.tx() as conn:
            rows = conn.execute("SELECT * FROM intake_decisions WHERE tenant_id=? ORDER BY created_at DESC, id DESC"
                                " LIMIT ?", (actor.tenant_id, max(1, min(limit, LIST_LIMIT)))).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item.pop("tenant_id")
            for key in ("capabilities", "step_kinds", "notices", "citations"):
                item[key] = json.loads(item[key])
            result.append(item)
        return result
