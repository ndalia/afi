"""The explicit local login lab cannot point at deployed services or mock authority."""
import importlib.util
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from gateway.lab import create_app
from tests.persistence.support import PostgresTestCase, requires_postgres


class LoginLabBoundaryTests(TestCase):
    def test_explicit_database_and_company_are_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "AFI_LAB_DATABASE_URL"):
                create_app()

    @skipUnless(importlib.util.find_spec("psycopg"), "install the postgres extra")
    def test_remote_or_shared_database_is_refused_before_connecting(self):
        for database in ("postgresql://someone@db.example.com/afi_lab",
                         "postgresql://someone@127.0.0.1/company"):
            with self.subTest(database=database), patch.dict(os.environ, {
                    "AFI_LAB_DATABASE_URL": database, "AFI_LAB_COMPANY_CONFIG": "unused"}, clear=True):
                with self.assertRaisesRegex(ValueError, "loopback PostgreSQL afi_"):
                    create_app()

    @skipUnless(importlib.util.find_spec("psycopg"), "install the postgres extra")
    def test_real_provider_and_mock_profiles_are_refused_before_connecting(self):
        for environment, kind, url in (("live", "http", "http://127.0.0.1:8050"),
                                        ("sandbox", "http", "https://business.example.com"),
                                        ("sandbox", "demo", "http://localhost:8050")):
            profile = SimpleNamespace(environment=environment, connectors=[
                SimpleNamespace(kind=kind, settings={"base_url": url})])
            with self.subTest(environment=environment, kind=kind, url=url), patch.dict(os.environ, {
                    "AFI_LAB_DATABASE_URL": "postgresql://someone@127.0.0.1/afi_lab",
                    "AFI_LAB_COMPANY_CONFIG": "unused"}, clear=True), patch(
                    "gateway.lab.load_profiles", return_value={"test": profile}):
                with self.assertRaisesRegex(ValueError, "login lab accepts"):
                    create_app()


@requires_postgres
@skipUnless(all(importlib.util.find_spec(name) for name in ("authlib", "mcp")),
            "install the identity and mcp extras")
class LoginLabPostgresTests(PostgresTestCase):
    def test_local_factory_uses_real_identity_without_demo_credential_fallback(self):
        from gateway.persistence.migrate import migrate
        migrate(self.owner_url)
        self.grant_app_role()
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "company.json"
            profile.write_text(json.dumps({
                "tenant_id": "maison_demo", "display_name": "Local test business", "environment": "sandbox",
                "capabilities": ["orders.track"], "connectors": [{
                    "id": "oms", "kind": "http", "provider": "Local fixture", "roles": ["read"],
                    "credential_ref": "AFI_LAB_PROVIDER_TOKEN", "settings": {"base_url": "http://localhost:8050"}}],
                "bindings": {"read": "oms"}}))
            with patch.dict(os.environ, {
                    "AFI_LAB_DATABASE_URL": self.app_url, "AFI_LAB_MIGRATION_DATABASE_URL": self.owner_url,
                    "AFI_LAB_COMPANY_CONFIG": str(profile), "AFI_LAB_PROVIDER_TOKEN": "local-fixture"}, clear=True):
                app = create_app()
                with patch("gateway.identity.oidc.OIDCClient.begin", new=AsyncMock(
                        return_value="http://localhost:8180/authorize?state=one&code_challenge=two")):
                    authorization = asyncio.run(app.state.identity.oidc.begin("one", "nonce", "verifier"))
                    self.assertEqual(parse_qs(urlsplit(authorization).query), {
                        "state": ["one"], "code_challenge": ["two"], "prompt": ["login"]})
                with TestClient(app, base_url="http://localhost:8040") as client:
                    health = client.get("/healthz")
                    self.assertEqual(health.json()["mode"], "oidc")
                    self.assertEqual(health.headers["X-AFI-Environment"], "local-login-lab")
                    self.assertEqual(client.get("/v1/session", headers={
                        "Authorization": "Bearer demo-operator-key"}).status_code, 401)
                    self.assertEqual(client.get("/v1/auth/config").json()["mode"], "oidc")
                    self.assertTrue(app.state.identity.oidc.config.local_test_mode)
                self.assertTrue(app.state.identity.store.database.closed)


class LauncherRuntimeTests(TestCase):
    def test_only_the_dedicated_colima_runtime_is_started_without_switching_context(self):
        from scripts.login_lab import ensure_runtime
        with patch('scripts.login_lab.docker', return_value=SimpleNamespace(returncode=1)), patch(
                'scripts.login_lab.shutil.which', return_value='/usr/local/bin/colima'), patch(
                'scripts.login_lab.subprocess.run') as command:
            ensure_runtime('colima-afi-e2e')
            args = command.call_args.args[0]
            self.assertIn('afi-e2e', args)
            self.assertIn('--activate=false', args)
            self.assertIn('--ssh-config=false', args)
            command.reset_mock()
            with self.assertRaisesRegex(RuntimeError, 'selected Docker engine'):
                ensure_runtime('another-project')
            command.assert_not_called()
