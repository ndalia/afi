"""Slice A black-box harness: every party is its own process, and effects are counted at the provider.

``Fleet`` starts processes and tears them down:

* the storefront commerce API (``sites/storefront_api.py``: bot 01's fake provider plus accounts,
  scopes, throttling and request counts), with its own SQLite file;
* fixture websites (``sites/server.py``), one process per site;
* the gateway, as ``uvicorn gateway.app:app`` with a company profile pointing at the storefront API.
  SQLite by default; with ``GATEWAY_TEST_POSTGRES_DSN`` and ``postgres=True`` it runs on a fresh
  PostgreSQL database and its background outbox worker sends the writes.

Tests talk to the gateway with demo principals over HTTP and read effects only from the provider's
admin API. Nothing here imports gateway internals into the test process except the PostgreSQL migration.
"""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import json
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
SITES = Path(__file__).resolve().parent / "sites"
AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
CREDENTIAL_ENV = "MAISON_DEMO_OMS_TOKEN"
VIEWER = {"Authorization": "Bearer demo-viewer-key"}
REVIEWER = {"Authorization": "Bearer demo-reviewer-key"}
ALL_SCOPES = "products:read,orders:read,returns:write"
# Fixture-only tokens, one per provider account. They mean nothing outside these processes.
ACCOUNTS = {
    "tok-maison": f"maison_demo/acct_maison/{ALL_SCOPES}",
    "tok-maison-readonly": "maison_demo/acct_maison/products:read,orders:read",
    "tok-maison-noorders": "maison_demo/acct_maison/products:read",
    "tok-maison-expired": f"maison_demo/acct_maison/{ALL_SCOPES}/expired",
    "tok-other-store": f"other_demo/acct_other/{ALL_SCOPES}",
}
# Server-provisioned credential references for bot 12's connections (GATEWAY_CONNECTION_FIXTURE_SECRETS).
CONNECTION_SECRETS = {"maison_demo": {"fixture-oms": "tok-maison", "fixture-readonly": "tok-maison-readonly",
                                      "fixture-expired": "tok-maison-expired", "fixture-other-store": "tok-other-store",
                                      "fixture-revoked": "tok-not-issued"}}
SETTLED = {"succeeded", "failed", "denied", "needs_input"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(url: str, headers=None, timeout=20.0):
    deadline = time.monotonic() + timeout
    while True:
        try:
            response = httpx.get(url, headers=headers, timeout=0.5)
            if response.status_code < 500:
                return response
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise TimeoutError(f"{url} did not come up")
        time.sleep(0.05)


def company_profile(api_origin: str, timeout_ms: int = 400) -> dict:
    return {"tenant_id": "maison_demo", "display_name": "Maison fixture storefront", "environment": "sandbox",
            "currency": "USD", "capabilities": ["products.search", "orders.track", "returns.create"],
            "connectors": [{"id": "storefront", "kind": "http", "provider": "Fixture Storefront API",
                            "roles": ["read", "write", "verify"], "credential_ref": CREDENTIAL_ENV,
                            "settings": {"base_url": api_origin, "timeout_ms": timeout_ms,
                                         "idempotent_writes": True, "lookup_by_operation": True}}],
            "bindings": {"read": "storefront", "write": "storefront", "verify": "storefront"}}


class Fleet:
    def __init__(self, test_case):
        self.case = test_case
        self.tmp = TemporaryDirectory()
        test_case.addCleanup(self.tmp.cleanup)
        self.admin_token = "fixture-admin-" + secrets.token_hex(12)
        self.processes: list[subprocess.Popen] = []
        self._pg_env = None

    def log_path(self, process) -> Path:
        return Path(self.tmp.name, f"process-{self.processes.index(process)}.log")

    def _spawn(self, argv, env=None, name="process", inherit=True):
        log = open(Path(self.tmp.name, f"process-{len(self.processes)}.log"), "wb")
        self.case.addCleanup(log.close)
        process = subprocess.Popen(argv, cwd=ROOT, env={**os.environ, **(env or {})} if inherit else env,
                                   stdout=subprocess.PIPE if name == "site" else log, stderr=log)
        self.processes.append(process)
        if process.stdout:
            self.case.addCleanup(process.stdout.close)

        def stop():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)
        self.case.addCleanup(stop)
        return process

    # Provider ---------------------------------------------------------------------------------
    def start_api(self, accounts=ACCOUNTS) -> "Provider":
        port = free_port()
        argv = [sys.executable, str(SITES / "storefront_api.py"), "--port", str(port),
                "--db", str(Path(self.tmp.name, "storefront-api.db")), "--admin-token", self.admin_token]
        for token, spec in accounts.items():
            argv += ["--account", f"{token}={spec}"]
        process = self._spawn(argv, name="api")
        provider = Provider(f"http://127.0.0.1:{port}", self.admin_token)
        try:
            wait_for(provider.origin + "/_admin/attempts", provider.admin.headers)
        except TimeoutError:
            raise RuntimeError("storefront API did not start:\n" + self.log_path(process).read_text()) from None
        self.case.addCleanup(provider.close)
        return provider

    # Websites ---------------------------------------------------------------------------------
    def start_site(self, site: str, api_origin="http://127.0.0.1:9", canary_origin="http://127.0.0.1:9") -> "FixtureSite":
        process = self._spawn([sys.executable, str(SITES / "server.py"), "--site", site, "--admin-token",
                               self.admin_token, "--api-origin", api_origin, "--canary-origin", canary_origin],
                              name="site")
        line = process.stdout.readline().decode()
        if not line.startswith("READY "):
            raise RuntimeError(f"fixture site {site} did not start: {line!r}")
        return FixtureSite(site, f"http://127.0.0.1:{int(line.split()[1])}", self.admin_token)

    # Gateway ----------------------------------------------------------------------------------
    def start_gateway(self, api_origin: str, credential: str | None, postgres_dsn: str | None = None,
                      timeout_ms: int = 400, seed_demo_grant: bool = True,
                      website_origins=(), connection_secrets=CONNECTION_SECRETS) -> "Gateway":
        """Start (or restart: the SQLite file and PostgreSQL database persist per fleet) the gateway.

        On PostgreSQL, ``seed_demo_grant`` runs ``scripts/provision_demo_grants.py`` for the sandbox
        tenant (D-2); the gateway itself seeds demo grants for ``mock`` tenants only (F-05).

        ``website_origins`` names the loopback fixture origins website inspection may reach, through bot
        11's named ``slice_a_fixture`` egress configuration (#53); every other destination keeps the public
        rules. ``connection_secrets`` is the local credential file bot 12's connections resolve references
        from (#54). On a gateway without those features the variables are ignored."""
        profiles = Path(self.tmp.name, f"profiles-{uuid4().hex[:6]}")
        profiles.mkdir()
        (profiles / "maison.json").write_text(json.dumps(company_profile(api_origin, timeout_ms)))
        port = free_port()
        env = {"GATEWAY_DB_PATH": str(Path(self.tmp.name, "gateway.db")), "GATEWAY_COMPANY_CONFIG": str(profiles),
               "GATEWAY_LOG_ACCESS": "false", "GATEWAY_LOG_LEVEL": "WARNING", "GATEWAY_WORKER_POLL_SECONDS": "0.05",
               # The harness polls intents while the worker runs; the request limiter is not under test here.
               "GATEWAY_LIMIT_PRINCIPAL_PER_MINUTE": "100000", "GATEWAY_LIMIT_TENANT_PER_MINUTE": "100000"}
        if website_origins:
            env |= {"GATEWAY_WEBSITE_EGRESS": "slice_a_fixture",
                    "GATEWAY_WEBSITE_FIXTURE_ORIGINS": ",".join(website_origins)}
        if connection_secrets:
            secrets_file = Path(self.tmp.name, "connection-secrets.json")
            secrets_file.write_text(json.dumps(connection_secrets))
            env["GATEWAY_CONNECTION_FIXTURE_SECRETS"] = str(secrets_file)
        os_env_credential = {CREDENTIAL_ENV: credential} if credential is not None else {}
        if postgres_dsn:
            if self._pg_env is None:
                self._pg_env = self._postgres(postgres_dsn, seed_demo_grant, profiles)
            env |= self._pg_env
        cmd = [sys.executable, "-m", "uvicorn", "gateway.app:app", "--host", "127.0.0.1", "--port", str(port),
               "--log-level", "warning"]
        clean = {k: v for k, v in os.environ.items() if k != CREDENTIAL_ENV}
        process = self._spawn(cmd, env={**clean, **env, **os_env_credential}, name="gateway", inherit=False)
        gateway = Gateway(f"http://127.0.0.1:{port}", process, self.log_path(process))
        try:
            wait_for(gateway.origin + "/healthz")
        except TimeoutError:
            raise RuntimeError("gateway did not start:\n" + gateway.log()) from None
        self.case.addCleanup(gateway.close)
        return gateway

    def _postgres(self, admin_dsn: str, seed_demo_grant: bool, profiles: Path) -> dict:
        import psycopg
        from psycopg import conninfo, sql
        from gateway.persistence.engine_store import provision
        from gateway.persistence.migrate import migrate
        from persistence.support import APP_PASSWORD, APP_ROLE

        name = "afi_slice_a_" + uuid4().hex[:12]
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(APP_ROLE), sql.Literal(APP_PASSWORD)))

        def drop():
            with psycopg.connect(admin_dsn, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        self.case.addCleanup(drop)
        owner = conninfo.make_conninfo(admin_dsn, dbname=name)
        migrate(owner)
        with psycopg.connect(owner, autocommit=True) as conn:
            conn.execute(sql.SQL("GRANT afi_app TO {}").format(sql.Identifier(APP_ROLE)))
        provision(owner, {"maison_demo": "Maison fixture storefront"}, [], [])
        if seed_demo_grant:
            script = Path(__file__).resolve().parents[2] / "scripts" / "provision_demo_grants.py"
            subprocess.run([sys.executable, str(script), "--tenant", "maison_demo", "--actor", "slice-a-harness",
                            "--company-config", str(profiles)], check=True, capture_output=True,
                           env={**os.environ, "GATEWAY_MIGRATION_DATABASE_URL": owner})
        app = conninfo.make_conninfo(admin_dsn, dbname=name, user=APP_ROLE, password=APP_PASSWORD)
        return {"GATEWAY_DATABASE_URL": app, "GATEWAY_MIGRATION_DATABASE_URL": owner}


class Provider:
    """The storefront API's own records. The only source the tests accept for effects."""

    def __init__(self, origin: str, admin_token: str):
        self.origin = origin
        self.admin = httpx.Client(base_url=origin, headers={"Authorization": f"Bearer {admin_token}"}, timeout=5)

    def close(self):
        self.admin.close()

    def returns(self) -> list[dict]:
        return self.admin.get("/_admin/returns").raise_for_status().json()

    def attempts(self, operation: str | None = None):
        counts = self.admin.get("/_admin/attempts").raise_for_status().json()
        return counts.get(operation, 0) if operation else counts

    def fault(self, operation: str, mode: str, times=1, delay_seconds=0.0):
        self.admin.post("/_admin/faults", json={"operation": operation, "mode": mode, "times": times,
                                                "delay_seconds": delay_seconds}).raise_for_status()

    def throttle(self, operation: str, times=1, retry_after=30):
        self.admin.post("/_admin/throttle", json={"operation": operation, "times": times,
                                                  "retry_after": retry_after}).raise_for_status()


class FixtureSite:
    def __init__(self, name: str, origin: str, admin_token: str):
        self.name, self.origin, self._admin = name, origin, {"X-Fixture-Admin": admin_token}

    def hits(self) -> dict:
        return httpx.get(self.origin + "/_fixture/hits", headers=self._admin, timeout=5).raise_for_status().json()


class Gateway:
    def __init__(self, origin: str, process, log_path: Path):
        self.origin, self.process, self.log_path = origin, process, log_path
        self.http = httpx.Client(base_url=origin, timeout=15)

    def close(self):
        self.http.close()

    def stop(self):
        """Terminate the gateway process (a restart is a new ``start_gateway`` on the same fleet)."""
        self.http.close()
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(10)

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""

    def submit(self, capability: str, inputs: dict, key: str | None = None, headers=AGENT, **body):
        return self.http.post("/v1/intents", headers={**headers, "Idempotency-Key": key or str(uuid4())},
                              json={"capability": capability, "input": inputs,
                                    "constraints": {"max_fee_cents": 0}, **body})

    def approve(self, intent: dict):
        return self.http.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                              json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})

    def get(self, intent: dict, headers=AGENT):
        return self.http.get(f"/v1/intents/{intent['id']}", headers=headers)

    def reconcile(self, intent: dict):
        return self.http.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR)

    def settle(self, intent: dict, timeout=15.0) -> dict:
        """Poll until the intent leaves the worker queue: settled, or pending for a reason other than
        ``operation_in_progress``. Inline (SQLite) writes are already there; PostgreSQL's worker sends them."""
        deadline = time.monotonic() + timeout
        while True:
            response = self.get(intent, OPERATOR)
            if response.status_code != 200:
                raise AssertionError(f"GET intent returned {response.status_code}: {response.text}\n{self.log()[-3000:]}")
            current = response.json()
            queued = current["status"] == "verification_pending" and \
                (current.get("error") or {}).get("code") == "operation_in_progress"
            if current["status"] in SETTLED or (current["status"] == "verification_pending" and not queued):
                return current
            if time.monotonic() > deadline:
                return current
            time.sleep(0.1)

    def workspace(self):
        return self.http.get("/v1/workspace", headers=OPERATOR)

    def routes(self) -> set[str]:
        return set(self.http.get("/openapi.json").raise_for_status().json()["paths"])
