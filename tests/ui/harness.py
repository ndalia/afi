"""Run the console against an isolated local gateway in a real browser.

Requires the optional browser dependency: `pip install -r tests/ui/requirements.txt`
and `python -m playwright install chromium`. Tests are skipped when it is absent.
"""
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx
import uvicorn

from gateway.app import create_app

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional dependency
    sync_playwright = None

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
ARTIFACTS = Path(os.getenv("UI_ARTIFACTS_DIR", Path(tempfile.gettempdir()) / "afi-ui-artifacts"))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipIf(sync_playwright is None, "playwright is not installed; see tests/ui/harness.py")
class ConsoleTestCase(unittest.TestCase):
    """One gateway with a fresh database and one browser page per test."""

    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        port = free_port()
        app = create_app(str(Path(self.tmp.name) / "gateway.db"))
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("gateway did not start")
            time.sleep(0.02)
        self.base = f"http://127.0.0.1:{port}"
        self.http = httpx.Client(base_url=self.base)
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page_errors = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))

    def tearDown(self):
        self.screenshot("final")
        self.context.close()
        self.http.close()
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.tmp.cleanup()
        self.assertEqual(self.page_errors, [], "console raised uncaught errors")

    def screenshot(self, label: str):
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(ARTIFACTS / f"{self.id().split('.')[-1]}-{label}.png"), full_page=True)

    def open(self, page: str = "overview"):
        self.page.goto(f"{self.base}/#{page}")
        if self.page.locator("body.signed-out").count():
            self.page.locator("#use-demo-credentials").click()
        self.page.locator("#connection.online").wait_for()

    def submit(self, capability: str, input: dict, key: str, max_fee: int = 0, headers=AGENT) -> dict:
        response = self.http.post("/v1/intents", headers={**headers, "Idempotency-Key": key},
                                  json={"capability": capability, "input": input, "constraints": {"max_fee_cents": max_fee}})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def policy(self) -> dict:
        return self.http.get("/v1/policies", headers=OPERATOR).json()

    def patch_policy(self, **changes) -> dict:
        response = self.http.patch("/v1/policies", headers=OPERATOR, json={"version": self.policy()["version"], **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def intent(self, intent_id: str) -> dict:
        return self.http.get(f"/v1/intents/{intent_id}", headers=OPERATOR).json()
