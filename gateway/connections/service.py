"""Tenant-owned connections: draft, authorize, test, publish, disconnect.

Tenant and actor come only from the authenticated principal. A connection stores a
credential *reference*; the value is resolved server-side when a check or the bound
adapter needs it and never appears in a response, event or report.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable
from uuid import uuid4

from fastapi import HTTPException
import httpx

from .adapters import catalog, implemented
from .checks import REQUIRED_FOR_CONNECTED, by_name, readiness, run_checks
from .schemas import CapabilityPublication, ConnectionAuthorize, ConnectionCreate, ConnectionUpdate, Revisioned
from .secrets import FixtureSecrets, SecretResolver
from .store import ConnectionStore
from .websites import PendingWebsiteDirectory, WebsiteDirectory


def run_status(results: list[dict]) -> str:
    statuses = {r["status"] for r in results}
    return "failed" if "failed" in statuses else "warning" if "warning" in statuses else "passed"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def error(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message, **extra})


class ConnectionService:
    def __init__(self, store, *, secrets: SecretResolver | None = None, websites: WebsiteDirectory | None = None,
                 transport_factory: Callable[[], httpx.BaseTransport] | None = None):
        self.db = ConnectionStore(store)
        self._lock = store._lock
        self.secrets = secrets or FixtureSecrets()
        self.websites = websites or PendingWebsiteDirectory()
        self.transport_factory = transport_factory or httpx.HTTPTransport

    # -- reads -------------------------------------------------------------
    def adapters(self) -> dict:
        return {"adapters": catalog()}

    def _load(self, conn, actor, connection_id: str) -> dict:
        doc = self.db.connection(conn, actor.tenant_id, connection_id)
        if doc is None:
            raise error(404, "connection_not_found", "Connection not found")
        return doc

    def latest_check(self, conn, doc: dict) -> dict | None:
        last = doc.get("last_check")
        return self.db.check_run(conn, doc["tenant_id"], doc["id"], last["id"]) if last else None

    def view(self, conn, doc: dict) -> dict:
        run = self.latest_check(conn, doc)
        adapter = implemented(doc["adapter"]["id"], doc["adapter"]["version"])
        credential = doc.get("credential")
        return {"id": doc["id"], "tenant_id": doc["tenant_id"], "website": doc["website"], "adapter": doc["adapter"],
                "environment": doc["environment"], "provider": doc["provider"], "source": doc["source"],
                "settings": doc["settings"], "expected_account_id": doc.get("expected_account_id"),
                "account": doc.get("account"), "test_resources": doc["test_resources"],
                "credential": {"attached": credential is not None,
                               "attached_at": credential["attached_at"] if credential else None},
                "state": doc["state"], "state_reason": doc.get("state_reason"), "revision": doc["revision"],
                "created_by": doc["created_by"], "created_at": doc["created_at"], "updated_at": doc["updated_at"],
                "last_check": doc.get("last_check"),
                "readiness": readiness(doc, adapter, run)}

    def get(self, actor, connection_id: str) -> dict:
        with self._lock:
            return self.view(self.db._store.conn, self._load(self.db._store.conn, actor, connection_id))

    def list(self, actor) -> dict:
        with self._lock:
            conn = self.db._store.conn
            return {"connections": [self.view(conn, d) for d in self.db.connections(conn, actor.tenant_id)]}

    def check_run(self, actor, connection_id: str, run_id: str) -> dict:
        with self._lock:
            conn = self.db._store.conn
            self._load(conn, actor, connection_id)
            run = self.db.check_run(conn, actor.tenant_id, connection_id, run_id)
        if run is None:
            raise error(404, "check_run_not_found", "Check run not found")
        return run

    # -- writes ------------------------------------------------------------
    def _mutate(self, actor, connection_id: str, body: Revisioned, event: str, change: Callable[[dict], dict]):
        with self.db.tx() as conn:
            doc = self._load(conn, actor, connection_id)
            if body.expected_revision != doc["revision"]:
                raise error(409, "stale_revision", "The connection changed; reload it",
                            current_revision=doc["revision"])
            data = change(doc)
            now = utcnow()
            doc["updated_at"] = now
            self.db.save_connection(conn, doc)
            self.db.event(conn, doc, event, actor.principal_id, data, now)
            return self.view(conn, doc)

    def create(self, actor, body: ConnectionCreate) -> dict:
        website = self.websites.get(actor.tenant_id, body.website_id)
        if website is None:
            raise error(404, "website_not_found", "Website not found for this tenant")
        adapter = implemented(body.adapter, body.adapter_version)
        if adapter is None or not adapter.available:
            raise error(422, "adapter_unavailable", "That adapter/version is not implemented",
                        available=[f"{a['id']}@{a['version']}" for a in catalog() if a["available"]])
        if body.source == "discovery_proposal" and adapter.id not in website.connect_adapters:
            raise error(409, "website_not_offering_adapter",
                        "The website's latest inspection has no connect_account action for this adapter",
                        connect_adapters=list(website.connect_adapters), website_verified=website.verified)
        now = utcnow()
        doc = {"id": "conn_" + uuid4().hex[:20], "tenant_id": actor.tenant_id, "website": website.view(),
               "adapter": {"id": adapter.id, "version": adapter.version}, "environment": body.environment,
               "provider": body.provider, "source": body.source,
               "settings": {"base_url": body.base_url, "timeout_ms": body.timeout_ms,
                            "idempotent_writes": False, "lookup_by_operation": False},
               "expected_account_id": body.expected_account_id, "account": None, "credential": None,
               "test_resources": body.test_resources.model_dump(), "state": "authorization_required",
               "state_reason": "credential_missing", "revision": 1, "bindings": {}, "last_check": None,
               "created_by": actor.principal_id, "created_at": now, "updated_at": now}
        with self.db.tx() as conn:
            self.db.insert_connection(conn, doc)
            self.db.event(conn, doc, "connection.created", actor.principal_id,
                          {"website_id": website.id, "adapter": doc["adapter"], "environment": body.environment}, now)
            return self.view(conn, doc)

    def authorize(self, actor, connection_id: str, body: ConnectionAuthorize) -> dict:
        if self.secrets.resolve(actor.tenant_id, body.secret_ref) is None:
            raise error(422, "credential_not_provisioned",
                        "No credential with that reference is provisioned for this tenant")

        def change(doc):
            if doc["state"] == "disconnected":
                raise error(409, "connection_disconnected", "Create a new connection to reconnect")
            doc["credential"] = {"ref": body.secret_ref, "attached_at": utcnow(), "attached_by": actor.principal_id}
            doc["revision"] += 1
            doc["state"], doc["state_reason"] = "testing", "checks_required"
            return {"credential": "attached"}
        return self._mutate(actor, connection_id, body, "connection.credential_attached", change)

    def update(self, actor, connection_id: str, body: ConnectionUpdate) -> dict:
        changes = body.model_dump(exclude_none=True, exclude={"expected_revision"})
        if not changes:
            raise error(422, "no_changes", "Nothing to change")

        def change(doc):
            if doc["state"] == "disconnected":
                raise error(409, "connection_disconnected", "Create a new connection to reconnect")
            doc["settings"].update(changes)
            doc["revision"] += 1
            if doc["state"] in ("connected", "degraded"):
                doc["state"], doc["state_reason"] = "testing", "checks_required"
            return {"changed": sorted(changes)}
        return self._mutate(actor, connection_id, body, "connection.settings_changed", change)

    def test(self, actor, connection_id: str, body: Revisioned) -> dict:
        with self._lock:
            doc = self._load(self.db._store.conn, actor, connection_id)
        if body.expected_revision != doc["revision"]:
            raise error(409, "stale_revision", "The connection changed; reload it", current_revision=doc["revision"])
        if doc["state"] == "disconnected":
            raise error(409, "connection_disconnected", "A disconnected connection cannot be tested")
        credential = doc.get("credential")
        secret = self.secrets.resolve(doc["tenant_id"], credential["ref"]) if credential else None
        adapter = implemented(doc["adapter"]["id"], doc["adapter"]["version"])
        started = utcnow()
        transport = self.transport_factory()
        try:
            results, observed = run_checks(doc, adapter, secret, transport)
        finally:
            transport.close()
        checks = by_name({"results": results})
        run = {"id": "chk_" + uuid4().hex[:20], "tenant_id": doc["tenant_id"], "connection_id": doc["id"],
               "connection_revision": doc["revision"], "actor_id": actor.principal_id, "started_at": started,
               "finished_at": utcnow(), "mutating": False,
               "status": run_status(results),
               "results": results, "observed": observed}
        with self.db.tx() as conn:
            current = self._load(conn, actor, connection_id)
            self.db.insert_check_run(conn, run)
            changed = current["revision"] != doc["revision"]
            if not changed:
                self._apply_check(conn, actor, current, run, results, checks, observed)
        if changed:
            # The run stays as evidence for the revision it tested; it does not change the connection.
            raise error(409, "revision_changed_during_check", "The connection changed while checks ran",
                        check_run_id=run["id"])
        return {"check_run": run, "connection": self.get(actor, connection_id)}

    def _apply_check(self, conn, actor, current: dict, run: dict, results: list, checks: dict, observed: dict):
        failed = next((checks[n] for n in REQUIRED_FOR_CONNECTED if checks[n]["status"] != "passed"), None) \
            or next((r for r in results if r["status"] == "failed"), None)
        if failed is None:
            current["state"], current["state_reason"] = "connected", None
            if current.get("account") is None:
                current["account"] = {"id": observed["account_id"], "verified_at": run["finished_at"]}
        elif failed["code"] == "credential_missing":
            current["state"], current["state_reason"] = "authorization_required", "credential_missing"
        elif failed["name"] == "authentication":
            current["state"] = "reauthorization_required" if current.get("account") else "authorization_required"
            current["state_reason"] = failed["code"]
        else:
            current["state"], current["state_reason"] = "degraded", failed["code"]
        current["last_check"] = {"id": run["id"], "status": run["status"], "at": run["finished_at"],
                                 "connection_revision": run["connection_revision"]}
        current["updated_at"] = run["finished_at"]
        self.db.save_connection(conn, current)
        self.db.event(conn, current, "connection.checked", actor.principal_id,
                      {"check_run_id": run["id"], "status": run["status"], "state": current["state"]},
                      run["finished_at"])

    def publish(self, actor, connection_id: str, body: CapabilityPublication) -> dict:
        with self._lock:
            conn = self.db._store.conn
            doc = self._load(conn, actor, connection_id)
            ready = {r["capability"]: r for r in self.view(conn, doc)["readiness"]}
        if body.capability not in ready:
            raise error(422, "capability_not_in_adapter", "The adapter does not offer that capability")

        def change(doc):
            if body.action == "unpublish":
                doc["bindings"][body.capability] = {**doc["bindings"].get(body.capability, {}), "status": "unpublished",
                                                    "unpublished_by": actor.principal_id}
                return {"capability": body.capability, "action": "unpublish"}
            others = [d for d in self.db.connections(self.db._store.conn, actor.tenant_id) if d["id"] != doc["id"]
                      and d["state"] != "disconnected"
                      and d["bindings"].get(body.capability, {}).get("status") == "published"]
            if others:
                raise error(409, "capability_bound_elsewhere", "Another connection already publishes this capability",
                            connection_id=others[0]["id"])
            state = ready[body.capability]
            if not (state["state"] == "needs_mapping" or (state["state"] == "enabled"
                                                          and state["published_revision"] != doc["revision"])):
                raise error(409, "capability_not_ready", "Checks do not support publishing this capability",
                            readiness=state)
            doc["bindings"][body.capability] = {"status": "published", "revision": doc["revision"],
                                                "account_id": doc["account"]["id"], "published_by": actor.principal_id,
                                                "published_at": utcnow()}
            return {"capability": body.capability, "action": "publish", "revision": doc["revision"]}
        return self._mutate(actor, connection_id, body, "capability." + body.action, change)

    def disconnect(self, actor, connection_id: str, body: Revisioned) -> dict:
        def change(doc):
            if doc["state"] == "disconnected":
                raise error(409, "connection_disconnected", "Already disconnected")
            doc["credential"] = None
            doc["revision"] += 1
            doc["state"], doc["state_reason"] = "disconnected", "operator_disconnected"
            return {"credential": "detached"}
        return self._mutate(actor, connection_id, body, "connection.disconnected", change)

    def events(self, actor, connection_id: str) -> list[dict]:
        with self._lock:
            conn = self.db._store.conn
            self._load(conn, actor, connection_id)
            return self.db.events(conn, actor.tenant_id, connection_id)

    # -- runtime binding (read by the connector overlay; never opens a transaction) --
    def runtime(self, tenant_id: str) -> list[dict]:
        out = []
        with self._lock:
            conn = self.db._store.conn
            for doc in self.db.connections(conn, tenant_id):
                published = frozenset(c for c, b in doc["bindings"].items() if b.get("status") == "published")
                if not published and doc["state"] == "disconnected":
                    continue
                adapter = implemented(doc["adapter"]["id"], doc["adapter"]["version"])
                states = readiness(doc, adapter, self.latest_check(conn, doc))
                credential = doc.get("credential")
                secret = self.secrets.resolve(tenant_id, credential["ref"]) if credential else None
                usable = doc["state"] == "connected" and secret is not None and doc.get("account")
                out.append({"doc": doc, "secret": secret if usable else None, "published": published,
                            "servable": frozenset(s["capability"] for s in states
                                                  if s["state"] == "enabled") if usable else frozenset()})
        return out
