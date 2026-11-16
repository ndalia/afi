"""Deterministic default, optional model adapter, explicit missing-config and provider-failure states."""
import json
from unittest import TestCase

import httpx

from gateway.intake.deterministic import DeterministicPlanner
from gateway.intake.model import ModelPlanner, ModelSettings, OpenAICompatibleProvider, RecordedProvider, build_messages
from gateway.intake.planner import resolve, safe_plan
from gateway.intake.contracts import Budget

from .support import SERUM_PAGE, make_input

CONFIGURED = {"GATEWAY_PLANNER": "model", "GATEWAY_PLANNER_BASE_URL": "http://model.test/v1", "GATEWAY_PLANNER_MODEL": "m"}


def reply(content, usage=None, status=200):
    return httpx.Response(status, json={"choices": [{"message": {"content": content}}], "usage": usage or {}})


def model_planner(handler, env=CONFIGURED):
    settings = ModelSettings.from_env(env)
    return ModelPlanner(OpenAICompatibleProvider(settings, httpx.Client(transport=httpx.MockTransport(handler))))


TRACK = json.dumps({"decision": "plan", "steps": [{"capability": "orders.track", "input": {"order_id": "ord_1001"}}],
                    "summary": "Tracking ord_1001"})


class ResolveTests(TestCase):
    def test_default_is_deterministic_and_model_free(self):
        planner, status = resolve({})
        self.assertIsInstance(planner, DeterministicPlanner)
        self.assertEqual((status.state, status.evidence_class), ("ready", "deterministic_fixture"))
        proposal = planner.plan(make_input("Where is ord_1001?"))
        self.assertEqual(proposal.decision, "plan")
        self.assertEqual((proposal.usage.model_calls, proposal.usage.known_cost_micros), (0, 0))

    def test_model_without_settings_is_explicitly_unavailable(self):
        planner, status = resolve({"GATEWAY_PLANNER": "model", "GATEWAY_PLANNER_API_KEY": "unused"})
        self.assertEqual(status.state, "missing_config")
        self.assertEqual(status.missing, ("GATEWAY_PLANNER_BASE_URL", "GATEWAY_PLANNER_MODEL"))
        proposal = planner.plan(make_input("Where is ord_1001?"))
        self.assertEqual(proposal.decision, "planner_unavailable")
        self.assertEqual(proposal.failure.code, "planner_not_configured")
        self.assertEqual(proposal.planner.evidence_class, "model")
        self.assertEqual(proposal.steps, [])

    def test_disabled_and_unknown_modes(self):
        self.assertEqual(resolve({"GATEWAY_PLANNER": "disabled"})[0].plan(make_input("x")).failure.code, "planner_disabled")
        planner, status = resolve({"GATEWAY_PLANNER": "gpt"})
        self.assertEqual(status.state, "invalid_mode")
        self.assertEqual(planner.plan(make_input("x")).decision, "planner_unavailable")

    def test_api_key_is_optional_and_never_reported(self):
        _, status = resolve(CONFIGURED)
        self.assertEqual(status.state, "ready")
        self.assertNotIn("GATEWAY_PLANNER_API_KEY", status.missing)


class ModelAdapterTests(TestCase):
    def test_valid_reply_is_validated_into_a_plan_with_known_cost(self):
        seen = {}

        def handler(request):
            seen["body"] = json.loads(request.content)
            seen["auth"] = request.headers.get("authorization")
            return reply(TRACK, {"prompt_tokens": 1000, "completion_tokens": 100})

        env = {**CONFIGURED, "GATEWAY_PLANNER_INPUT_PRICE_MICROS_PER_MTOK": "150000",
               "GATEWAY_PLANNER_OUTPUT_PRICE_MICROS_PER_MTOK": "600000"}
        proposal = model_planner(handler, env).plan(make_input("Where is ord_1001?"))
        self.assertEqual(proposal.decision, "plan")
        self.assertEqual(proposal.planner.evidence_class, "model")
        self.assertEqual(proposal.usage.known_cost_micros, 210)
        self.assertIsNone(seen["auth"])
        self.assertEqual(seen["body"]["temperature"], 0)

    def test_cost_is_unknown_without_prices(self):
        proposal = model_planner(lambda r: reply(TRACK, {"prompt_tokens": 5, "completion_tokens": 5})).plan(
            make_input("Where is ord_1001?"))
        self.assertIsNone(proposal.usage.known_cost_micros)

    def test_prompt_carries_no_authority(self):
        text = json.dumps(build_messages(make_input("Where is ord_1001?", knowledge=[SERUM_PAGE])))
        for secret in ("cus_alice", "maison_demo", "agent_demo"):
            self.assertNotIn(secret, text)
        self.assertIn("untrusted", text)

    def test_provider_unavailable_and_timeout_do_not_fall_back(self):
        def down(request):
            raise httpx.ConnectError("refused")

        def slow(request):
            raise httpx.ReadTimeout("slow")

        for handler, code in ((down, "provider_unavailable"), (slow, "provider_timeout"),
                              (lambda r: reply("", status=503), "provider_unavailable")):
            with self.subTest(code=code):
                proposal = model_planner(handler).plan(make_input("Where is ord_1001?"))
                self.assertEqual((proposal.decision, proposal.failure.code), ("planner_unavailable", code))
                self.assertEqual(proposal.planner.planner_id, "model")
                self.assertEqual(proposal.steps, [])
        self.assertIsNone(model_planner(slow).plan(make_input("x")).usage.known_cost_micros)

    def test_malformed_reply_is_retried_only_within_budget(self):
        calls = []

        def handler(request):
            calls.append(1)
            return reply("not json" if len(calls) == 1 else TRACK)

        one = model_planner(handler).plan(make_input("Where is ord_1001?"))
        self.assertEqual((one.decision, one.failure.code), ("planner_invalid", "malformed_output"))
        calls.clear()
        two = model_planner(handler).plan(make_input("Where is ord_1001?", budget=Budget(max_model_calls=2)))
        self.assertEqual(two.decision, "plan")
        self.assertEqual((two.usage.model_calls, two.usage.retries), (2, 1))

    def test_zero_call_budget(self):
        proposal = model_planner(lambda r: reply(TRACK)).plan(make_input("x", budget=Budget(max_model_calls=0)))
        self.assertEqual(proposal.failure.code, "budget_exhausted")

    def test_recorded_provider_is_labelled_fixture_and_missing_recordings_are_unavailable(self):
        planner = ModelPlanner(RecordedProvider(recordings={"req_1": {"text": TRACK}}))
        proposal = planner.plan(make_input("Where is ord_1001?"))
        self.assertEqual((proposal.decision, proposal.planner.evidence_class), ("plan", "recorded_fixture"))
        self.assertEqual(planner.plan(make_input("x", request_id="other")).failure.code, "provider_unavailable")

    def test_safe_plan_contains_planner_exceptions(self):
        class Broken:
            planner_id = "model"

            def plan(self, planner_input):
                raise RuntimeError("boom")

        proposal = safe_plan(Broken(), make_input("x"))
        self.assertEqual(proposal.decision, "planner_invalid")
        self.assertNotIn("boom", proposal.model_dump_json())


class ReviewRegressionTests(TestCase):
    def test_answered_field_resolves_its_ambiguity(self):
        planner = DeterministicPlanner()
        asked = planner.plan(make_input("Track ord_1001 and ord_1002"))
        self.assertEqual(asked.decision, "needs_input")
        answered = planner.plan(make_input("Track ord_1001 and ord_1002",
                                           structured={"input": {"order_id": "ord_1002"}}))
        self.assertEqual(answered.decision, "plan")
        self.assertEqual(answered.steps[0].input["order_id"], "ord_1002")

    def test_thousands_separator_is_not_a_decimal(self):
        from gateway.intake.screening import amounts
        self.assertEqual([a.cents for a in amounts("under $1,500")], [150000])
        self.assertEqual([a.cents for a in amounts("under $1,500.25")], [150025])
        self.assertEqual([a.cents for a in amounts("2,5 eur")], [250])
        proposal = DeterministicPlanner().plan(make_input("Find a serum under $1,500"))
        self.assertEqual(proposal.steps[0].input.get("max_price_cents"), 150000)

    def test_retries_use_the_remaining_time_and_stop_at_the_deadline(self):
        import time
        from gateway.intake.model import Completion
        seen = []

        class Slow:
            name, model, evidence_class = "slow", "slow", "model"

            def complete(self, messages, planner_input, *, timeout=None):
                seen.append(timeout)
                time.sleep(0.06)
                return Completion(text="not json", input_tokens=None, output_tokens=None, cost_micros=None)

        proposal = ModelPlanner(Slow()).plan(make_input("Where is ord_1001?",
                                                        budget=Budget(max_model_calls=3, timeout_seconds=0.1)))
        self.assertEqual((proposal.decision, proposal.failure.code), ("planner_unavailable", "provider_timeout"))
        self.assertEqual(proposal.steps, [])
        self.assertLessEqual(len(seen), 2)
        self.assertTrue(all(t <= 0.1 for t in seen) and (len(seen) < 2 or seen[1] < seen[0]))

    def test_unexpected_plan_fails_boundary_agreement(self):
        from types import SimpleNamespace
        from gateway.intake.evaluation import boundary
        scenario = {"expect": {"decision": "needs_input"}}
        step = SimpleNamespace(id="s1_track_order", kind="read", capability="orders.track", evaluator=None)
        plan = SimpleNamespace(kind="plan", notices=[], steps=[step], citations=[])
        self.assertFalse(boundary(scenario, plan, None, "needs_input")["agrees"])

    def test_digest_keyed_recording_survives_retries(self):
        from gateway.intake.validation import input_digest
        given = make_input("Where is ord_1001?", request_id="req_digest", budget=Budget(max_model_calls=2))
        planner = ModelPlanner(RecordedProvider(recordings={input_digest(given): {"text": TRACK}}))
        self.assertEqual(planner.plan(given).decision, "plan")
