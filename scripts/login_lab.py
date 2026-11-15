#!/usr/bin/env python3
"""Run isolated local Keycloak, PostgreSQL, AFI and a separate fixture merchant.

Run with the project's Python environment. Docker uses an explicit context and
only containers bearing this lab's ownership label are started or stopped.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = ROOT / "data" / "login-lab"
LABEL = "dev.afi.login-lab"
ISSUER = "http://localhost:8180/realms/afi-test"
SCOPES = ["products.search", "orders.track", "returns.create"]
CONTAINERS = ("afi-login-lab-keycloak", "afi-login-lab-postgres")


def private_write(path, content):
    with open(path, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        stream.write(content)
    path.chmod(0o600)


def docker(context, *args, check=True):
    return subprocess.run(["docker", "--context", context, *args], check=check,
                          capture_output=True, text=True)


def owned_container(context, name):
    result = docker(context, "inspect", name, check=False)
    if result.returncode:
        return None
    record = json.loads(result.stdout)[0]
    if (record["Config"].get("Labels") or {}).get(LABEL) != "true":
        raise RuntimeError(f"Refusing to touch {name}: missing AFI lab ownership label")
    return record


def wait_http(url, timeout=120):
    import httpx
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=2, trust_env=False).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(.5)
    raise RuntimeError(f"Service did not become ready: {url}")


def ensure_runtime(context):
    if docker(context, "info", check=False).returncode:
        if context != "colima-afi-e2e" or not shutil.which("colima"):
            raise RuntimeError("Start your selected Docker engine, then run this launcher again")
        print("Starting the dedicated local AFI container runtime…", flush=True)
        subprocess.run(["colima", "start", "--profile", "afi-e2e", "--cpus", "2", "--memory", "3",
                        "--disk", "20", "--activate=false", "--ssh-config=false", "--mount", "none"], check=True)


def setup(context):
    import psycopg
    from psycopg import conninfo, sql
    from psycopg_pool import ConnectionPool
    from gateway.commerce import ConnectorRegistry, http_factory
    from gateway.company import load_profiles
    from gateway.identity.store import SQLIdentityStore
    from gateway.persistence.engine_store import open_engine_store
    from gateway.persistence.migrate import migrate

    ensure_runtime(context)

    DATA.mkdir(parents=True, exist_ok=True)
    DATA.chmod(0o700)
    state_path = DATA / "state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text())
        state_path.chmod(0o600)
    else:
        if any(owned_container(context, name) for name in CONTAINERS):
            raise RuntimeError("Lab containers exist but state.json is missing; restore its private backup")
        state = {name: secrets.token_urlsafe(32) for name in
                 ("owner_password", "app_password", "provider_token", "provider_admin")}
        private_write(state_path, json.dumps(state, indent=2))
    private_write(DATA / "postgres.env", "POSTGRES_USER=afi_lab_owner\nPOSTGRES_DB=afi_login_lab\n"
                  + "POSTGRES_PASSWORD=" + state["owner_password"] + "\n")
    if owned_container(context, CONTAINERS[1]) is None:
        volume = docker(context, "volume", "inspect", "afi-login-lab-postgres", check=False)
        if volume.returncode == 0 and (json.loads(volume.stdout)[0].get("Labels") or {}).get(LABEL) != "true":
            raise RuntimeError("Refusing to reuse the PostgreSQL volume: missing AFI lab ownership label")
        docker(context, "volume", "create", "--label", LABEL + "=true", "afi-login-lab-postgres")
        docker(context, "create", "--name", CONTAINERS[1], "--label", LABEL + "=true",
               "-p", "127.0.0.1:55440:5432", "--env-file", str(DATA / "postgres.env"),
               "-v", "afi-login-lab-postgres:/var/lib/postgresql/data", "postgres:17")
    docker(context, "start", CONTAINERS[1])
    if owned_container(context, CONTAINERS[0]) is None:
        docker(context, "create", "--name", CONTAINERS[0], "--label", LABEL + "=true",
               "-p", "127.0.0.1:8180:8080", "quay.io/keycloak/keycloak:26.8.2",
               "start-dev", "--hostname", "http://localhost:8180", "--import-realm")
        docker(context, "cp", str(ROOT / "scripts/fixtures"),
               CONTAINERS[0] + ":/opt/keycloak/data/import")
    docker(context, "start", CONTAINERS[0])
    owner = conninfo.make_conninfo(host="127.0.0.1", port=55440, dbname="afi_login_lab",
                                  user="afi_lab_owner", password=state["owner_password"])
    app = conninfo.make_conninfo(owner, user="afi_lab_app", password=state["app_password"])
    deadline = time.monotonic() + 60
    while True:
        try:
            with psycopg.connect(owner, connect_timeout=2):
                break
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                raise RuntimeError("Lab PostgreSQL did not become ready") from None
            time.sleep(.5)
    migrate(owner)
    with psycopg.connect(owner, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='afi_lab_app'").fetchone():
            conn.execute(sql.SQL("CREATE ROLE afi_lab_app LOGIN PASSWORD {}").format(sql.Literal(state["app_password"])))
        conn.execute("GRANT afi_app TO afi_lab_app")
    company = {"tenant_id": "maison_demo", "display_name": "AFI fixture merchant (local test)",
               "environment": "sandbox", "currency": "USD", "capabilities": SCOPES,
               "connectors": [{"id": "oms", "kind": "http", "provider": "Separate fixture merchant",
                               "roles": ["read", "write", "verify"],
                               "settings": {"base_url": "http://127.0.0.1:8041", "timeout_ms": 2000,
                                            "idempotent_writes": True, "lookup_by_operation": True},
                               "credential_ref": "MAISON_DEMO_OMS_TOKEN"}],
               "bindings": {"read": "oms", "write": "oms", "verify": "oms"}}
    profile_path = DATA / "company.json"
    profile_path.write_text(json.dumps(company, indent=2))
    profiles = list(load_profiles(str(profile_path)).values())
    registry = ConnectorRegistry.from_profiles(profiles, {"http": http_factory},
                                               credentials=lambda _: state["provider_token"])
    try:
        ledger = open_engine_store(app, owner, profiles, registry)
        ledger.pool.close()
    finally:
        registry.tenant("maison_demo").reader("products.search").close()
    with ConnectionPool(owner, min_size=1, max_size=1) as pool:
        identity = SQLIdentityStore(pool)
        # Re-provisioning explicitly invalidates old browser sessions.
        identity.put_account(ISSUER, "11111111-1111-4111-8111-111111111111", "operator", "maison_demo",
                             permissions=["viewer", "reviewer", "policy_editor"])
        identity.put_account(ISSUER, "22222222-2222-4222-8222-222222222222", "customer", "maison_demo",
                             customer_id="cus_alice")
        identity.put_client("maison_demo", "assistant", "Local test assistant", SCOPES)
    wait_http(ISSUER + "/.well-known/openid-configuration")
    return state, app, str(profile_path)


def run(context):
    for port in (8040, 8041):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                raise RuntimeError(f"Port {port} is in use; stop the previous AFI lab process first") from None
    state, database, company = setup(context)
    from psycopg.conninfo import make_conninfo
    owner = make_conninfo(host="127.0.0.1", port=55440, dbname="afi_login_lab",
                          user="afi_lab_owner", password=state["owner_password"])
    env = {**os.environ, "AFI_LAB_DATABASE_URL": database, "AFI_LAB_COMPANY_CONFIG": company,
           "MAISON_DEMO_OMS_TOKEN": state["provider_token"], "AFI_LAB_SCENARIO_OWNER_URL": owner,
           "AFI_LAB_PROVIDER_ADMIN_TOKEN": state["provider_admin"]}
    children = []
    logs = []
    try:
        for name, command in (
            ("provider", [sys.executable, "-m", "gateway.commerce.fake_provider", "--port", "8041",
                          "--db", str(DATA / "provider.db"), "--tenant-token", "maison_demo=" + state["provider_token"],
                          "--admin-token", state["provider_admin"]]),
            ("gateway", [sys.executable, "-m", "uvicorn", "gateway.lab:create_app", "--factory",
                         "--host", "127.0.0.1", "--port", "8040", "--no-access-log"])):
            log = open(DATA / (name + ".log"), "a")
            logs.append(log)
            children.append(subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=log))
        wait_http("http://localhost:8041/docs", timeout=20)
        wait_http("http://localhost:8040/healthz", timeout=20)
        print("AFI test dashboard: http://localhost:8040/lab", flush=True)
        print("Mock business: http://localhost:8040/mock-business | Customer consent: http://localhost:8040/delegate", flush=True)
        print("Test accounts and walkthrough: docs/local-login-lab.md. Ctrl-C stops Python services.", flush=True)
        while all(process.poll() is None for process in children):
            time.sleep(.5)
        raise RuntimeError("A lab service exited; inspect data/login-lab/*.log")
    finally:
        for process in children:
            if process.poll() is None:
                process.terminate()
        for process in children:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for log in logs:
            log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=("run", "setup", "stop"), default="run")
    parser.add_argument("--context", default="colima-afi-e2e", help="Explicit Docker context; never changes the active one")
    args = parser.parse_args()
    try:
        if args.command == "stop":
            for name in CONTAINERS:
                if owned_container(args.context, name):
                    docker(args.context, "stop", name)
            print("AFI lab containers stopped; data retained.")
        elif args.command == "setup":
            setup(args.context)
            print("AFI lab provider and database ready. Run without 'setup' to start AFI.")
        else:
            run(args.context)
    except KeyboardInterrupt:
        print("AFI Python services stopped. Run this script with 'stop' to stop the lab containers.")
    except subprocess.CalledProcessError as exc:
        # Docker output may include connection details; keep the error free of secrets.
        parser.exit(1, f"Docker operation failed (exit {exc.returncode}); check the selected context and lab containers.\n")
    except Exception as exc:
        parser.exit(1, f"Login lab failed ({type(exc).__name__}): {exc if isinstance(exc, RuntimeError) else 'check local setup and logs'}\n")


if __name__ == "__main__":
    main()
