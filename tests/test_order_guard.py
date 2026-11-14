"""A second write on an order must wait until the earlier operation on it is resolved (finding F-01)."""
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.db import canonical, utcnow
from gateway.engine import Engine

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


class UnresolvedOrderOperationTests(TestCase):
    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:"))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, order_id="ord_1001"):
        response = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                                    json={"capability": "returns.create",
                                          "input": {"order_id": order_id, "reason": "Wrong item"},
                                          "constraints": {"max_fee_cents": 0}})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def commerce(self):
        return self.app.state.engine.registry.tenant("maison_demo").writer("returns.create")

    def approve(self, intent):
        response = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                    json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def operations(self):
        with self.app.state.store.tx() as conn:
            return dict(conn.execute("SELECT intent_id, state FROM operations").fetchall())

    def test_second_return_is_held_at_planning_and_approval_while_the_first_is_unresolved(self):
        first, second = self.submit(), self.submit()
        self.assertEqual(second["status"], "pending_approval")
        with patch.object(self.commerce(), "create_return", side_effect=TimeoutError) as create:
            self.assertEqual(self.approve(first)["status"], "verification_pending")
            held = self.approve(second)
            planned = self.submit()
        self.assertEqual(create.call_count, 1)
        self.assertEqual((held["status"], held["error"]["code"]), ("denied", "order_operation_unresolved"))
        self.assertEqual((planned["status"], planned["error"]["code"]), ("denied", "order_operation_unresolved"))
        self.assertEqual(self.operations(), {first["id"]: "unknown"})
        self.assertEqual(self.submit("ord_1004")["status"], "pending_approval")

    def test_terminal_operations_do_not_block_a_new_plan(self):
        first = self.submit()
        with patch.object(self.commerce(), "create_return", side_effect=TimeoutError):
            self.approve(first)
        for state in ("verified", "failed", "aborted"):
            with self.subTest(state), self.app.state.store.tx() as conn:
                conn.execute("UPDATE operations SET state=?", (state,))
            with self.subTest(state):
                self.assertEqual(self.submit()["status"], "pending_approval")
        for state in ("prepared", "unknown"):
            with self.subTest(state), self.app.state.store.tx() as conn:
                conn.execute("UPDATE operations SET state=?", (state,))
            with self.subTest(state):
                self.assertEqual(self.submit()["error"]["code"], "order_operation_unresolved")

    def test_operation_prepared_by_another_writer_is_rechecked_before_dispatch(self):
        intent = self.submit()
        prepare = Engine._prepare_operation

        def concurrent_writer_first(engine, conn, doc):
            # Another writer committed an operation on the same order after this plan was checked.
            request = {"order_id": doc["input"]["order_id"], "tenant_id": doc["tenant_id"]}
            conn.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?)",
                         ("op_other", doc["tenant_id"], "int_other", "op_other", "prepared",
                          canonical(request), None, utcnow(), utcnow()))
            return prepare(engine, conn, doc)

        with patch.object(Engine, "_prepare_operation", concurrent_writer_first), \
                patch.object(self.commerce(), "create_return") as create:
            held = self.approve(intent)
        create.assert_not_called()
        self.assertEqual((held["status"], held["error"]["code"]), ("denied", "order_operation_unresolved"))
        self.assertEqual(self.operations(), {"int_other": "prepared", intent["id"]: "aborted"})


if __name__ == "__main__":
    main()
