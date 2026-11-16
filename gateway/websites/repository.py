"""Storage for website records and inspection jobs.

``WebsiteService`` talks to a repository through ``tx(tenant_id)``; every statement is scoped to that tenant.
The SQLite repository keeps the demo's tables beside the core schema in the same file. The PostgreSQL one
(``postgres.py``) uses the ledger's migrated tables under row-level security, serializes each tenant's limit
check across processes, and expires jobs whose owning process stopped.
"""
from contextlib import contextmanager
import json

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
UNFINISHED = ("queued", "running")
_WEBSITE_COLUMNS = ("id", "tenant_id", "submitted_url", "normalized_url", "origin", "descriptor_url", "status",
                    "created_at", "created_by")
_INSPECTION_COLUMNS = ("id", "tenant_id", "website_id", "descriptor_url", "state", "egress_profile",
                       "requested_at", "requested_by")


def _row(row):
    if row is None:
        return None
    out = dict(row)
    if isinstance(out.get("report"), str):
        out["report"] = json.loads(out["report"])
    return out


class SqliteWebsiteRepository:
    """Single-process demo storage; the store's write transaction serializes the limit checks."""
    leases = False

    def __init__(self, store):
        self.store = store
        with store.tx() as conn:
            for statement in filter(str.strip, SCHEMA.split(";")):
                conn.execute(statement)

    @contextmanager
    def tx(self, tenant_id):
        with self.store.tx() as conn:
            yield SqliteWebsiteTx(conn, tenant_id)

    def recover(self, now, report):
        """Jobs do not survive a restart of the only process; they are reported, never silently resumed."""
        with self.store.tx() as conn:
            for row in conn.execute("SELECT id, tenant_id, website_id FROM website_inspections"
                                    " WHERE state IN ('queued', 'running')").fetchall():
                SqliteWebsiteTx(conn, row["tenant_id"]).interrupt(row["id"], row["website_id"], now, report)


class SqliteWebsiteTx:
    def __init__(self, conn, tenant_id):
        self.conn, self.tenant_id = conn, tenant_id

    def _one(self, sql, params=()):
        return _row(self.conn.execute(sql, (self.tenant_id, *params)).fetchone())

    def lock_limits(self):
        """The store holds a write transaction already."""

    def expire(self, now, report):
        """Recovery at startup covers the single SQLite process."""

    def renew(self, job_ids, lease):
        """No leases: the only process owns every job."""

    def website(self, website_id, *, for_update=False):
        return self._one("SELECT * FROM websites WHERE tenant_id=? AND id=?", (website_id,))

    def website_by_url(self, normalized_url):
        return self._one("SELECT * FROM websites WHERE tenant_id=? AND normalized_url=?", (normalized_url,))

    def insert_website(self, row):
        values = {**row, "tenant_id": self.tenant_id, "created_at": row["created_at"].isoformat()}
        self.conn.execute(f"INSERT INTO websites ({', '.join(_WEBSITE_COLUMNS)}) VALUES"
                          f" ({', '.join('?' * len(_WEBSITE_COLUMNS))})", tuple(values[c] for c in _WEBSITE_COLUMNS))

    def set_website(self, website_id, *, status, descriptor_url=None, inspected_at=None, only_if_status=()):
        sets, params = ["status=?"], [status]
        if descriptor_url is not None:
            sets.append("descriptor_url=?"), params.append(descriptor_url)
        if inspected_at is not None:
            sets.append("inspected_at=?"), params.append(inspected_at.isoformat())
        where = f" AND status IN ({', '.join('?' * len(only_if_status))})" if only_if_status else ""
        self.conn.execute(f"UPDATE websites SET {', '.join(sets)} WHERE tenant_id=? AND id=?{where}",
                          (*params, self.tenant_id, website_id, *only_if_status))

    def inflight(self):
        return self.conn.execute("SELECT COUNT(*) FROM website_inspections WHERE tenant_id=? AND state IN"
                                 " ('queued', 'running')", (self.tenant_id,)).fetchone()[0]

    def requested_since(self, since):
        return [r[0] for r in self.conn.execute(
            "SELECT requested_at FROM website_inspections WHERE tenant_id=? AND requested_at>? ORDER BY requested_at",
            (self.tenant_id, since.isoformat())).fetchall()]

    def insert_inspection(self, row, lease):
        values = {**row, "tenant_id": self.tenant_id, "requested_at": row["requested_at"].isoformat()}
        self.conn.execute(f"INSERT INTO website_inspections ({', '.join(_INSPECTION_COLUMNS)}) VALUES"
                          f" ({', '.join('?' * len(_INSPECTION_COLUMNS))})",
                          tuple(values[c] for c in _INSPECTION_COLUMNS))

    def start(self, job_id, now, lease):
        """The queued job, now marked running, or None if it is no longer queued."""
        job = self._one("SELECT * FROM website_inspections WHERE tenant_id=? AND id=? AND state='queued'", (job_id,))
        if job is not None:
            self.conn.execute("UPDATE website_inspections SET state='running', started_at=? WHERE tenant_id=? AND id=?",
                              (now.isoformat(), self.tenant_id, job_id))
        return job

    def complete(self, job_id, result, report, now):
        return self.conn.execute("UPDATE website_inspections SET state='completed', result=?, completed_at=?, report=?"
                                 " WHERE tenant_id=? AND id=? AND state='running'",
                                 (result, now.isoformat(), json.dumps(report), self.tenant_id, job_id)).rowcount == 1

    def inspections(self, website_id, limit):
        """Newest request first."""
        return [_row(r) for r in self.conn.execute(
            "SELECT * FROM website_inspections WHERE tenant_id=? AND website_id=?"
            " ORDER BY requested_at DESC, rowid DESC LIMIT ?", (self.tenant_id, website_id, limit)).fetchall()]

    def unfinished(self, job_id):
        return self._one("SELECT * FROM website_inspections WHERE tenant_id=? AND id=? AND state IN"
                         " ('queued', 'running')", (job_id,))

    def interrupt(self, job_id, website_id, now, report, *, states=UNFINISHED):
        changed = self.conn.execute(
            f"UPDATE website_inspections SET state='interrupted', completed_at=?, report=? WHERE tenant_id=? AND id=?"
            f" AND state IN ({', '.join('?' * len(states))})",
            (now.isoformat(), json.dumps(report), self.tenant_id, job_id, *states)).rowcount
        if changed and self.inspections(website_id, 1)[0]["id"] == job_id:  # a newer request keeps its status
            self.set_website(website_id, status="unreachable", only_if_status=("queued", "inspecting"))
        return bool(changed)
