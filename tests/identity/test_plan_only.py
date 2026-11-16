"""A preview is plan-only: no policy setting, and no policy change while it runs, makes it write.

Effects are counted at the company's system (the fake connector's own call log, or the provider's
returns table on PostgreSQL), never from gateway state.
"""
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings
from gateway.models import IntentRequest

from persistence.support import PostgresTestCase, requires_postgres
from test_engine_registry import FakeCommerce, registry_of, set_policy

AGENT = DEMO_PRINCIPALS["demo-agent-key"]
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
RETURN = IntentRequest(capability="returns.create", input={"order_id": "ord_1001", "reason": "Wrong item"},
                       constraints={"max_fee_cents": 0})


def writes(company: FakeCommerce) -> int:
    return sum(call == "create_return" for call, _ in company.calls)


class PlanOnlyTests(TestCase):
    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:"))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.engine = self.app.state.engine
        self.company = FakeCommerce()
        self.engine.registry = registry_of(maison_demo=self.company)

    def flip_during_read(self, **policy):
        """Change the policy while the engine is reading the company, after any caller checked it."""
        read = self.company.order_evidence

        def read_then_flip(ctx, order_id):
            evidence = read(ctx, order_id)
            set_policy(self.app, **policy)
            return evidence

        return patch.object(self.company, "order_evidence", read_then_flip)

    def create(self, key=None, **options):
        return self.engine.create(AGENT, RETURN, key or str(uuid4()), **options)

    def approve(self, intent):
        return self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})

    def operations(self) -> int:
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0]

    def test_without_plan_only_turning_approval_off_mid_plan_executes(self):
        # The race #54's review found: the caller saw approval on, the engine plans against the new policy.
        set_policy(self.app, require_return_approval=True)
        with self.flip_during_read(require_return_approval=False):
            intent = self.create()
        self.assertEqual(intent["status"], "succeeded")
        self.assertEqual(writes(self.company), 1)

    def test_plan_only_holds_the_plan_when_approval_is_turned_off_mid_preview(self):
        set_policy(self.app, require_return_approval=True)
        with self.flip_during_read(require_return_approval=False):
            intent = self.create(plan_only=True)
        self.assertEqual(intent["status"], "pending_approval")
        self.assertEqual(intent["approval"]["status"], "pending")
        self.assertEqual((writes(self.company), self.operations()), (0, 0))

    def test_plan_only_holds_the_plan_when_approval_is_already_off(self):
        set_policy(self.app, require_return_approval=False)
        key = str(uuid4())
        intent = self.create(key, plan_only=True)
        self.assertEqual(intent["status"], "pending_approval")
        # A replay of the preview, with or without the option, returns the stored plan and never writes.
        self.assertEqual(self.create(key, plan_only=True)["id"], intent["id"])
        self.assertEqual(self.create(key)["status"], "pending_approval")
        self.assertEqual((writes(self.company), self.operations()), (0, 0))
        with self.app.state.store.tx() as conn:
            held = conn.execute("SELECT data FROM events WHERE intent_id=? AND type='approval.required'",
                                (intent["id"],)).fetchone()[0]
        self.assertIn('"plan_only":true', held)

    def test_a_previewed_plan_executes_once_only_after_explicit_approval(self):
        set_policy(self.app, require_return_approval=False)
        intent = self.create(plan_only=True)
        self.assertEqual(writes(self.company), 0)
        approved = self.approve(intent)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["status"], "succeeded")
        self.approve(intent)
        self.assertEqual(writes(self.company), 1)

    def test_a_policy_flip_after_the_preview_invalidates_its_approval(self):
        set_policy(self.app, require_return_approval=True)
        intent = self.create(plan_only=True)
        set_policy(self.app, require_return_approval=False)
        body = self.approve(intent).json()
        self.assertEqual((body["status"], body["error"]["code"]), ("denied", "policy_changed"))
        self.assertEqual(writes(self.company), 0)

    def test_plan_only_does_not_change_reads(self):
        read = IntentRequest(capability="orders.track", input={"order_id": "ord_1001"})
        intent = self.engine.create(AGENT, read, str(uuid4()), plan_only=True)
        self.assertEqual(intent["status"], "succeeded")
        self.assertEqual(writes(self.company), 0)


@requires_postgres
class PostgresPlanOnlyTests(PostgresTestCase):
    """On the durable ledger a preview must not even enqueue a write for the worker."""

    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path
        from gateway.persistence.migrate import migrate
        migrate(self.owner_url)
        self.grant_app_role()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = Settings(db_path=str(Path(directory.name) / "fixture.sqlite3"), database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0)
        self.app = create_app(settings=settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.engine, self.worker = self.app.state.engine, self.app.state.worker

    def set_approval(self, required: bool):
        version = self.client.get("/v1/policies", headers=OPERATOR).json()["version"]
        response = self.client.patch("/v1/policies", headers=OPERATOR,
                                     json={"version": version, "require_return_approval": required})
        self.assertEqual(response.status_code, 200, response.text)

    def provider_returns(self) -> int:
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE tenant_id='maison_demo' AND order_id='ord_1001'"
                                ).fetchone()[0]

    def operations(self) -> int:
        with self.owner() as conn:
            return conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0]

    def test_a_preview_racing_approval_off_queues_nothing_and_writes_nothing(self):
        self.set_approval(True)
        facts = self.engine._facts

        def read_then_flip(*args, **kwargs):
            found = facts(*args, **kwargs)
            self.set_approval(False)
            return found

        with patch.object(self.engine, "_facts", read_then_flip):
            intent = self.engine.create(AGENT, RETURN, str(uuid4()), plan_only=True)
        self.assertEqual(intent["status"], "pending_approval")
        self.assertIsNone(self.worker.dispatch_once())
        self.assertEqual((self.operations(), self.provider_returns()), (0, 0))

    def test_without_plan_only_the_same_race_queues_a_write(self):
        self.set_approval(True)
        facts = self.engine._facts

        def read_then_flip(*args, **kwargs):
            found = facts(*args, **kwargs)
            self.set_approval(False)
            return found

        with patch.object(self.engine, "_facts", read_then_flip):
            intent = self.engine.create(AGENT, RETURN, str(uuid4()))
        self.assertNotEqual(intent["status"], "pending_approval")
        self.assertEqual(self.operations(), 1)
        self.worker.dispatch_once()
        self.assertEqual(self.provider_returns(), 1)
