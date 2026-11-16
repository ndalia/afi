"""Tenant-scoped website records and persisted, bounded inspection jobs.

Storage is a repository (``repository.py`` for the SQLite demo, ``postgres.py`` for the ledger); every
statement is scoped to the actor's tenant.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging
import socket
import threading
import time
from uuid import uuid4

from fastapi import HTTPException

from gateway.websites import catalog, inspection
from gateway.websites.egress import PUBLIC_POLICY, EgressPolicy
from gateway.websites.openapi import SpecError, propose
from gateway.websites.repository import SqliteWebsiteRepository
from gateway.websites.schemas import SCHEMA_VERSION

log = logging.getLogger("gateway.websites")
TERMINAL = ("completed", "interrupted")
SUMMARY_LIMIT = 20
# Longer than one inspection's page and descriptor budgets. The owning process renews its jobs' leases while
# they wait or run, so a lapsed lease means that process stopped.
LEASE = timedelta(minutes=2)
RENEW_EVERY = LEASE / 4
INTERRUPTED = {"error": {"code": "inspection_interrupted",
                         "message": "The inspection stopped before it completed; request it again"}}



def _now():
    return datetime.now(timezone.utc)


def _error(status, code, message, headers=None):
    return HTTPException(status, detail={"code": code, "message": message}, headers=headers)


class WebsiteService:
    def __init__(self, store, *, policy: EgressPolicy = PUBLIC_POLICY, implemented_kinds=frozenset(),
                 max_inflight_per_tenant=2, max_per_hour_per_tenant=30, workers=2,
                 resolver=socket.getaddrinfo, page_fetcher=inspection.pinned_fetch,
                 descriptor_fetcher=inspection.descriptor_fetch, clock=_now, lease=LEASE, renew_every=RENEW_EVERY):
        """``store`` is the SQLite demo ``Store`` or a website repository such as ``PostgresWebsiteRepository``."""
        self.repo = store if hasattr(store, "recover") else SqliteWebsiteRepository(store)
        self.policy, self.implemented_kinds = policy, frozenset(implemented_kinds)
        self.max_inflight, self.max_per_hour = max_inflight_per_tenant, max_per_hour_per_tenant
        self.resolver, self.page_fetcher, self.descriptor_fetcher, self.clock = (
            resolver, page_fetcher, descriptor_fetcher, clock)
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="afi-website")
        self._futures, self._futures_lock, self._closed = set(), threading.Lock(), False
        self._owned = {}  # job id -> tenant id, for jobs this process submitted and has not finished
        self.lease, self._stop = lease, threading.Event()
        self.repo.recover(self.clock(), INTERRUPTED)
        self._renewer = None
        if self.repo.leases and renew_every:
            self._renewer = threading.Thread(target=self._renew_loop, args=(renew_every.total_seconds(),),
                                             name="afi-website-leases", daemon=True)
            self._renewer.start()

    # ---- public operations -------------------------------------------------------------
    def register(self, actor, url: str, descriptor_url: str | None) -> tuple[int, dict]:
        destination = self._destination(url, "invalid_url")
        descriptor = self._destination(descriptor_url, "invalid_descriptor_url").url if descriptor_url else None
        now = self.clock()
        with self.repo.tx(actor.tenant_id) as tx:
            tx.lock_limits()
            existing = tx.website_by_url(destination.url)
            if existing is not None:
                if existing["descriptor_url"] != descriptor:
                    raise _error(409, "website_already_registered",
                                 "This website is already registered; request a new inspection to change its descriptor")
                return 200, self._view(tx, existing["id"])
            self._check_limits(tx)
            website_id = "web_" + uuid4().hex[:20]
            tx.insert_website({"id": website_id, "submitted_url": url, "normalized_url": destination.url,
                               "origin": inspection.origin_of(destination.url), "descriptor_url": descriptor,
                               "status": "queued", "created_at": now, "created_by": actor.principal_id})
            job = self._queue(tx, actor, website_id, descriptor, now)
            view = self._view(tx, website_id)
        self._submit(actor.tenant_id, job)
        return 202, view

    def reinspect(self, actor, website_id: str, descriptor_url: str | None) -> dict:
        descriptor = self._destination(descriptor_url, "invalid_descriptor_url").url if descriptor_url else None
        now = self.clock()
        with self.repo.tx(actor.tenant_id) as tx:
            tx.lock_limits()
            website = self._website(tx, website_id, for_update=True)
            descriptor = descriptor or website["descriptor_url"]
            self._check_limits(tx)
            tx.set_website(website_id, status="queued", descriptor_url=descriptor)
            job = self._queue(tx, actor, website_id, descriptor, now)
            view = self._view(tx, website_id)
        self._submit(actor.tenant_id, job)
        return view

    def get(self, actor, website_id: str) -> dict:
        with self.repo.tx(actor.tenant_id) as tx:
            tx.expire(self.clock(), INTERRUPTED)
            return self._view(tx, website_id)

    def lookup(self, tenant_id: str, website_id: str) -> dict | None:
        """The ``website-inspection/v1`` record for a connection, or None if this tenant has no such website."""
        with self.repo.tx(tenant_id) as tx:
            if tx.website(website_id) is None:
                return None
            return {"schema_version": SCHEMA_VERSION, **self._view(tx, website_id)}

    def wait_idle(self, timeout: float = 30) -> None:
        """Test and walkthrough helper: wait for submitted jobs to finish."""
        with self._futures_lock:
            futures = list(self._futures)
        for future in futures:
            future.result(timeout=timeout)

    def renew_leases(self) -> None:
        """Keep this process's queued and running jobs from being reported interrupted by other processes."""
        with self._futures_lock:
            owned = dict(self._owned)
        by_tenant = {}
        for job_id, tenant_id in owned.items():
            by_tenant.setdefault(tenant_id, []).append(job_id)
        for tenant_id, job_ids in by_tenant.items():
            try:
                with self.repo.tx(tenant_id) as tx:
                    tx.renew(sorted(job_ids), self.lease)
            except Exception:
                log.exception("website inspection lease renewal failed", extra={"tenant_id": tenant_id})

    def close(self) -> None:
        self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._stop.set()
        if self._renewer is not None:
            self._renewer.join()
        try:
            with self._futures_lock:
                queued, self._owned = dict(self._owned), {}  # running jobs have finished; these never started
            for job_id, tenant_id in queued.items():
                with self.repo.tx(tenant_id) as tx:
                    job = tx.unfinished(job_id)
                    if job is not None:
                        tx.interrupt(job_id, job["website_id"], self.clock(), INTERRUPTED, states=("queued",))
        except Exception:  # the store may already be closed during interpreter shutdown
            pass

    # ---- internals ---------------------------------------------------------------------
    def _destination(self, value, code):
        try:
            return inspection.parse_destination(value, self.policy)
        except inspection.WebsiteInspectionError as exc:
            raise _error(422, code, exc.message) from None

    def _website(self, tx, website_id, *, for_update=False):
        row = tx.website(website_id, for_update=for_update)
        if row is None:
            raise _error(404, "website_not_found", "No website with this id exists for this tenant")
        return row

    def _check_limits(self, tx):
        """Runs under ``tx.lock_limits()``, so concurrent requests for one tenant are counted one at a time."""
        now = self.clock()
        tx.expire(now, INTERRUPTED)
        if tx.inflight() >= self.max_inflight:
            raise _error(429, "inspection_limit_reached",
                         f"At most {self.max_inflight} website inspections may run at once for a tenant",
                         {"Retry-After": "5"})
        recent = tx.requested_since(now - timedelta(hours=1))
        if len(recent) >= self.max_per_hour:
            oldest = datetime.fromisoformat(recent[0])
            wait = max(1, int((oldest + timedelta(hours=1) - now).total_seconds()) + 1)
            raise _error(429, "inspection_limit_reached",
                         f"At most {self.max_per_hour} website inspections may be requested per hour for a tenant",
                         {"Retry-After": str(wait)})

    def _queue(self, tx, actor, website_id, descriptor, now):
        job_id = "insp_" + uuid4().hex[:20]
        tx.insert_inspection({"id": job_id, "website_id": website_id, "descriptor_url": descriptor, "state": "queued",
                              "egress_profile": self.policy.name, "requested_at": now,
                              "requested_by": actor.principal_id}, self.lease)
        return job_id

    def _submit(self, tenant_id, job_id):
        if self._closed:
            return
        with self._futures_lock:
            self._owned[job_id] = tenant_id
        future = self._executor.submit(self._run, tenant_id, job_id)
        with self._futures_lock:
            self._futures.add(future)
        future.add_done_callback(lambda f: self._discard(f))

    def _discard(self, future):
        with self._futures_lock:
            self._futures.discard(future)

    def _renew_loop(self, interval):
        while not self._stop.wait(interval):
            self.renew_leases()

    def _run(self, tenant_id, job_id):
        try:
            self._execute(tenant_id, job_id)
        finally:
            with self._futures_lock:
                self._owned.pop(job_id, None)

    def _execute(self, tenant_id, job_id):
        try:
            with self.repo.tx(tenant_id) as tx:
                queued = tx.unfinished(job_id)
                if queued is None or queued["state"] != "queued":
                    return
                # Website row before inspection row, the lock order every writer follows.
                website = self._website(tx, queued["website_id"], for_update=True)
                now = self.clock()
                job = tx.start(job_id, now, self.lease)
                if job is None:
                    return
                tx.set_website(job["website_id"], status="inspecting")
            report = self._inspect(website["normalized_url"], job["descriptor_url"])
            with self.repo.tx(tenant_id) as tx:
                # The website row lock orders this against a concurrent re-inspection of the same website.
                self._website(tx, job["website_id"], for_update=True)
                if not tx.complete(job_id, report["result"], report, self.clock()):
                    return  # interrupted (restart or lapsed lease) while running; keep that outcome
                latest = tx.inspections(job["website_id"], 1)[0]
                if latest["id"] == job_id:  # an older job finishing late must not replace a newer request's status
                    tx.set_website(job["website_id"], status=report["result"], inspected_at=self.clock())
        except Exception:
            log.exception("website inspection failed", extra={"inspection_id": job_id})
            try:
                with self.repo.tx(tenant_id) as tx:
                    job = tx.unfinished(job_id)
                    if job is not None:
                        tx.interrupt(job_id, job["website_id"], self.clock(), INTERRUPTED)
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
        report = row["report"] or {}
        return {"id": row["id"], "website_id": row["website_id"], "state": row["state"], "result": row["result"],
                "egress_profile": row["egress_profile"], "requested_at": row["requested_at"],
                "requested_by": row["requested_by"], "started_at": row["started_at"],
                "completed_at": row["completed_at"], "duration_ms": report.get("duration_ms"),
                **{k: v for k, v in report.items() if k not in ("result", "duration_ms")}}

    def _view(self, tx, website_id):
        website = self._website(tx, website_id)
        rows = tx.inspections(website_id, SUMMARY_LIMIT)
        return {"id": website["id"], "submitted_url": website["submitted_url"],
                "normalized_url": website["normalized_url"], "origin": website["origin"],
                "descriptor_url": website["descriptor_url"], "status": website["status"],
                "created_at": website["created_at"], "created_by": website["created_by"],
                "inspected_at": website["inspected_at"],
                "latest_inspection": self._inspection_view(rows[0]) if rows else None,
                "inspections": [{"id": r["id"], "state": r["state"], "result": r["result"],
                                 "requested_at": r["requested_at"], "completed_at": r["completed_at"]} for r in rows]}
