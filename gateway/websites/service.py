"""Tenant-scoped website records and persisted, bounded inspection jobs.

The tables live beside the core schema in the same SQLite file but are owned here, so
``gateway/db.py`` (bot 03's slot) is not edited. Every query filters by tenant_id.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
import socket
import threading
import time
from uuid import uuid4

from fastapi import HTTPException

from gateway.websites import catalog, inspection
from gateway.websites.egress import PUBLIC_POLICY, EgressPolicy
from gateway.websites.openapi import SpecError, propose
from gateway.websites.schemas import SCHEMA_VERSION

log = logging.getLogger("gateway.websites")
TERMINAL = ("completed", "interrupted")
SUMMARY_LIMIT = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS websites (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, submitted_url TEXT NOT NULL, normalized_url TEXT NOT NULL,
  origin TEXT NOT NULL, descriptor_url TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
  created_by TEXT NOT NULL, inspected_at TEXT, UNIQUE (tenant_id, normalized_url));
CREATE TABLE IF NOT EXISTS website_inspections (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, website_id TEXT NOT NULL REFERENCES websites(id),
  descriptor_url TEXT, state TEXT NOT NULL, result TEXT, egress_profile TEXT NOT NULL,
  requested_at TEXT NOT NULL, requested_by TEXT NOT NULL, started_at TEXT, completed_at TEXT, report TEXT);
CREATE INDEX IF NOT EXISTS website_inspections_by_tenant ON website_inspections (tenant_id, requested_at);
CREATE INDEX IF NOT EXISTS website_inspections_by_website ON website_inspections (tenant_id, website_id, requested_at);
"""


def _now():
    return datetime.now(timezone.utc)


def _error(status, code, message, headers=None):
    return HTTPException(status, detail={"code": code, "message": message}, headers=headers)


class WebsiteService:
    def __init__(self, store, *, policy: EgressPolicy = PUBLIC_POLICY, implemented_kinds=frozenset(),
                 max_inflight_per_tenant=2, max_per_hour_per_tenant=30, workers=2,
                 resolver=socket.getaddrinfo, page_fetcher=inspection.pinned_fetch,
                 descriptor_fetcher=inspection.descriptor_fetch, clock=_now):
        self.store, self.policy, self.implemented_kinds = store, policy, frozenset(implemented_kinds)
        self.max_inflight, self.max_per_hour = max_inflight_per_tenant, max_per_hour_per_tenant
        self.resolver, self.page_fetcher, self.descriptor_fetcher, self.clock = (
            resolver, page_fetcher, descriptor_fetcher, clock)
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="afi-website")
        self._futures, self._futures_lock, self._closed = set(), threading.Lock(), False
        with store.tx() as conn:
            for statement in filter(str.strip, SCHEMA.split(";")):
                conn.execute(statement)
            # Jobs do not survive a restart; they are reported, never silently resumed.
            self._interrupt(conn, "state IN ('queued', 'running')", ())

    # ---- public operations -------------------------------------------------------------
    def register(self, actor, url: str, descriptor_url: str | None) -> tuple[int, dict]:
        destination = self._destination(url, "invalid_url")
        descriptor = self._destination(descriptor_url, "invalid_descriptor_url").url if descriptor_url else None
        now = self.clock().isoformat()
        with self.store.tx() as conn:
            existing = conn.execute("SELECT * FROM websites WHERE tenant_id=? AND normalized_url=?",
                                    (actor.tenant_id, destination.url)).fetchone()
            if existing is not None:
                if existing["descriptor_url"] != descriptor:
                    raise _error(409, "website_already_registered",
                                 "This website is already registered; request a new inspection to change its descriptor")
                return 200, self._view(conn, actor.tenant_id, existing["id"])
            self._check_limits(conn, actor.tenant_id)
            website_id = "web_" + uuid4().hex[:20]
            conn.execute("INSERT INTO websites (id, tenant_id, submitted_url, normalized_url, origin, descriptor_url,"
                         " status, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
                         (website_id, actor.tenant_id, url, destination.url, inspection.origin_of(destination.url),
                          descriptor, now, actor.principal_id))
            job = self._queue(conn, actor, website_id, descriptor, now)
            view = self._view(conn, actor.tenant_id, website_id)
        self._submit(job)
        return 202, view

    def reinspect(self, actor, website_id: str, descriptor_url: str | None) -> dict:
        descriptor = self._destination(descriptor_url, "invalid_descriptor_url").url if descriptor_url else None
        now = self.clock().isoformat()
        with self.store.tx() as conn:
            website = self._website(conn, actor.tenant_id, website_id)
            descriptor = descriptor or website["descriptor_url"]
            self._check_limits(conn, actor.tenant_id)
            conn.execute("UPDATE websites SET descriptor_url=?, status='queued' WHERE tenant_id=? AND id=?",
                         (descriptor, actor.tenant_id, website_id))
            job = self._queue(conn, actor, website_id, descriptor, now)
            view = self._view(conn, actor.tenant_id, website_id)
        self._submit(job)
        return view

    def get(self, actor, website_id: str) -> dict:
        with self.store.tx() as conn:
            return self._view(conn, actor.tenant_id, website_id)

    def lookup(self, tenant_id: str, website_id: str) -> dict | None:
        """The ``website-inspection/v1`` record for a connection, or None if this tenant has no such website."""
        with self.store.tx() as conn:
            if conn.execute("SELECT 1 FROM websites WHERE tenant_id=? AND id=?", (tenant_id, website_id)).fetchone() is None:
                return None
            return {"schema_version": SCHEMA_VERSION, **self._view(conn, tenant_id, website_id)}

    def wait_idle(self, timeout: float = 30) -> None:
        """Test and walkthrough helper: wait for submitted jobs to finish."""
        with self._futures_lock:
            futures = list(self._futures)
        for future in futures:
            future.result(timeout=timeout)

    def close(self) -> None:
        self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)
        try:
            with self.store.tx() as conn:
                self._interrupt(conn, "state = 'queued'", ())
        except Exception:  # the store may already be closed during interpreter shutdown
            pass

    # ---- internals ---------------------------------------------------------------------
    def _destination(self, value, code):
        try:
            return inspection.parse_destination(value, self.policy)
        except inspection.WebsiteInspectionError as exc:
            raise _error(422, code, exc.message) from None

    def _website(self, conn, tenant_id, website_id):
        row = conn.execute("SELECT * FROM websites WHERE tenant_id=? AND id=?", (tenant_id, website_id)).fetchone()
        if row is None:
            raise _error(404, "website_not_found", "No website with this id exists for this tenant")
        return row

    def _check_limits(self, conn, tenant_id):
        inflight = conn.execute("SELECT COUNT(*) FROM website_inspections WHERE tenant_id=? AND state IN"
                                " ('queued', 'running')", (tenant_id,)).fetchone()[0]
        if inflight >= self.max_inflight:
            raise _error(429, "inspection_limit_reached",
                         f"At most {self.max_inflight} website inspections may run at once for a tenant",
                         {"Retry-After": "5"})
        window = (self.clock() - timedelta(hours=1)).isoformat()
        recent = conn.execute("SELECT requested_at FROM website_inspections WHERE tenant_id=? AND requested_at>?"
                              " ORDER BY requested_at", (tenant_id, window)).fetchall()
        if len(recent) >= self.max_per_hour:
            oldest = datetime.fromisoformat(recent[0]["requested_at"])
            wait = max(1, int((oldest + timedelta(hours=1) - self.clock()).total_seconds()) + 1)
            raise _error(429, "inspection_limit_reached",
                         f"At most {self.max_per_hour} website inspections may be requested per hour for a tenant",
                         {"Retry-After": str(wait)})

    def _queue(self, conn, actor, website_id, descriptor, now):
        job_id = "insp_" + uuid4().hex[:20]
        conn.execute("INSERT INTO website_inspections (id, tenant_id, website_id, descriptor_url, state,"
                     " egress_profile, requested_at, requested_by) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)",
                     (job_id, actor.tenant_id, website_id, descriptor, self.policy.name, now, actor.principal_id))
        return job_id

    def _submit(self, job_id):
        if self._closed:
            return
        future = self._executor.submit(self._run, job_id)
        with self._futures_lock:
            self._futures.add(future)
        future.add_done_callback(lambda f: self._discard(f))

    def _discard(self, future):
        with self._futures_lock:
            self._futures.discard(future)

    def _interrupt(self, conn, where, params):
        now = self.clock().isoformat()
        report = json.dumps({"error": {"code": "inspection_interrupted",
                                       "message": "The inspection stopped before it completed; request it again"}})
        rows = conn.execute(f"SELECT id, tenant_id, website_id FROM website_inspections WHERE {where}", params).fetchall()
        for row in rows:
            conn.execute("UPDATE website_inspections SET state='interrupted', completed_at=?, report=? WHERE id=?",
                         (now, report, row["id"]))
            conn.execute("UPDATE websites SET status='unreachable' WHERE tenant_id=? AND id=? AND status IN"
                         " ('queued', 'inspecting')", (row["tenant_id"], row["website_id"]))

    def _run(self, job_id):
        try:
            with self.store.tx() as conn:
                job = conn.execute("SELECT * FROM website_inspections WHERE id=? AND state='queued'", (job_id,)).fetchone()
                if job is None:
                    return
                website = self._website(conn, job["tenant_id"], job["website_id"])
                conn.execute("UPDATE website_inspections SET state='running', started_at=? WHERE id=?",
                             (self.clock().isoformat(), job_id))
                conn.execute("UPDATE websites SET status='inspecting' WHERE tenant_id=? AND id=?",
                             (job["tenant_id"], job["website_id"]))
            report = self._inspect(website["normalized_url"], job["descriptor_url"])
            with self.store.tx() as conn:
                finished = conn.execute("UPDATE website_inspections SET state='completed', result=?, completed_at=?,"
                                        " report=? WHERE id=? AND state='running'",
                                        (report["result"], self.clock().isoformat(), json.dumps(report), job_id))
                if finished.rowcount != 1:
                    return  # interrupted by a restart while running; keep that outcome
                latest = conn.execute("SELECT id FROM website_inspections WHERE tenant_id=? AND website_id=?"
                                      " ORDER BY requested_at DESC, rowid DESC LIMIT 1",
                                      (job["tenant_id"], job["website_id"])).fetchone()
                if latest["id"] == job_id:  # an older job finishing late must not replace a newer request's status
                    conn.execute("UPDATE websites SET status=?, inspected_at=? WHERE tenant_id=? AND id=?",
                                 (report["result"], self.clock().isoformat(), job["tenant_id"], job["website_id"]))
        except Exception:
            log.exception("website inspection failed", extra={"inspection_id": job_id})
            try:
                with self.store.tx() as conn:
                    self._interrupt(conn, "id = ? AND state IN ('queued', 'running')", (job_id,))
            except Exception:
                pass

    def _inspect(self, url, descriptor_url):
        started = time.monotonic()
        raw = inspection.inspect_website(url, policy=self.policy, resolver=self.resolver, fetcher=self.page_fetcher)
        analysis = self._analyze(descriptor_url) if descriptor_url else None
        candidates, result, actions = catalog.match(raw, analysis, self.implemented_kinds)
        observations, not_performed = [], []
        for check in raw["checks"]:
            if check["status"] == "not_tested":
                not_performed.append({"check": check["check"], "reason": check["code"]})
            else:
                observations.append({"source": raw["normalized_url"], "check": check["check"],
                                     "outcome": check["status"], "code": check["code"]})
        if analysis:
            observations.append({"source": analysis["url"], "check": "descriptor_analysis",
                                 "outcome": "passed" if analysis["status"] == "analyzed" else "failed",
                                 "code": analysis["error"]["code"] if analysis["error"] else "proposal_only"})
        else:
            not_performed.append({"check": "descriptor_analysis", "reason": "no_operator_supplied_descriptor"})
        not_performed.append({"check": "website_ownership", "reason": "public_inspection_cannot_prove_ownership"})
        if raw["declared_descriptors"]:
            not_performed.append({"check": "declared_descriptor_fetch", "reason": "page_declared_links_are_not_fetched"})
        return {"result": result, "duration_ms": round((time.monotonic() - started) * 1000),
                "final_url": raw["normalized_url"] if raw["reachable"] else None,
                "final_origin": raw["origin"], "http_status": raw["http_status"], "redirect_count": raw["redirect_count"],
                "content_truncated": raw["content_truncated"], "content_sample_bytes": raw["content_sample_bytes"],
                "title": raw["title"], "description": raw["description"], "observations": observations,
                "platform_hints": raw["platform_hints"], "declared_descriptors": raw["declared_descriptors"],
                "descriptor_analysis": analysis, "integration_candidates": candidates,
                "tests_not_performed": not_performed, "error": raw["error"], "next_actions": actions}

    def _analyze(self, url):
        analysis = {"kind": "openapi", "url": url, "final_url": None, "status": "fetch_failed", "proposal_only": True}
        try:
            document = inspection.fetch_descriptor(url, policy=self.policy, resolver=self.resolver,
                                                   fetcher=self.descriptor_fetcher)
            analysis["final_url"] = document.final_url
            proposal = propose(document.body)
        except inspection.WebsiteInspectionError as exc:
            analysis["error"] = {"code": exc.code, "message": exc.message}
            return analysis
        except SpecError as exc:
            analysis.update(status="rejected", error={"code": "descriptor_rejected", "message": str(exc)[:200]})
            return analysis
        analysis.update(status="analyzed", title=proposal.title, spec_version=proposal.spec_version[:20],
                        declared_base_url=proposal.base_url, endpoint_count=proposal.endpoint_count,
                        external_refs_ignored=proposal.external_refs_ignored,
                        matches=[vars(m) for m in proposal.matches], guarantees=proposal.guarantees,
                        missing=proposal.missing, write=proposal.write, ignored=proposal.ignored[:50], error=None)
        return analysis

    def _inspection_view(self, row):
        report = json.loads(row["report"]) if row["report"] else {}
        return {"id": row["id"], "website_id": row["website_id"], "state": row["state"], "result": row["result"],
                "egress_profile": row["egress_profile"], "requested_at": row["requested_at"],
                "requested_by": row["requested_by"], "started_at": row["started_at"],
                "completed_at": row["completed_at"], "duration_ms": report.get("duration_ms"),
                **{k: v for k, v in report.items() if k not in ("result", "duration_ms")}}

    def _view(self, conn, tenant_id, website_id):
        website = self._website(conn, tenant_id, website_id)
        rows = conn.execute("SELECT * FROM website_inspections WHERE tenant_id=? AND website_id=?"
                            " ORDER BY requested_at DESC, rowid DESC LIMIT ?",
                            (tenant_id, website_id, SUMMARY_LIMIT)).fetchall()
        return {"id": website["id"], "submitted_url": website["submitted_url"],
                "normalized_url": website["normalized_url"], "origin": website["origin"],
                "descriptor_url": website["descriptor_url"], "status": website["status"],
                "created_at": website["created_at"], "created_by": website["created_by"],
                "inspected_at": website["inspected_at"],
                "latest_inspection": self._inspection_view(rows[0]) if rows else None,
                "inspections": [{"id": r["id"], "state": r["state"], "result": r["result"],
                                 "requested_at": r["requested_at"], "completed_at": r["completed_at"]} for r in rows]}
