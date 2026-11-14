"""Operator permissions on the running gateway: each demo role reaches exactly its routes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from gateway.app import create_app


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


ROUTES = (
    ("GET", "/v1/intents", None, "viewer"),
    ("GET", "/v1/intents/int_missing", None, "viewer"),
    ("GET", "/v1/capabilities", None, "viewer"),
    ("GET", "/v1/metrics", None, "viewer"),
    ("GET", "/v1/policies", None, "viewer"),
    ("GET", "/v1/workspace", None, "viewer"),
    ("POST", "/v1/intents/int_missing/approval", {"decision": "deny", "plan_hash": "0" * 64}, "reviewer"),
    ("POST", "/v1/intents/int_missing/reconcile", None, "reviewer"),
    ("PATCH", "/v1/policies", {"version": 1}, "policy_editor"),
)
GRANTED = {
    "demo-viewer-key": {"viewer"},
    "demo-reviewer-key": {"viewer", "reviewer"},
    "demo-operator-key": {"viewer", "reviewer", "policy_editor"},
}


class OperatorPermissionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client = TestClient(create_app(db_path=str(Path(temp.name) / "test.db")))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_each_demo_operator_reaches_exactly_its_routes(self):
        for key, granted in GRANTED.items():
            for method, path, body, permission in ROUTES:
                with self.subTest(key=key, method=method, path=path):
                    response = self.client.request(method, path, headers=bearer(key), json=body)
                    detail = response.json().get("detail", {})
                    if permission in granted:
                        self.assertNotEqual(detail.get("code") if isinstance(detail, dict) else None,
                                            "permission_required")
                        self.assertNotIn(response.status_code, (401, 403))
                    else:
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(detail, {"code": "permission_required", "permission": permission,
                                                  "message": f"This action requires the {permission} permission"})

    def test_agents_keep_their_routes_and_never_reach_operator_routes(self):
        agent = bearer("demo-agent-key")
        self.assertEqual(self.client.get("/v1/capabilities", headers=agent).status_code, 200)
        response = self.client.get("/v1/metrics", headers=agent)
        self.assertEqual((response.status_code, response.json()["detail"]["code"]), (403, "operator_required"))

    def test_session_reports_the_operator_permissions(self):
        body = self.client.get("/v1/session", headers=bearer("demo-reviewer-key")).json()
        self.assertEqual(body, {"tenant_id": "maison_demo", "operator_id": "reviewer_demo",
                                "permissions": ["reviewer", "viewer"], "expires_at": None})
        everything = self.client.get("/v1/session", headers=bearer("demo-operator-key")).json()
        self.assertIn("optimization_reviewer", everything["permissions"])

    def test_session_refuses_agents(self):
        response = self.client.get("/v1/session", headers=bearer("demo-agent-key"))
        self.assertEqual((response.status_code, response.json()["detail"]["code"]), (403, "operator_required"))
