"""MCP stays off by default and the minimal install never needs the mcp extra."""
import importlib.util
import os
import subprocess
import sys
from unittest import TestCase, skipIf
from unittest.mock import patch

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings

MCP_INSTALLED = importlib.util.find_spec("mcp") is not None


class McpDefaultOffTests(TestCase):
    def test_settings_default_to_disabled(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GATEWAY_MCP_ENABLED", None)
            self.assertFalse(Settings.from_env().mcp_enabled)
        self.assertFalse(Settings(db_path=":memory:").mcp_enabled)
        for value in ("false", "0", "1", "yes", ""):
            with patch.dict(os.environ, {"GATEWAY_MCP_ENABLED": value}):
                self.assertFalse(Settings.from_env().mcp_enabled, value)

    def test_default_app_has_no_mcp_route_and_rest_description(self):
        app = create_app(settings=Settings(db_path=":memory:", log_access=False))
        paths = [getattr(route, "path", "") for route in app.routes]
        self.assertFalse([p for p in paths if p.startswith("/mcp")])
        schema = app.openapi()
        self.assertFalse([p for p in schema["paths"] if p.startswith("/mcp")])
        self.assertIn("not an MCP or A2A protocol implementation", schema["info"]["description"])
        with TestClient(app) as client:
            self.assertEqual(client.post("/mcp/", headers={"Authorization": "Bearer demo-agent-key"}).status_code, 404)

    def test_importing_the_app_does_not_import_the_sdk(self):
        code = "import sys, gateway.app; sys.exit(1 if any(m == 'mcp' or m.startswith('mcp.') for m in sys.modules) else 0)"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [os.getcwd(), os.environ.get("PYTHONPATH")]))}
        env.pop("GATEWAY_MCP_ENABLED", None)
        self.assertEqual(subprocess.run([sys.executable, "-c", code], env=env).returncode, 0)

    @skipIf(MCP_INSTALLED, "only meaningful in the minimal install")
    def test_enabling_without_the_extra_fails_clearly(self):
        with self.assertRaisesRegex(RuntimeError, r"pip install -e '\.\[mcp\]'"):
            create_app(settings=Settings(db_path=":memory:", mcp_enabled=True, log_access=False))
