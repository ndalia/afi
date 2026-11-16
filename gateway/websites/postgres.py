"""PostgreSQL storage for website records and inspection jobs (migration 0008).

Runs as the application role under row-level security: every transaction sets ``app.tenant_id`` from the
authenticated actor. The per-tenant limit check takes a transaction-scoped advisory lock, so two gateway
processes cannot both admit the last slot. A process does not know whether another process's job is still
running, so unfinished jobs carry a lease; once it lapses, any process reports the job interrupted.
"""
from contextlib import contextmanager
from datetime import timezone

from psycopg.types.json import Jsonb

from gateway.websites.repository import UNFINISHED, _INSPECTION_COLUMNS, _WEBSITE_COLUMNS

_TIMES = ("created_at", "inspected_at", "requested_at", "started_at", "completed_at", "lease_expires_at")


def _row(row):
    if row is None:
        return None
    out = dict(row)
    for key in _TIMES:
        if out.get(key) is not None:
            out[key] = out[key].astimezone(timezone.utc).isoformat()
    return out


class PostgresWebsiteRepository:
    def __init__(self, pool):
        self.pool = pool

    @contextmanager
    def tx(self, tenant_id):
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            yield PostgresWebsiteTx(conn, tenant_id)

    def recover(self, now, report):
        """Other processes may own unfinished jobs; leases expire them instead (see ``expire``)."""


class PostgresWebsiteTx:
    def __init__(self, conn, tenant_id):
        self.conn, self.tenant_id = conn, tenant_id

    def _one(self, sql, params=()):
        return _row(self.conn.execute(sql, (self.tenant_id, *params)).fetchone())

    def lock_limits(self):
        self.conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('afi.websites:' || %s, 0))",
                          (self.tenant_id,))

    def expire(self, now, report):
        # Lock order everywhere: tenant limit lock, then website rows, then inspection rows.
        lapsed = ("SELECT id, website_id FROM website_inspections WHERE tenant_id=%s"
                  " AND state IN ('queued', 'running') AND lease_expires_at < %s")
        if self.conn.execute(lapsed + " LIMIT 1", (self.tenant_id, now)).fetchone() is None:
            return
        self.lock_limits()
        self.conn.execute(f"SELECT id FROM websites WHERE tenant_id=%s AND id IN (SELECT website_id FROM ({lapsed}) l)"
                          " ORDER BY id FOR UPDATE", (self.tenant_id, self.tenant_id, now))
        for row in self.conn.execute(lapsed + " ORDER BY id FOR UPDATE", (self.tenant_id, now)).fetchall():
            self.interrupt(row["id"], row["website_id"], now, report)

    def website(self, website_id, *, for_update=False):
        return self._one("SELECT * FROM websites WHERE tenant_id=%s AND id=%s" + (" FOR UPDATE" if for_update else ""),
                         (website_id,))

    def website_by_url(self, normalized_url):
        return self._one("SELECT * FROM websites WHERE tenant_id=%s AND normalized_url=%s", (normalized_url,))

    def insert_website(self, row):
        values = {**row, "tenant_id": self.tenant_id}
        self.conn.execute(f"INSERT INTO websites ({', '.join(_WEBSITE_COLUMNS)}) VALUES"
                          f" ({', '.join(['%s'] * len(_WEBSITE_COLUMNS))})", tuple(values[c] for c in _WEBSITE_COLUMNS))

    def set_website(self, website_id, *, status, descriptor_url=None, inspected_at=None, only_if_status=()):
        sets, params = ["status=%s"], [status]
        if descriptor_url is not None:
            sets.append("descriptor_url=%s"), params.append(descriptor_url)
        if inspected_at is not None:
            sets.append("inspected_at=%s"), params.append(inspected_at)
        where = " AND status = ANY(%s)" if only_if_status else ""
        self.conn.execute(f"UPDATE websites SET {', '.join(sets)} WHERE tenant_id=%s AND id=%s{where}",
                          (*params, self.tenant_id, website_id, *([list(only_if_status)] if only_if_status else [])))

    def inflight(self):
        return self.conn.execute("SELECT count(*) AS n FROM website_inspections WHERE tenant_id=%s AND state IN"
                                 " ('queued', 'running')", (self.tenant_id,)).fetchone()["n"]

    def requested_since(self, since):
        return [r["requested_at"].astimezone(timezone.utc).isoformat() for r in self.conn.execute(
            "SELECT requested_at FROM website_inspections WHERE tenant_id=%s AND requested_at>%s ORDER BY requested_at",
            (self.tenant_id, since)).fetchall()]

    def insert_inspection(self, row, lease_until):
        values = {**row, "tenant_id": self.tenant_id}
        self.conn.execute(f"INSERT INTO website_inspections ({', '.join(_INSPECTION_COLUMNS)}, lease_expires_at)"
                          f" VALUES ({', '.join(['%s'] * (len(_INSPECTION_COLUMNS) + 1))})",
                          (*(values[c] for c in _INSPECTION_COLUMNS), lease_until))

    def start(self, job_id, now, lease_until):
        return _row(self.conn.execute(
            "UPDATE website_inspections SET state='running', started_at=%s, lease_expires_at=%s"
            " WHERE tenant_id=%s AND id=%s AND state='queued' RETURNING *",
            (now, lease_until, self.tenant_id, job_id)).fetchone())

    def complete(self, job_id, result, report, now):
        return self.conn.execute(
            "UPDATE website_inspections SET state='completed', result=%s, completed_at=%s, report=%s,"
            " lease_expires_at=NULL WHERE tenant_id=%s AND id=%s AND state='running'",
            (result, now, Jsonb(report), self.tenant_id, job_id)).rowcount == 1

    def inspections(self, website_id, limit):
        """Newest request first; ``seq`` is assigned under the tenant's limit lock, so it is request order."""
        return [_row(r) for r in self.conn.execute(
            "SELECT * FROM website_inspections WHERE tenant_id=%s AND website_id=%s ORDER BY seq DESC LIMIT %s",
            (self.tenant_id, website_id, limit)).fetchall()]

    def unfinished(self, job_id):
        return self._one("SELECT * FROM website_inspections WHERE tenant_id=%s AND id=%s AND state IN"
                         " ('queued', 'running')", (job_id,))

    def interrupt(self, job_id, website_id, now, report, *, states=UNFINISHED):
        self.website(website_id, for_update=True)
        changed = self.conn.execute(
            "UPDATE website_inspections SET state='interrupted', completed_at=%s, report=%s, lease_expires_at=NULL"
            " WHERE tenant_id=%s AND id=%s AND state = ANY(%s)",
            (now, Jsonb(report), self.tenant_id, job_id, list(states))).rowcount
        if changed:
            self.set_website(website_id, status="unreachable", only_if_status=("queued", "inspecting"))
        return bool(changed)
