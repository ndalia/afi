#!/usr/bin/env python3
"""Prepare or initialize the isolated hosted staging stack; never print secrets."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SCOPES = ["products.search", "orders.track", "returns.create"]


def domain(value):
    if (len(value) > 253 or not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", value)
            or value.endswith((".localhost", ".local", ".test", ".example"))):
        raise ValueError("Use a public DNS hostname you control, without scheme, port or path")
    return value


def write(path, value, mode):
    path.write_text(value)
    path.chmod(mode)


def prepare(destination, afi_domain, login_domain):
    domain(afi_domain)
    domain(login_domain)
    if afi_domain == login_domain:
        raise ValueError("AFI and Keycloak require distinct hostnames")
    if destination.exists():
        raise ValueError("Generated configuration already exists; preserve it and use the existing deployment")
    destination.mkdir(parents=True, mode=0o700)
    destination.chmod(0o700)
    values = {key: secrets.token_urlsafe(32) for key in (
        "POSTGRES_PASSWORD", "KEYCLOAK_DB_PASSWORD", "AFI_APP_DB_PASSWORD", "AFI_OIDC_CLIENT_SECRET",
        "KEYCLOAK_ADMIN_PASSWORD", "FIXTURE_PROVIDER_TOKEN", "FIXTURE_ADMIN_TOKEN")}
    values.update(AFI_DOMAIN=afi_domain, LOGIN_DOMAIN=login_domain)
    write(destination / ".env", "".join(f"{k}={v}\n" for k, v in values.items()), 0o600)
    accounts = {role: {"subject": str(uuid4()), "password": secrets.token_urlsafe(24)}
                for role in ("operator", "customer")}
    write(destination / "credentials.json", json.dumps(accounts, indent=2), 0o600)
    issuer = f"https://{login_domain}/realms/afi"
    write(destination / "identity.json", json.dumps({
        "issuer": issuer, "client_id": "afi-web", "public_origin": f"https://{afi_domain}",
        "client_secret_ref": "AFI_OIDC_CLIENT_SECRET"}, indent=2), 0o644)
    realm = {"realm": "afi", "displayName": "AFI staging", "enabled": True, "sslRequired": "all",
             "registrationAllowed": False, "resetPasswordAllowed": False,
             "clients": [{"clientId": "afi-web", "enabled": True, "publicClient": False,
                          "secret": values["AFI_OIDC_CLIENT_SECRET"], "standardFlowEnabled": True,
                          "implicitFlowEnabled": False, "directAccessGrantsEnabled": False,
                          "redirectUris": [f"https://{afi_domain}/auth/callback"],
                          "webOrigins": [f"https://{afi_domain}"],
                          "attributes": {"pkce.code.challenge.method": "S256"}}],
             "users": [{"id": info["subject"], "username": role, "firstName": "Staging",
                        "lastName": role.title(), "email": f"{role}@example.test", "emailVerified": True,
                        "enabled": True, "credentials": [{"type": "password", "value": info["password"],
                                                          "temporary": False}]}
                       for role, info in accounts.items()]}
    write(destination / "realm.json", json.dumps(realm, indent=2), 0o644)
    companies = destination / "companies"
    companies.mkdir(mode=0o755)
    write(companies / "sandbox.json", json.dumps({
        "tenant_id": "maison_demo", "display_name": "AFI staging fixture merchant", "environment": "sandbox",
        "currency": "USD", "capabilities": SCOPES,
        "connectors": [{"id": "oms", "kind": "http", "provider": "Isolated fixture merchant",
                        "roles": ["read", "write", "verify"], "credential_ref": "MAISON_DEMO_OMS_TOKEN",
                        "settings": {"base_url": f"https://{afi_domain}:8443", "timeout_ms": 2000,
                                     "idempotent_writes": True, "lookup_by_operation": True}}],
        "bindings": {"read": "oms", "write": "oms", "verify": "oms"}}, indent=2), 0o644)


def initialize():
    import psycopg
    from psycopg import conninfo, sql
    from psycopg_pool import ConnectionPool
    from gateway.company import load_profiles
    from gateway.commerce import ConnectorRegistry, http_factory
    from gateway.identity.store import SQLIdentityStore
    from gateway.persistence.engine_store import open_engine_store
    from gateway.persistence.migrate import migrate
    owner = conninfo.make_conninfo(host="postgres", dbname="postgres", user="postgres",
                                  password=os.environ["POSTGRES_PASSWORD"])
    with psycopg.connect(owner, autocommit=True) as conn:
        for role, variable in (("keycloak", "KEYCLOAK_DB_PASSWORD"), ("afi_app_login", "AFI_APP_DB_PASSWORD")):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(os.environ[variable])))
        for name, role in (("keycloak", "keycloak"), ("afi", "postgres")):
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone():
                conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(role)))
    owner = conninfo.make_conninfo(owner, dbname="afi")
    migrate(owner)
    with psycopg.connect(owner, autocommit=True) as conn:
        conn.execute("GRANT afi_app TO afi_app_login")
    profiles = list(load_profiles("/config/companies").values())
    registry = ConnectorRegistry.from_profiles(profiles, {"http": http_factory})
    try:
        ledger = open_engine_store(os.environ["GATEWAY_DATABASE_URL"], owner, profiles, registry)
        ledger.pool.close()
    finally:
        registry.tenant("maison_demo").reader("products.search").close()
    realm = json.loads(Path("/config/realm.json").read_text())
    issuer = json.loads(Path("/config/identity.json").read_text())["issuer"]
    with ConnectionPool(owner, min_size=1, max_size=1) as pool:
        store = SQLIdentityStore(pool)
        for account in realm["users"]:
            role = account["username"]
            store.put_account(issuer, account["id"], role, "maison_demo",
                              customer_id="cus_alice" if role == "customer" else None,
                              permissions=["viewer", "reviewer", "policy_editor"] if role == "operator" else [])
        store.put_client("maison_demo", "staging-assistant", "AFI staging test assistant", SCOPES)


def provider():
    import uvicorn
    from gateway.commerce.fake_provider import create_provider_app
    app = create_provider_app("/app/data/provider.db", {"maison_demo": os.environ["FIXTURE_PROVIDER_TOKEN"]},
                              os.environ["FIXTURE_ADMIN_TOKEN"])
    uvicorn.run(app, host="0.0.0.0", port=8100, log_level="warning", access_log=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    config = sub.add_parser("prepare")
    config.add_argument("--afi-domain", required=True, type=domain)
    config.add_argument("--login-domain", required=True, type=domain)
    config.add_argument("--output", type=Path, default=ROOT / "deploy/hosted/generated")
    sub.add_parser("initialize")
    sub.add_parser("provider")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.output, args.afi_domain, args.login_domain)
            print("Private staging configuration created. Keep generated/ out of Git and shared logs.")
        elif args.command == "initialize":
            initialize()
            print("Staging database and trusted fixture identities initialized.")
        else:
            provider()
    except Exception as exc:
        parser.exit(1, f"Hosted setup failed ({type(exc).__name__}); inspect configuration privately.\n")


if __name__ == "__main__":
    main()
