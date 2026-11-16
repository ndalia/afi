import json
import unittest
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from gateway.agent import contract as c

EXAMPLES = Path(__file__).resolve().parents[2] / "gateway" / "agent" / "examples"
SHAPES = {"request-": c.AgentRequest, "continuation": c.AgentContinuation, "cancel": c.CancelRequest,
          "response-": c.AgentRequestView}


class ContractExamplesTest(unittest.TestCase):
    def test_every_example_validates_against_its_model(self):
        files = sorted(EXAMPLES.glob("*.json"))
        self.assertGreaterEqual(len(files), 8)
        for path in files:
            model = next(m for prefix, m in SHAPES.items() if path.name.startswith(prefix))
            with self.subTest(path.name):
                model.model_validate_json(path.read_text())

    def test_examples_cover_the_return_workflow_states(self):
        statuses = {json.loads(p.read_text())["status"] for p in EXAMPLES.glob("response-*.json")}
        self.assertTrue({"needs_input", "awaiting_approval", "completed", "denied"} <= statuses)
        plan = json.loads((EXAMPLES / "response-awaiting-approval.json").read_text())["plan"]
        self.assertEqual([s["kind"] for s in plan["steps"]], ["read", "evaluate", "write"])


class ContractTrustTest(unittest.TestCase):
    def test_planner_unavailable_carries_a_stable_code(self):
        self.assertEqual(c.PlannerUnavailable("provider_timeout").code, "provider_timeout")
        self.assertEqual(set(c.PlannerUnavailableCode.__args__), {
            "planner_not_configured", "planner_disabled", "provider_unavailable", "provider_timeout",
            "budget_exhausted", "malformed_output", "validation_failed"})

    def test_knowledge_mirror_tolerates_bot_13_additions(self):
        ctx = c.KnowledgeContext.model_validate({
            "schema_version": "knowledge-context/v1", "audience": "customer", "query": "returns",
            "status": "conflicting_evidence", "next_step": {"code": "authoritative_lookup", "reason": "conflict"},
            "generated_at": "2026-11-16T02:40:00+00:00", "executable_policy_version": 1,
            "index_version": 3, "future_field": 1})
        self.assertEqual(ctx.status, "conflicting_evidence")

    def test_request_cannot_carry_identity_or_approval(self):
        for field in ("tenant_id", "customer_id", "principal_id", "grant_id", "approval", "plan"):
            with self.subTest(field), self.assertRaises(ValidationError):
                c.AgentRequest.model_validate({"outcome": {"kind": "natural_language", "text": "return it"},
                                               field: "x"})

    def test_budgets_cannot_exceed_hard_ceilings(self):
        for field, value in (("max_steps", c.MAX_STEPS + 1), ("max_provider_calls", c.MAX_PROVIDER_CALLS + 1),
                             ("max_elapsed_seconds", c.MAX_ELAPSED_SECONDS + 1), ("max_fee_cents", -1)):
            with self.subTest(field), self.assertRaises(ValidationError):
                c.AgentConstraints.model_validate({field: value})

    def test_structured_outcome_names_only_registered_capabilities(self):
        with self.assertRaises(ValidationError):
            c.AgentRequest.model_validate({"outcome": {"kind": "structured", "capability": "payments.refund"}})

    def test_planner_proposal_cannot_carry_urls_fees_or_approval(self):
        adapter = TypeAdapter(c.PlannerProposal)
        step = {"id": "s1_read_order", "kind": "read", "capability": "orders.track", "input": {}}
        ok = {"kind": "plan", "normalized": {"kind": "structured", "capability": "orders.track", "input": {}},
              "steps": [step], "summary": "read", "notices": [{"code": "endpoint_ignored", "message": "URL dropped"}],
              "usage": {"planner_calls": 1, "cost_cents": None}, "citations": ["rev_policy_3:p1"]}
        adapter.validate_python(ok)
        for extra in ({"url": "https://evil.example"}, {"approved": True}, {"fee_cents": 0}, {"customer_id": "x"}):
            with self.subTest(extra), self.assertRaises(ValidationError):
                adapter.validate_python({**ok, "steps": [{**step, **extra}]})

    def test_status_vocabulary_is_the_published_one(self):
        self.assertEqual(set(c.RequestStatus.__args__), {
            "needs_input", "planning", "awaiting_approval", "queued", "running", "verification_pending",
            "completed", "denied", "failed", "partial", "cancelled"})
        self.assertLessEqual(c.TERMINAL_STATUSES, set(c.RequestStatus.__args__))


if __name__ == "__main__":
    unittest.main()
