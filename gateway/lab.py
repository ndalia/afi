"""Isolated localhost OIDC exercise; never use this factory for a deployment.

Run with ``uvicorn gateway.lab:create_app --factory --host 127.0.0.1 --port 8040``.
Only the named Keycloak test realm, sandbox HTTP fixtures and a local afi_* database
are accepted. Production IdentitySettings.load() retains its HTTPS requirement.
"""
from contextlib import asynccontextmanager
import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .company import load_profiles
from .config import Settings

ISSUER = "http://localhost:8180/realms/afi-test"
ORIGIN = "http://localhost:8040"
CLIENT_ID = "afi-lab"
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _local_database(value):
    from psycopg.conninfo import conninfo_to_dict
    info = conninfo_to_dict(value)
    if info.get("host") not in LOOPBACK or not info.get("dbname", "").startswith("afi_"):
        raise ValueError("The login lab requires a loopback PostgreSQL afi_* database")


def create_app():
    database = os.environ.get("AFI_LAB_DATABASE_URL")
    company = os.environ.get("AFI_LAB_COMPANY_CONFIG")
    migration = os.environ.get("AFI_LAB_MIGRATION_DATABASE_URL") or None
    if not database or not company:
        raise ValueError("Set AFI_LAB_DATABASE_URL and AFI_LAB_COMPANY_CONFIG for the local login lab")
    _local_database(database)
    if migration:
        _local_database(migration)
    scenario_owner = os.environ.get("AFI_LAB_SCENARIO_OWNER_URL") or None
    if scenario_owner:
        _local_database(scenario_owner)
        from psycopg.conninfo import conninfo_to_dict
        owner_info, app_info = map(conninfo_to_dict, (scenario_owner, database))
        if any(owner_info.get(key) != app_info.get(key) for key in ("host", "port", "dbname")):
            raise ValueError("Scenario owner access must belong to the same local lab database")
    profiles = load_profiles(company)
    for profile in profiles.values():
        if profile.environment != "sandbox":
            raise ValueError("The login lab accepts sandbox company profiles only")
        for connector in profile.connectors:
            url = urlsplit(str(connector.settings.get("base_url", "")))
            if (connector.kind != "http" or url.scheme != "http" or url.hostname not in LOOPBACK
                    or url.username or url.password or url.query or url.fragment):
                raise ValueError("The login lab accepts only loopback HTTP fixture connectors")

    from .app import create_app as gateway_app
    from .identity.oidc import OIDCClient, OIDCConfig
    from .identity.runtime import IdentityRuntime, IdentitySettings
    from .identity.store import SQLIdentityStore
    from .persistence.grants import PostgresGrantStore
    from .persistence.ledger import create_pool

    class LabOIDCClient(OIDCClient):
        async def begin(self, state, nonce, verifier):
            # The lab switches between two people in one browser, so bypass provider SSO reuse.
            url = urlsplit(await super().begin(state, nonce, verifier))
            return urlunsplit(url._replace(query=urlencode([
                *parse_qsl(url.query), ("prompt", "login")])))

    pool = create_pool(database)
    try:
        identity = IdentityRuntime(
            IdentitySettings(issuer=ISSUER, client_id=CLIENT_ID, public_origin=ORIGIN),
            LabOIDCClient(OIDCConfig(issuer=ISSUER, client_id=CLIENT_ID,
                                    redirect_uri=ORIGIN + "/auth/callback", local_test_mode=True)),
            SQLIdentityStore(pool), PostgresGrantStore(pool))
        app = gateway_app(settings=Settings(
            db_path=":memory:", demo=True, database_url=database, migration_database_url=migration,
            company_config=company, mcp_enabled=True, log_access=False), identity_runtime=identity)
    except Exception:
        pool.close()
        raise
    original_lifespan = app.router.lifespan_context
    from .lab_routes import ScenarioRuns, install_lab_routes
    runs = ScenarioRuns(scenario_owner, database, "data/login-lab/scenarios/latest.json") if scenario_owner else None
    public_runs = None
    if scenario_owner:
        from .public_scenario import run_public_catalog
        public_runs = ScenarioRuns(scenario_owner, database, "data/login-lab/scenarios/latest-public.json", run_public_catalog)
    profile = profiles.get("maison_demo")
    business_url = str(profile.connectors[0].settings["base_url"]) if profile and profile.connectors else None
    install_lab_routes(app, identity, runs, business_url, os.environ.get("AFI_LAB_PROVIDER_ADMIN_TOKEN"), public_runs)

    @asynccontextmanager
    async def lifespan(app):
        try:
            async with original_lifespan(app):
                yield
        finally:
            if runs:
                runs.close()
            if public_runs:
                public_runs.close()
            pool.close()

    app.router.lifespan_context = lifespan
    app.state.local_lab = True
    app.title = "AFI local login lab"
    app.description = "Local Keycloak sign-in with fictional commerce. No real business transactions."

    @app.middleware("http")
    async def label_lab(request, call_next):
        response = await call_next(request)
        response.headers["X-AFI-Environment"] = "local-login-lab"
        return response

    return app
