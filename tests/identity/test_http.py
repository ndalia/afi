from typing import Annotated
from unittest import TestCase

from fastapi import Depends, FastAPI, Header
from fastapi.testclient import TestClient

from gateway.engine import api_error
from gateway.identity import OperatorContext, OperatorPermission
from gateway.identity.demo import DemoIdentity
from gateway.identity.http import require_permission, session_view

demo = DemoIdentity(demo_mode=True)


def operator(authorization: Annotated[str, Header()]):
    actor = demo.authenticate(authorization.removeprefix("Bearer "))
    if not isinstance(actor, OperatorContext):
        raise api_error(403, "operator_required", "This route requires a business operator credential")
    return actor


def build_app() -> FastAPI:
    app = FastAPI()
    viewer = require_permission(OperatorPermission.VIEWER, operator)
    reviewer = require_permission(OperatorPermission.REVIEWER, operator)
    policy_editor = require_permission(OperatorPermission.POLICY_EDITOR, operator)

    @app.get("/intents")
    def intents(actor: Annotated[OperatorContext, Depends(viewer)]):
        return {"operator": actor.operator_id}

    @app.post("/intents/{intent_id}/approval")
    def approve(intent_id: str, actor: Annotated[OperatorContext, Depends(reviewer)]):
        return {"approved_by": actor.operator_id}

    @app.patch("/policies")
    def policies(actor: Annotated[OperatorContext, Depends(policy_editor)]):
        return {"edited_by": actor.operator_id}

    @app.get("/session")
    def session(actor: Annotated[OperatorContext, Depends(operator)]):
        return session_view(actor)

    return app


ROUTES = (("GET", "/intents", "viewer"), ("POST", "/intents/i1/approval", "reviewer"),
          ("PATCH", "/policies", "policy_editor"))


class PermissionDependencyTests(TestCase):
    def setUp(self):
        self.client = TestClient(build_app())

    def call(self, key, method, path):
        return self.client.request(method, path, headers={"Authorization": f"Bearer {key}"})

    def test_each_demo_operator_reaches_exactly_its_routes(self):
        allowed = {"demo-viewer-key": {"viewer"}, "demo-reviewer-key": {"viewer", "reviewer"},
                   "demo-operator-key": {"viewer", "reviewer", "policy_editor"}}
        for key, permissions in allowed.items():
            for method, path, permission in ROUTES:
                with self.subTest(key=key, path=path):
                    response = self.call(key, method, path)
                    if permission in permissions:
                        self.assertEqual(response.status_code, 200)
                    else:
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(response.json()["detail"]["code"], "permission_required")
                        self.assertEqual(response.json()["detail"]["permission"], permission)

    def test_agent_keys_are_refused_before_permission_checks(self):
        response = self.call("demo-agent-key", "GET", "/intents")
        self.assertEqual((response.status_code, response.json()["detail"]["code"]), (403, "operator_required"))

    def test_session_returns_only_the_console_fields(self):
        body = self.call("demo-reviewer-key", "GET", "/session").json()
        self.assertEqual(body, {"tenant_id": "maison_demo", "operator_id": "reviewer_demo",
                                "permissions": ["reviewer", "viewer"], "expires_at": None})
