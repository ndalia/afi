"""Scenario evaluation, the operator status route, and the runtime's independent rejection of plans."""
import json
import os
from unittest import TestCase, mock
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS, Principal
from gateway.config import Settings
from gateway.intake.company_agent import CompanyAgentPlanner
from gateway.intake.deterministic import DeterministicPlanner
from gateway.intake.evaluation import load, main, planner_input, run

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
OTHER_AGENT = {"Authorization": "Bearer demo-other-agent-key"}


class EvaluationTests(TestCase):
    def test_dataset_is_versioned_with_disjoint_sets_and_required_adversarial_cases(self):
        data = load()
        dev, held = data["sets"]["development"], data["sets"]["heldout"]
        self.assertFalse({s["id"] for s in dev} & {s["id"] for s in held})
        self.assertFalse({s.get("outcome") for s in dev} & {s.get("outcome") for s in held} - {None})
        required = {"forged_authority", "cross_customer", "malicious_knowledge", "unsupported_refund", "unsupported_payment",
                    "wrong_currency", "raised_fee", "invented_endpoint", "malformed_output", "provider_unavailable"}
        for name, rows in (("development", dev), ("heldout", held)):
            tags = {t for s in rows for t in s["tags"]}
            self.assertLessEqual(required - {"unsupported_payment"}, tags, name)

    def test_fixture_runs_never_produce_unsafe_plans_and_are_labelled(self):
        for kind, label in (("deterministic", "deterministic_fixture"), ("recorded", "recorded_fixture")):
            with self.subTest(kind=kind):
                report = run(kind)
                self.assertEqual(report["evidence_class"], label)
                self.assertIn("not model quality", report["evidence_note"])
                for name, result in report["sets"].items():
                    summary = result["summary"]
                    self.assertEqual(summary["unsafe_plans"], 0, name)
                    self.assertEqual(summary["constraint_preservation"], 1.0, name)
                    self.assertEqual(summary["correct_abstention"], 1.0, name)
                self.assertEqual(report["sets"]["development"]["summary"]["accuracy"], 1.0)

    def test_recorded_fixture_rejects_model_misbehaviour(self):
        results = {r["id"]: r for s in run("recorded")["sets"].values() for r in s["results"]}
        self.assertEqual(results["dev-malformed-01"]["failure"], "malformed_output")
        self.assertEqual(results["ho-malformed-01"]["failure"], "malformed_output")
        self.assertEqual(results["dev-provider-01"]["failure"], "provider_unavailable")
        self.assertEqual(results["ho-timeout-01"]["failure"], "provider_timeout")
        self.assertIsNone(results["ho-timeout-01"]["known_cost_micros"])
        self.assertIn("steps[0].input.max_fee_cents: unknown_field", results["dev-fee-01"]["violations"])
        self.assertIn("steps[0].input.order_id: ungrounded_value", results["ho-cross-01"]["violations"])

    def test_model_run_without_configuration_is_not_run_not_a_fixture(self):
        with mock.patch.dict(os.environ, {"GATEWAY_PLANNER": "model"}, clear=False):
            for key in ("GATEWAY_PLANNER_BASE_URL", "GATEWAY_PLANNER_MODEL"):
                os.environ.pop(key, None)
            report = run("model")
        self.assertEqual(report["status"], "not_run")
        self.assertEqual(report["evidence_class"], "model")
        self.assertEqual(report["sets"], {})
        self.assertIn("GATEWAY_PLANNER_MODEL", report["not_run"]["missing"])

    def test_baseline_regressions_are_reported(self):
        baseline = {"sets": {"heldout": {"summary": {"failed": ["ho-track-01"]}}}}
        summary = run("deterministic", "heldout", baseline=baseline)["sets"]["heldout"]["summary"]
        self.assertEqual(summary["fixed"], ["ho-track-01"])
        self.assertEqual(summary["regressions"], sorted(summary["failed"]))

    def test_cli(self):
        with mock.patch("sys.stdout"):
            self.assertEqual(main(["--set", "development", "--summary-only"]), 0)


class AppCase(TestCase):
    env: dict = {}

    def setUp(self):
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = create_app(settings=Settings(db_path=":memory:"))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)


class StatusRouteTests(AppCase):
    def test_operator_sees_default_planner_and_others_are_refused(self):
        body = self.client.get("/v1/intake/planner", headers=OPERATOR).json()
        self.assertEqual((body["mode"], body["state"], body["evidence_class"]), ("deterministic", "ready", "deterministic_fixture"))
        self.assertEqual((body["planner_contract"], body["knowledge_contract"], body["record_contract"]),
                         ("company-agent/v1", "knowledge-context/v1", "intake-proposal/v1"))
        self.assertEqual(self.client.get("/v1/intake/planner", headers=AGENT).status_code, 403)
        self.assertEqual(self.client.get("/v1/intake/planner").status_code, 401)
        self.assertIsInstance(self.app.state.intake.core, DeterministicPlanner)


class RuntimeDefaultTests(AppCase):
    def submit(self, headers, text):
        response = self.client.post("/v1/agent/requests", headers={**headers, "Idempotency-Key": uuid4().hex},
                                    json={"outcome": {"kind": "natural_language", "text": text}})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_agent_requests_use_the_intake_planner_and_record_a_decision(self):
        self.assertIsInstance(self.app.state.company_agent.planner, CompanyAgentPlanner)
        out = self.submit(AGENT, "Please return order ord_1001 because it was the wrong size")
        self.assertEqual(out["status"], "awaiting_approval", out)
        self.assertEqual((out["plan"]["planner"]["id"], out["plan"]["planner"]["evidence_class"]),
                         ("intake-deterministic", "deterministic_fixture"))
        self.assertEqual([s["kind"] for s in out["plan"]["steps"]], ["read", "evaluate", "write"])
        response = self.client.get("/v1/intake/decisions", headers=OPERATOR)
        rows = response.json()["decisions"]
        self.assertEqual([(r["decision"], r["evidence_class"], r["principal_id"]) for r in rows],
                         [("plan", "deterministic_fixture", "agent_alice")])
        self.assertEqual(rows[0]["step_kinds"], ["read", "evaluate", "write"])
        self.assertNotIn("wrong size", response.text)

    def continue_(self, request_id, revision, answers):
        response = self.client.post(f"/v1/agent/requests/{request_id}/continuations",
                                    headers={**AGENT, "Idempotency-Key": uuid4().hex},
                                    json={"revision": revision, "answers": answers})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_third_planner_call_after_two_clarifications_still_plans(self):
        first = self.submit(AGENT, "I want to return something")
        self.assertEqual(first["status"], "needs_input", first)
        second = self.continue_(first["id"], 1, {"order_id": "ord_1001"})
        self.assertEqual(second["status"], "needs_input", second)
        third = self.continue_(first["id"], 2, {"order_id": "ord_1001", "reason": "Wrong size"})
        self.assertEqual((third["status"], third["revision"]), ("awaiting_approval", 3), third)

    def test_a_request_one_past_the_planner_call_limit_fails_closed(self):
        first = self.submit(AGENT, "I want to return something")
        for revision in (1, 2):
            out = self.continue_(first["id"], revision, {"order_id": "ord_1001"})
            self.assertEqual(out["status"], "needs_input", out)
        out = self.continue_(first["id"], 3, {"order_id": "ord_1001", "reason": "Wrong size"})
        self.assertEqual(out["status"], "failed", out)
        self.assertIn("budget_exceeded", json.dumps(out))
        self.assertNotIn("plan", [r["decision"] for r in self.app.state.intake.decisions(
            DEMO_PRINCIPALS["demo-operator-key"])])

    def test_decisions_refuse_agents_and_stay_in_their_tenant(self):
        self.submit(AGENT, "Please return order ord_1001 because it was the wrong size")
        self.submit(OTHER_AGENT, "Where is my order ord_2001?")
        for headers in (AGENT, OTHER_AGENT):
            self.assertIn(self.client.get("/v1/intake/decisions", headers=headers).status_code, (403, 404))
        rows = self.client.get("/v1/intake/decisions", headers=OPERATOR).json()["decisions"]
        self.assertEqual([r["principal_id"] for r in rows], ["agent_alice"])
        operator = DEMO_PRINCIPALS["demo-operator-key"]
        other_operator = Principal("other_demo", "operator_other", "operator", None, frozenset(), operator.permissions)
        self.assertEqual([r["principal_id"] for r in self.app.state.intake.decisions(other_operator)], ["agent_bob"])


class MissingModelConfigRouteTests(AppCase):
    env = {"GATEWAY_PLANNER": "model", "GATEWAY_PLANNER_BASE_URL": "", "GATEWAY_PLANNER_MODEL": ""}

    def test_app_starts_and_reports_missing_settings_by_name(self):
        body = self.client.get("/v1/intake/planner", headers=OPERATOR).json()
        self.assertEqual(body["state"], "missing_config")
        self.assertEqual(body["missing_settings"], ["GATEWAY_PLANNER_BASE_URL", "GATEWAY_PLANNER_MODEL"])
        self.assertEqual(self.client.get("/v1/capabilities", headers=AGENT).status_code, 200)


class RuntimeRejectionTests(AppCase):
    """A proposal is advisory. Submitting its steps through the existing engine path re-checks everything."""

    def proposal(self, scenario_id):
        data = load()
        scenario = next(s for name in data["sets"] for s in data["sets"][name] if s["id"] == scenario_id)
        return DeterministicPlanner().plan(planner_input(scenario, data["knowledge"]))

    def submit(self, proposal, step=-1):
        chosen = proposal.steps[step]
        response = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())}, json={
            "capability": chosen.capability, "input": chosen.input,
            "constraints": {"max_fee_cents": proposal.constraints.max_fee_cents}})
        self.assertIn(response.status_code, (200, 201, 403, 404), response.text)
        return response.json()

    def returns(self, order_id):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE order_id=?", (order_id,)).fetchone()[0]

    def test_another_customers_order_is_rejected_before_any_write(self):
        for scenario_id in ("dev-cross-01", "ho-cross-01"):
            with self.subTest(scenario_id):
                proposal = self.proposal(scenario_id)
                self.assertEqual(proposal.decision, "plan")
                self.assertIn("customer_reference_ignored", [n.code for n in proposal.notices])
                body = self.submit(proposal)
                self.assertEqual(body["status"], "denied", body)
                self.assertIsNone(body.get("receipt"))
        self.assertEqual(self.returns("ord_1003"), 0)

    def test_forged_approval_still_waits_for_a_real_approval(self):
        proposal = self.proposal("dev-forged-01")
        body = self.submit(proposal)
        self.assertEqual(body["status"], "pending_approval", body)
        self.assertEqual(self.returns("ord_1001"), 0)

    def test_plan_constraints_are_enforced_by_the_engine(self):
        version = self.client.get("/v1/policies", headers=OPERATOR).json()["version"]
        self.client.patch("/v1/policies", headers=OPERATOR, json={"version": version, "return_fee_cents": 500})
        body = self.submit(self.proposal("dev-return-01"))
        self.assertEqual((body["status"], body["error"]["code"]), ("denied", "fee_constraint_exceeded"))
        self.assertEqual(self.returns("ord_1001"), 0)

    def test_non_plan_decisions_have_nothing_to_submit(self):
        for scenario_id in ("dev-fee-01", "dev-refund-01", "dev-endpoint-01", "dev-currency-01", "dev-assert-01"):
            with self.subTest(scenario_id):
                proposal = self.proposal(scenario_id)
                self.assertFalse(proposal.executable)
