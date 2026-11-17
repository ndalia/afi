"""Tenant- and audience-scoped business knowledge: sources, revisions, retrieval and policy drafts.

Tables live beside the core schema in the same SQLite file but are owned here (as gateway/websites
does), so gateway/db.py is not edited. Every query filters by tenant_id. Executable policy is not
stored here: a policy draft is published only through ``Engine.patch_policy``, which versions it
and so invalidates approvals bound to the previous version.
"""
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import json
import re
import socket
import threading
from uuid import uuid4

from fastapi import HTTPException

from gateway.identity.context import OperatorPermission
from gateway.knowledge import extract
from gateway.knowledge.schemas import (MAX_CONTEXT_CHARS, AuthoritativeLookup, Citation, Conflict, KnowledgeContext,
                                       NextStep, Passage, PolicyDraftCreate, RetrievalRequest, SourceCreate,
                                       SourceRevisionRef)
from gateway.models import PolicyPatch
from gateway.websites import inspection
from gateway.websites.egress import PUBLIC_POLICY, EgressPolicy

SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_sources (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, category TEXT NOT NULL,
  audience TEXT NOT NULL, website_id TEXT, url TEXT, document_name TEXT, owner TEXT NOT NULL, state TEXT NOT NULL,
  max_age_seconds INTEGER NOT NULL, published_revision_id TEXT, latest_revision_id TEXT, created_at TEXT NOT NULL,
  revoked_at TEXT, revoked_by TEXT, revoke_reason TEXT);
CREATE TABLE IF NOT EXISTS knowledge_revisions (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
  number INTEGER NOT NULL, state TEXT NOT NULL, content_sha256 TEXT, title TEXT, text TEXT, retrieved_at TEXT NOT NULL,
  final_url TEXT, document_name TEXT, char_count INTEGER NOT NULL, instruction_like_lines INTEGER NOT NULL, suggested TEXT, error TEXT,
  created_at TEXT NOT NULL, created_by TEXT NOT NULL, published_at TEXT, published_by TEXT,
  UNIQUE (tenant_id, source_id, number));
CREATE TABLE IF NOT EXISTS knowledge_passages (
  tenant_id TEXT NOT NULL, source_id TEXT NOT NULL, revision_id TEXT NOT NULL, passage INTEGER NOT NULL,
  audience TEXT NOT NULL, category TEXT NOT NULL, text TEXT NOT NULL, terms TEXT NOT NULL,
  PRIMARY KEY (tenant_id, revision_id, passage));
CREATE INDEX IF NOT EXISTS knowledge_passages_by_scope ON knowledge_passages (tenant_id, audience, category);
CREATE TABLE IF NOT EXISTS knowledge_policy_drafts (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, state TEXT NOT NULL, based_on_policy_version INTEGER NOT NULL,
  fields TEXT NOT NULL, source_revision_id TEXT, note TEXT, created_at TEXT NOT NULL, created_by TEXT NOT NULL,
  published_at TEXT, published_by TEXT, published_policy_version INTEGER, publishing_at TEXT, publishing_by TEXT);
CREATE TABLE IF NOT EXISTS knowledge_events (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, kind TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL,
  source_id TEXT, revision_id TEXT, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS knowledge_events_by_tenant ON knowledge_events (tenant_id, at);
CREATE TABLE IF NOT EXISTS knowledge_index (tenant_id TEXT PRIMARY KEY, version INTEGER NOT NULL);
"""
# Columns added after the first release of these tables; added in place to existing local databases.
ADDED_COLUMNS = {"knowledge_revisions": ("document_name",),
                 "knowledge_policy_drafts": ("publishing_at", "publishing_by")}
REVISION_LIMIT = 20
EVENT_LIMIT = 100
CACHE_SECONDS = 60
CACHE_ENTRIES = 256
# A policy-draft publish still marked `publishing` after this long is presumed interrupted and reconciled.
PUBLISH_LEASE_SECONDS = 30
HTML_TYPES = ("text/html", "application/xhtml+xml")
TEXT_TYPES = ("text/plain", "text/markdown")
_ORDER = re.compile(r"\bord_[A-Za-z0-9_]+\b|\border(?:s|ed)?\b|\bpurchase\b|\bparcel\b|\bpackage\b", re.I)
_POLICY_TOPICS = {"return_window_days", "return_fee_cents"}


def _now():
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _error(status, code, message):
    return HTTPException(status, detail={"code": code, "message": message})


def audiences(actor) -> tuple[str, ...]:
    """Agents act for customers and see customer material; operators with viewer also see operator material."""
    if actor.role == "operator" and OperatorPermission.VIEWER in actor.permissions:
        return ("customer", "operator")
    if actor.role == "agent":
        return ("customer",)
    raise _error(403, "knowledge_audience_denied", "This credential cannot read business knowledge")


class KnowledgeService:
    def __init__(self, store, engine, websites, *, policy: EgressPolicy = PUBLIC_POLICY,
                 resolver=socket.getaddrinfo, page_fetcher=inspection.pinned_fetch, clock=_now):
        self.store, self.engine, self.websites = store, engine, websites
        self.policy, self.resolver, self.clock = policy, resolver, clock
        self.page_fetcher = partial(page_fetcher, accept=inspection.HTML_ACCEPT, max_body=inspection.MAX_BODY)
        self._cache: dict[tuple, tuple[float, dict]] = {}  # key -> (valid until, context)
        self._cache_lock = threading.Lock()
        self.cache_hits = 0
        with store.tx() as conn:
            for statement in filter(str.strip, SCHEMA.split(";")):
                conn.execute(statement)
            for table, columns in ADDED_COLUMNS.items():
                present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for column in columns:
                    if column not in present:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    # ---- sources -----------------------------------------------------------------------
    def page_candidates(self, actor, website_id: str, url: str) -> dict:
        from gateway.knowledge.discovery import discover
        website = self.websites.lookup(actor.tenant_id, website_id)
        if website is None:
            raise _error(404, "website_not_found", "No such website in this tenant")
        approved = self._approved_url(url, website["origin"])
        try:
            return discover(approved, website["origin"], policy=self.policy, resolver=self.resolver,
                            fetcher=self.page_fetcher)
        except inspection._TRANSPORT_ERRORS as exc:
            return {"url": approved, "candidates": [], "sampled_bytes": 0, "sample_truncated": False,
                    "error": inspection._safe_error(exc)}

    def create_source(self, actor, body: SourceCreate) -> dict:
        website, url, document = None, None, None
        if body.kind == "website_page":
            if body.document is not None or not body.website_id or not body.url:
                raise _error(422, "invalid_source", "A website_page source needs website_id and url, and no document")
            website = self.websites.lookup(actor.tenant_id, body.website_id)
            if website is None:
                raise _error(404, "website_not_found", "No such website in this tenant")
            url = self._approved_url(body.url, website["origin"])
        else:
            if body.document is None or body.website_id or body.url:
                raise _error(422, "invalid_source", "A document source needs a document, and no website_id or url")
            document = body.document
        now = _iso(self.clock())
        source_id = "ks_" + uuid4().hex[:16]
        with self.store.tx() as conn:
            conn.execute("INSERT INTO knowledge_sources (id, tenant_id, kind, title, category, audience, website_id, url,"
                         " document_name, owner, state, max_age_seconds, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (source_id, actor.tenant_id, body.kind, body.title, body.category, body.audience,
                          body.website_id, url, document.name if document else None, actor.principal_id, "draft",
                          body.max_age_seconds, now))
            self._event(conn, actor, "source.created", source_id, None,
                        {"kind": body.kind, "audience": body.audience, "category": body.category, "url": url})
        self._ingest(actor, source_id, document, body.html_budget)
        return self.get_source(actor, source_id)

    def refresh_source(self, actor, source_id: str, document, html_budget="standard") -> dict:
        with self.store.tx() as conn:
            source = self._source(conn, actor.tenant_id, source_id)
        if source["state"] == "revoked":
            raise _error(409, "source_revoked", "A revoked source cannot be refreshed; register a new source")
        if (source["kind"] == "document") != (document is not None):
            raise _error(422, "invalid_source", "Document sources refresh with a document; website pages without one")
        self._ingest(actor, source_id, document, html_budget)
        return self.get_source(actor, source_id)

    def publish_revision(self, actor, source_id: str, revision_id: str, expected: str | None) -> dict:
        now = _iso(self.clock())
        with self.store.tx() as conn:
            source = self._source(conn, actor.tenant_id, source_id)
            revision = self._revision(conn, actor.tenant_id, source_id, revision_id)
            if source["state"] == "revoked":
                raise _error(409, "source_revoked", "A revoked source cannot be republished")
            if revision["state"] != "preview":
                raise _error(409, "revision_not_previewable", f"Only a preview can be published (this one is {revision['state']})")
            if source["published_revision_id"] != expected:
                raise _error(409, "published_revision_conflict", "Another revision was published; reload the source")
            if source["published_revision_id"]:
                conn.execute("UPDATE knowledge_revisions SET state='superseded' WHERE tenant_id=? AND id=?",
                             (actor.tenant_id, source["published_revision_id"]))
            conn.execute("DELETE FROM knowledge_passages WHERE tenant_id=? AND source_id=?", (actor.tenant_id, source_id))
            conn.execute("UPDATE knowledge_revisions SET state='published', published_at=?, published_by=? "
                         "WHERE tenant_id=? AND id=?", (now, actor.principal_id, actor.tenant_id, revision_id))
            conn.execute("UPDATE knowledge_sources SET state='published', published_revision_id=?,"
                         " document_name=COALESCE(?, document_name) WHERE tenant_id=? AND id=?",
                         (revision_id, revision["document_name"], actor.tenant_id, source_id))
            for number, text in enumerate(extract.passages(revision["text"] or ""), 1):
                conn.execute("INSERT INTO knowledge_passages VALUES (?,?,?,?,?,?,?,?)",
                             (actor.tenant_id, source_id, revision_id, number, source["audience"], source["category"],
                              text, " ".join(sorted(extract.terms(text)))))
            self._bump(conn, actor.tenant_id)
            self._event(conn, actor, "revision.published", source_id, revision_id,
                        {"previous_revision_id": source["published_revision_id"]})
        return self.get_source(actor, source_id)

    def revoke_source(self, actor, source_id: str, reason: str) -> dict:
        now = _iso(self.clock())
        with self.store.tx() as conn:
            source = self._source(conn, actor.tenant_id, source_id)
            if source["state"] != "revoked":
                conn.execute("DELETE FROM knowledge_passages WHERE tenant_id=? AND source_id=?", (actor.tenant_id, source_id))
                conn.execute("UPDATE knowledge_revisions SET state='revoked', text=NULL WHERE tenant_id=? AND source_id=?"
                             " AND state IN ('preview', 'published', 'superseded')", (actor.tenant_id, source_id))
                conn.execute("UPDATE knowledge_sources SET state='revoked', published_revision_id=NULL, revoked_at=?,"
                             " revoked_by=?, revoke_reason=? WHERE tenant_id=? AND id=?",
                             (now, actor.principal_id, reason, actor.tenant_id, source_id))
                self._bump(conn, actor.tenant_id)
                self._event(conn, actor, "source.revoked", source_id, None, {"reason": reason})
        self._evict(actor.tenant_id)
        return self.get_source(actor, source_id)

    def get_source(self, actor, source_id: str) -> dict:
        with self.store.tx() as conn:
            return self._source_view(conn, self._source(conn, actor.tenant_id, source_id))

    def list_sources(self, actor, website_id=None, url=None, audience=None, category=None) -> dict:
        sql = "SELECT * FROM knowledge_sources WHERE tenant_id=?"
        params = [actor.tenant_id]
        if website_id is not None or url is not None:
            website = self.websites.lookup(actor.tenant_id, website_id) if website_id else None
            if website is None:
                raise _error(404, "website_not_found", "No such website in this tenant")
            approved = self._approved_url(url, website["origin"])
            sql += " AND website_id=? AND url=? AND state!='revoked'"
            params += [website_id, approved]
        if audience:
            sql += " AND audience=?"
            params.append(audience)
        if category:
            sql += " AND category=?"
            params.append(category)
        with self.store.tx() as conn:
            rows = conn.execute(sql + " ORDER BY created_at DESC, rowid DESC LIMIT 200", params).fetchall()
            return {"sources": [self._source_view(conn, row) for row in rows]}

    def get_revision(self, actor, source_id: str, revision_id: str) -> dict:
        with self.store.tx() as conn:
            source = self._source(conn, actor.tenant_id, source_id)
            row = self._revision(conn, actor.tenant_id, source_id, revision_id)
            return {**self._revision_view(row, source["max_age_seconds"]), "text": row["text"]}

    def events(self, actor) -> dict:
        with self.store.tx() as conn:
            rows = conn.execute("SELECT * FROM knowledge_events WHERE tenant_id=? ORDER BY at DESC, rowid DESC LIMIT ?",
                                (actor.tenant_id, EVENT_LIMIT)).fetchall()
        return {"events": [{"id": r["id"], "kind": r["kind"], "at": r["at"], "actor": r["actor"],
                            "source_id": r["source_id"], "revision_id": r["revision_id"],
                            "data": json.loads(r["data"])} for r in rows]}

    # ---- policy drafts -----------------------------------------------------------------
    def create_policy_draft(self, actor, body: PolicyDraftCreate) -> dict:
        fields = body.fields.model_dump(exclude_none=True)
        if not fields:
            raise _error(422, "empty_policy_draft", "A policy draft must change at least one field")
        now = _iso(self.clock())
        draft_id = "kpd_" + uuid4().hex[:16]
        with self.store.tx() as conn:
            if body.source_revision_id is not None and conn.execute(
                    "SELECT 1 FROM knowledge_revisions WHERE tenant_id=? AND id=?",
                    (actor.tenant_id, body.source_revision_id)).fetchone() is None:
                raise _error(404, "revision_not_found", "No such source revision in this tenant")
            conn.execute("INSERT INTO knowledge_policy_drafts (id, tenant_id, state, based_on_policy_version, fields,"
                         " source_revision_id, note, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                         (draft_id, actor.tenant_id, "draft", body.based_on_policy_version, json.dumps(fields),
                          body.source_revision_id, body.note, now, actor.principal_id))
            self._event(conn, actor, "policy_draft.created", None, body.source_revision_id,
                        {"draft_id": draft_id, "fields": fields})
        return self.get_policy_draft(actor, draft_id)

    def publish_policy_draft(self, actor, draft_id: str) -> dict:
        draft = self.get_policy_draft(actor, draft_id)
        if draft["state"] != "draft":
            raise _error(409, "policy_draft_not_open", f"This draft is {draft['state']}")
        # The publish intent is recorded before the engine write, so a crash between the two is reconciled
        # from the engine's policy instead of leaving a published policy with no link to its draft.
        claimed_at = _iso(self.clock())
        with self.store.tx() as conn:
            claimed = conn.execute("UPDATE knowledge_policy_drafts SET state='publishing', publishing_at=?, publishing_by=?"
                                   " WHERE tenant_id=? AND id=? AND state='draft'",
                                   (claimed_at, actor.principal_id, actor.tenant_id, draft_id)).rowcount
            if claimed:
                self._event(conn, actor, "policy_draft.publishing", None, None,
                            {"draft_id": draft_id, "target_policy_version": draft["based_on_policy_version"] + 1})
        if not claimed:
            raise _error(409, "policy_draft_not_open", f"This draft is {self.get_policy_draft(actor, draft_id)['state']}")
        patch = PolicyPatch(version=draft["based_on_policy_version"], **draft["fields"])
        try:
            policy = self.engine.patch_policy(actor, patch)
        except HTTPException as exc:
            stale = exc.status_code == 409
            with self.store.tx() as conn:
                if conn.execute("UPDATE knowledge_policy_drafts SET state=?, publishing_at=NULL, publishing_by=NULL"
                                " WHERE tenant_id=? AND id=? AND state='publishing' AND publishing_at=?",
                                ("stale" if stale else "draft", actor.tenant_id, draft_id, claimed_at)).rowcount:
                    self._event(conn, actor, "policy_draft.stale" if stale else "policy_draft.publish_failed", None, None,
                                {"draft_id": draft_id, "error": (exc.detail or {}).get("code")
                                 if isinstance(exc.detail, dict) else None})
            raise
        with self.store.tx() as conn:
            self._mark_published(conn, actor, draft_id, policy["version"], _iso(self.clock()), actor.principal_id,
                                 claimed_at, recovered=False)
        self._evict(actor.tenant_id)
        return self.get_policy_draft(actor, draft_id)

    def _mark_published(self, conn, actor, draft_id, version, at, by, claimed_at, *, recovered):
        updated = conn.execute("UPDATE knowledge_policy_drafts SET state='published', published_at=?, published_by=?,"
                               " published_policy_version=? WHERE tenant_id=? AND id=? AND state='publishing'"
                               " AND publishing_at=?", (at, by, version, actor.tenant_id, draft_id, claimed_at)).rowcount
        if updated:
            self._bump(conn, actor.tenant_id)
            self._event(conn, actor, "policy_draft.published", None, None,
                        {"draft_id": draft_id, "policy_version": version, "published_by": by, "recovered": recovered})

    def _reconcile_publishing(self, actor, draft_id: str | None = None) -> None:
        """Settle drafts whose publish was interrupted, using the engine's current policy as the authority."""
        cutoff = self.clock() - timedelta(seconds=PUBLISH_LEASE_SECONDS)
        sql, params = "SELECT * FROM knowledge_policy_drafts WHERE tenant_id=? AND state='publishing'", [actor.tenant_id]
        if draft_id is not None:
            sql += " AND id=?"
            params.append(draft_id)
        with self.store.tx() as conn:
            rows = [row for row in conn.execute(sql, params).fetchall() if _parse(row["publishing_at"]) <= cutoff]
        if not rows:
            return
        policy = self.engine.policy(actor)
        for row in rows:
            based_on, fields = row["based_on_policy_version"], json.loads(row["fields"])
            with self.store.tx() as conn:
                if policy["version"] == based_on:
                    # The engine never applied it: the draft can be published again.
                    if conn.execute("UPDATE knowledge_policy_drafts SET state='draft', publishing_at=NULL, publishing_by=NULL"
                                    " WHERE tenant_id=? AND id=? AND state='publishing' AND publishing_at=?",
                                    (actor.tenant_id, row["id"], row["publishing_at"])).rowcount:
                        self._event(conn, actor, "policy_draft.publish_abandoned", None, None, {"draft_id": row["id"]})
                elif policy["version"] == based_on + 1 and all(policy.get(k) == v for k, v in fields.items()):
                    self._mark_published(conn, actor, row["id"], policy["version"], row["publishing_at"],
                                         row["publishing_by"], row["publishing_at"], recovered=True)
                else:
                    # The policy moved on and this draft's effect cannot be confirmed; it must be recreated.
                    if conn.execute("UPDATE knowledge_policy_drafts SET state='stale' WHERE tenant_id=? AND id=?"
                                    " AND state='publishing' AND publishing_at=?",
                                    (actor.tenant_id, row["id"], row["publishing_at"])).rowcount:
                        self._event(conn, actor, "policy_draft.publish_unverified", None, None,
                                    {"draft_id": row["id"], "current_policy_version": policy["version"]})
        self._evict(actor.tenant_id)

    def get_policy_draft(self, actor, draft_id: str) -> dict:
        self._reconcile_publishing(actor, draft_id)
        with self.store.tx() as conn:
            row = conn.execute("SELECT * FROM knowledge_policy_drafts WHERE tenant_id=? AND id=?",
                               (actor.tenant_id, draft_id)).fetchone()
        if row is None:
            raise _error(404, "policy_draft_not_found", "No such policy draft in this tenant")
        return self._draft_view(row)

    def list_policy_drafts(self, actor) -> dict:
        self._reconcile_publishing(actor)
        with self.store.tx() as conn:
            rows = conn.execute("SELECT * FROM knowledge_policy_drafts WHERE tenant_id=? ORDER BY created_at DESC,"
                                " rowid DESC LIMIT 100", (actor.tenant_id,)).fetchall()
        return {"drafts": [self._draft_view(row) for row in rows]}

    # ---- retrieval ---------------------------------------------------------------------
    def context(self, actor, request: RetrievalRequest) -> dict:
        """The bounded ``knowledge-context/v1`` for this caller."""
        return self.context_with_cache(actor, request)[0]

    def context_with_cache(self, actor, request: RetrievalRequest) -> tuple[dict, str]:
        """Report this request's cache outcome after resolving its authorized scope."""
        scope = audiences(actor)
        now = self.clock()
        policy = self.engine.policy(actor)
        with self.store.tx() as conn:
            index_version = self._index_version(conn, actor.tenant_id)
        key = (actor.tenant_id, scope, index_version, policy["version"], request.model_dump_json(),
               int(now.timestamp()) // CACHE_SECONDS)
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached is not None and now.timestamp() < cached[0]:
                self.cache_hits += 1
                return cached[1], "hit"
        result = self._retrieve(actor.tenant_id, scope, request, policy, index_version, now)
        with self._cache_lock:
            if len(self._cache) >= CACHE_ENTRIES:
                self._cache.clear()
            fresh_until = min((_parse(c["expires_at"]).timestamp() for c in result["citations"]
                               if c["freshness"] == "fresh"), default=float("inf"))
            self._cache[key] = (fresh_until, result)
        return result, "miss"

    def _retrieve(self, tenant_id, scope, request, policy, index_version, now):
        query_terms = extract.terms(request.query)
        lookups = []
        if _ORDER.search(request.query):
            lookups.append(AuthoritativeLookup(topic="order", via="orders.track", reason=(
                "Order status and ownership come only from the company's connector for the authenticated customer")))
        audience = "operator" if "operator" in scope else "customer"
        candidates = []
        if query_terms:
            marks = ",".join("?" * len(scope))
            sql = (f"SELECT p.*, r.number, r.content_sha256, r.retrieved_at, r.published_at, r.final_url, s.title, s.url,"
                   f" COALESCE(r.document_name, s.document_name) AS document_name, s.max_age_seconds FROM knowledge_passages p"
                   f" JOIN knowledge_revisions r ON r.tenant_id=p.tenant_id AND r.id=p.revision_id"
                   f" JOIN knowledge_sources s ON s.tenant_id=p.tenant_id AND s.id=p.source_id"
                   f" WHERE p.tenant_id=? AND p.audience IN ({marks}) AND s.state='published'"
                   f" AND r.state='published' AND s.published_revision_id=p.revision_id")
            params = [tenant_id, *scope]
            if request.source_id:
                sql += " AND s.id=?"
                params.append(request.source_id)
            if request.categories:
                sql += f" AND p.category IN ({','.join('?' * len(request.categories))})"
                params += request.categories
            with self.store.tx() as conn:
                rows = conn.execute(sql, params).fetchall()
            threshold = max(1, (len(query_terms) + 2) // 3)
            for row in rows:
                score = len(query_terms & set(row["terms"].split()))
                if score >= threshold:
                    candidates.append((score, row))
        candidates.sort(key=lambda item: (-item[0], item[1]["revision_id"], item[1]["passage"]))
        passages, citations, revisions, used, truncated = [], [], {}, 0, False
        budget = min(request.max_chars, MAX_CONTEXT_CHARS)
        for score, row in candidates:
            if len(passages) >= request.max_results:
                truncated = True
                break
            text = extract.defang(row["text"])
            if used + len(text) > budget:
                if passages:
                    truncated = True
                    break
                text, truncated = text[:budget], True
            used += len(text)
            expires = _parse(row["retrieved_at"]) + timedelta(seconds=row["max_age_seconds"])
            freshness = "fresh" if now < expires else "stale"
            citation_id = f"{row['revision_id']}:p{row['passage']}"
            passages.append(Passage(citation_id=citation_id, text=text, score=score, freshness=freshness,
                                    instruction_like=extract.instruction_like(text)))
            citations.append(Citation(
                citation_id=citation_id, source_id=row["source_id"], revision_id=row["revision_id"],
                revision_number=row["number"], passage=row["passage"], title=row["title"], category=row["category"],
                audience=row["audience"], url=row["url"], document_name=row["document_name"],
                content_sha256=row["content_sha256"], retrieved_at=row["retrieved_at"], published_at=row["published_at"],
                expires_at=_iso(expires), freshness=freshness))
            revisions[row["revision_id"]] = SourceRevisionRef(source_id=row["source_id"], revision_id=row["revision_id"],
                                                              revision_number=row["number"])
        conflicts = self._conflicts(passages, policy)
        if any(extract.facts(p.text).keys() & _POLICY_TOPICS for p in passages) or conflicts:
            # Agents have no read-only policy endpoint; they hand off rather than invoke a write capability.
            via = "GET /v1/policies" if audience == "operator" else "operator_handoff"
            lookups.append(AuthoritativeLookup(topic="executable_policy", via=via, reason=(
                f"Executable policy version {policy['version']} decides eligibility and fees; cited prose only explains it."
                " Do not quote a policy value from prose")))
        status, next_step = self._status(passages, conflicts, lookups)
        return KnowledgeContext(
            audience=audience, query=request.query, status=status, next_step=next_step, passages=passages,
            citations=citations, conflicts=conflicts, authoritative_lookups=lookups,
            source_revisions=list(revisions.values()), executable_policy_version=policy["version"],
            index_version=index_version, truncated=truncated, generated_at=_iso(now)).model_dump()

    @staticmethod
    def _conflicts(passages, policy):
        stated: dict[str, dict[int, list[str]]] = {}
        for passage in passages:
            for topic, values in extract.facts(passage.text).items():
                for value in values:
                    stated.setdefault(topic, {}).setdefault(value, []).append(passage.citation_id)
        conflicts = []
        for topic in sorted(stated):
            executable = policy.get(topic)
            values = stated[topic]
            if len(values) > 1 or (executable is not None and set(values) != {executable}):
                conflicts.append(Conflict(topic=topic, values=sorted(values), executable_value=executable,
                                          citation_ids=sorted({c for ids in values.values() for c in ids})))
        return conflicts

    @staticmethod
    def _status(passages, conflicts, lookups):
        if not passages:
            if lookups:
                return "no_evidence", NextStep(code="authoritative_lookup", reason="No published source covers this;"
                                               " use the listed authoritative lookup")
            return "no_evidence", NextStep(code="ask_clarification", reason="No published source covers this question;"
                                           " do not answer from general knowledge")
        if conflicts:
            return "conflicting_evidence", NextStep(code="authoritative_lookup", reason=(
                "Cited sources disagree with each other or with executable policy; state the uncertainty and use the"
                " authoritative lookup"))
        if all(p.freshness == "stale" for p in passages):
            return "stale_evidence", NextStep(code="refresh_source", reason=(
                "Every matching source is past its freshness window; state that it may be out of date or ask an"
                " operator to refresh it"))
        if any(lookup.topic == "order" for lookup in lookups):
            return "answerable", NextStep(code="authoritative_lookup", reason=(
                "General guidance is cited, but anything about a specific order comes only from orders.track"))
        return "answerable", NextStep(code="answer_with_citations", reason="Answer only from the cited passages")

    # ---- ingestion ---------------------------------------------------------------------
    def _approved_url(self, url: str, origin: str) -> str:
        try:
            destination = inspection.parse_destination(url, self.policy)
        except inspection.WebsiteInspectionError as exc:
            raise _error(422, "invalid_url", exc.message) from None
        if inspection.origin_of(destination.url) != origin:
            raise _error(422, "url_not_on_website", "The page must be on the registered website's origin")
        return destination.url

    def _ingest(self, actor, source_id: str, document, html_budget="standard") -> None:
        with self.store.tx() as conn:
            source = self._source(conn, actor.tenant_id, source_id)
        fetched = self.clock()
        title, text, final_url, error = None, "", None, None
        if source["kind"] == "website_page":
            website = self.websites.lookup(actor.tenant_id, source["website_id"])
            try:
                if website is None:
                    raise inspection.WebsiteInspectionError("website_not_found", "The website is no longer registered")
                title, text, final_url = self._fetch_page(source["url"], website["origin"], 1_048_576 if html_budget == "linked_page" else inspection.MAX_BODY)
            except inspection.WebsiteInspectionError as exc:
                error = {"code": exc.code, "message": exc.message}
        else:
            title, text = document.name, extract.from_document(document.content)
        if not error and not text:
            error = {"code": "empty_content", "message": "No readable text was found"}
        now = _iso(self.clock())
        with self.store.tx() as conn:
            source = self._source(conn, actor.tenant_id, source_id)
            if source["state"] == "revoked":
                raise _error(409, "source_revoked", "The source was revoked while it was being ingested")
            number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM knowledge_revisions WHERE tenant_id=? AND "
                                  "source_id=?", (actor.tenant_id, source_id)).fetchone()[0]
            revision_id = "krv_" + uuid4().hex[:16]
            suggested = None if error else extract.suggested_policy_fields(text)
            conn.execute(
                "INSERT INTO knowledge_revisions (id, tenant_id, source_id, number, state, content_sha256, title, text,"
                " retrieved_at, final_url, document_name, char_count, instruction_like_lines, suggested, error, created_at,"
                " created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (revision_id, actor.tenant_id, source_id, number, "ingestion_failed" if error else "preview",
                 None if error else hashlib.sha256(text.encode()).hexdigest(), title, None if error else text,
                 _iso(fetched), final_url, document.name if document else None, len(text), 0 if error else extract.count_instruction_lines(text),
                 json.dumps(suggested) if suggested else None, json.dumps(error) if error else None, now,
                 actor.principal_id))
            conn.execute("UPDATE knowledge_sources SET latest_revision_id=? WHERE tenant_id=? AND id=?",
                         (revision_id, actor.tenant_id, source_id))
            self._event(conn, actor, "revision.ingestion_failed" if error else "revision.previewed", source_id,
                        revision_id, {"error": error["code"]} if error else {"chars": len(text)})

    def _fetch_page(self, url: str, origin: str, max_bytes=inspection.MAX_BODY):
        # The same validated, pinned, redirect- and size-bounded transport as website inspection.
        try:
            document = inspection.fetch_descriptor(url, policy=self.policy, resolver=self.resolver,
                                                   fetcher=partial(self.page_fetcher, max_body=max_bytes))
        except inspection.WebsiteInspectionError as exc:
            code = {"descriptor_http_error": "page_http_error", "descriptor_too_large": "page_too_large"}.get(exc.code, exc.code)
            message = exc.message.replace("descriptor URL", "page").replace("descriptor", "page")
            if code == "page_too_large":
                message = f"The page exceeds the {max_bytes // 1024} KiB ingestion limit"
            raise inspection.WebsiteInspectionError(code, message) from None
        if inspection.origin_of(document.final_url) != origin:
            raise inspection.WebsiteInspectionError("redirected_off_website", "The page redirected away from the website")
        media = document.content_type.split(";", 1)[0].strip()
        if media in HTML_TYPES:
            title, text = extract.from_html(document.body)
        elif media in TEXT_TYPES:
            title, text = None, extract.from_document(document.body.decode("utf-8", errors="replace"))
        else:
            raise inspection.WebsiteInspectionError("unsupported_content_type", "Only HTML and plain-text pages are ingested")
        return title, text, document.final_url

    # ---- helpers -----------------------------------------------------------------------
    def _source(self, conn, tenant_id, source_id):
        row = conn.execute("SELECT * FROM knowledge_sources WHERE tenant_id=? AND id=?", (tenant_id, source_id)).fetchone()
        if row is None:
            raise _error(404, "source_not_found", "No such knowledge source in this tenant")
        return row

    @staticmethod
    def _revision(conn, tenant_id, source_id, revision_id):
        row = conn.execute("SELECT * FROM knowledge_revisions WHERE tenant_id=? AND source_id=? AND id=?",
                           (tenant_id, source_id, revision_id)).fetchone()
        if row is None:
            raise _error(404, "revision_not_found", "No such revision for this source")
        return row

    @staticmethod
    def _index_version(conn, tenant_id) -> int:
        row = conn.execute("SELECT version FROM knowledge_index WHERE tenant_id=?", (tenant_id,)).fetchone()
        return row[0] if row else 0

    @staticmethod
    def _bump(conn, tenant_id):
        conn.execute("INSERT INTO knowledge_index (tenant_id, version) VALUES (?, 1) "
                     "ON CONFLICT (tenant_id) DO UPDATE SET version = version + 1", (tenant_id,))

    def _evict(self, tenant_id):
        with self._cache_lock:
            for key in [k for k in self._cache if k[0] == tenant_id]:
                del self._cache[key]

    def _event(self, conn, actor, kind, source_id, revision_id, data):
        conn.execute("INSERT INTO knowledge_events VALUES (?,?,?,?,?,?,?,?)",
                     ("kev_" + uuid4().hex[:16], actor.tenant_id, kind, _iso(self.clock()), actor.principal_id,
                      source_id, revision_id, json.dumps(data, sort_keys=True)))

    @staticmethod
    def _revision_view(row, max_age_seconds):
        expires = _parse(row["retrieved_at"]) + timedelta(seconds=max_age_seconds)
        return {"id": row["id"], "source_id": row["source_id"], "number": row["number"], "state": row["state"],
                "content_sha256": row["content_sha256"], "title": row["title"], "retrieved_at": row["retrieved_at"],
                "expires_at": _iso(expires), "final_url": row["final_url"], "document_name": row["document_name"], "char_count": row["char_count"],
                "instruction_like_lines": row["instruction_like_lines"],
                "suggested_policy_fields": json.loads(row["suggested"]) if row["suggested"] else None,
                "error": json.loads(row["error"]) if row["error"] else None, "created_at": row["created_at"],
                "created_by": row["created_by"], "published_at": row["published_at"], "published_by": row["published_by"]}

    def _source_view(self, conn, row):
        revisions = conn.execute("SELECT * FROM knowledge_revisions WHERE tenant_id=? AND source_id=? ORDER BY number DESC"
                                 " LIMIT ?", (row["tenant_id"], row["id"], REVISION_LIMIT)).fetchall()
        return {"schema_version": "knowledge-source/v1", "id": row["id"], "kind": row["kind"], "title": row["title"],
                "category": row["category"], "audience": row["audience"], "website_id": row["website_id"],
                "url": row["url"], "document_name": row["document_name"], "owner": row["owner"], "state": row["state"],
                "max_age_seconds": row["max_age_seconds"], "published_revision_id": row["published_revision_id"],
                "latest_revision_id": row["latest_revision_id"], "created_at": row["created_at"],
                "revoked_at": row["revoked_at"], "revoked_by": row["revoked_by"], "revoke_reason": row["revoke_reason"],
                "revisions": [self._revision_view(r, row["max_age_seconds"]) for r in revisions]}

    @staticmethod
    def _draft_view(row):
        return {"id": row["id"], "state": row["state"], "based_on_policy_version": row["based_on_policy_version"],
                "fields": json.loads(row["fields"]), "source_revision_id": row["source_revision_id"], "note": row["note"],
                "created_at": row["created_at"], "created_by": row["created_by"], "published_at": row["published_at"],
                "published_by": row["published_by"], "published_policy_version": row["published_policy_version"]}
