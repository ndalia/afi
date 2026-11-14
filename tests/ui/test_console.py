"""Browser acceptance checks for the operator console (docs/devin/06-operator-console.md)."""
from tests.ui.harness import OPERATOR, ConsoleTestCase

RETURN = {"order_id": "ord_1001", "reason": "Wrong item"}


class ConsoleStates(ConsoleTestCase):
    def test_empty_workspace_shows_explicit_no_data_states(self):
        self.open()
        self.assertIn("Your first journey starts here", self.page.locator("#recent-journeys").inner_text())
        self.assertEqual(self.page.locator("#metric-total").inner_text(), "0")
        self.open("approvals")
        self.assertIn("Nothing awaiting review", self.page.locator("#approval-list").inner_text())
        self.assertIn("No uncertain writes", self.page.locator("#recovery-list").inner_text())

    def test_unreachable_gateway_shows_unavailable_not_empty(self):
        self.page.route("**/v1/**", lambda route: route.abort())
        self.page.goto(f"{self.base}/#journeys")
        self.page.locator("#connection.offline").wait_for()
        self.assertIn("Journeys unavailable", self.page.locator("#all-journeys").inner_text())
        self.assertEqual(self.page.locator("#journey-count").inner_text(), "Unavailable")
        self.assertTrue(self.page.locator("#save-policy").is_disabled())

    def test_untrusted_text_is_rendered_as_text(self):
        payload = "<img src=x onerror=window.__xss=1>"
        intent = self.submit("returns.create", {"order_id": "ord_1001", "reason": payload}, "xss-1")
        self.open("journeys")
        self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
        self.assertIn(payload, self.page.locator("#detail-plan").text_content())
        self.assertEqual(self.page.locator("#journey-dialog img").count(), 0)
        self.assertIsNone(self.page.evaluate("window.__xss"))


class ApprovalWorkflow(ConsoleTestCase):
    def open_review(self, intent):
        self.open("approvals")
        self.page.get_by_role("button", name="Review execution plan →").click()
        self.page.locator("#journey-dialog[open]").wait_for()
        self.assertIn(intent["approval"]["plan_hash"], self.page.locator("#detail-plan").text_content())

    def test_double_click_approval_sends_one_decision(self):
        intent = self.submit("returns.create", RETURN, "approve-1")
        self.open_review(intent)
        decisions = []
        self.page.on("request", lambda request: decisions.append(request.url) if request.url.endswith("/approval") else None)
        self.page.locator("#approve-intent").dblclick()
        self.page.locator("#detail-status .status-succeeded").wait_for()
        self.assertEqual(len(decisions), 1)
        self.assertEqual(self.intent(intent["id"])["status"], "succeeded")
        self.assertEqual(self.http.get("/v1/metrics", headers=OPERATOR).json()["connector_writes"], 1)

    def test_stale_approval_after_policy_change_is_denied(self):
        intent = self.submit("returns.create", RETURN, "stale-1")
        self.open_review(intent)
        self.patch_policy(return_window_days=45)
        self.page.locator("#approve-intent").click()
        self.page.locator("#detail-status .status-denied").wait_for()
        self.assertIn("policy_changed", self.page.locator("#detail-error").inner_text())
        self.assertEqual(self.intent(intent["id"])["approval"]["status"], "stale")
        self.assertEqual(self.http.get("/v1/metrics", headers=OPERATOR).json()["connector_writes"], 0)

    def test_pending_verification_is_reconciled_without_a_second_write(self):
        intent = self.submit("returns.create", {"order_id": "ord_1004", "reason": "Wrong item"}, "lost-1")
        self.open_review(intent)
        self.page.locator("#approve-intent").click()
        self.page.locator("#detail-status .status-verification_pending").wait_for()
        self.assertTrue(self.page.locator("#reconcile-intent").is_visible())
        self.assertFalse(self.page.locator("#approve-intent").is_visible())
        self.screenshot("verification-pending")
        self.page.locator("#reconcile-intent").click()
        self.page.locator("#detail-status .status-succeeded").wait_for()
        self.assertEqual(self.http.get("/v1/metrics", headers=OPERATOR).json()["connector_writes"], 1)

    def test_lost_approval_response_is_uncertain_and_reloads_the_journey(self):
        intent = self.submit("returns.create", RETURN, "lost-decision-1")
        self.open_review(intent)

        def lose_response(route):
            route.fetch()  # the gateway applies the approval and writes once...
            route.abort()  # ...but the browser never receives the response

        self.page.route("**/approval", lose_response)
        self.page.locator("#approve-intent").click()
        self.page.locator("#detail-status .status-succeeded").wait_for()
        self.assertIn("may have been applied", self.page.locator("#detail-error").inner_text())
        self.assertFalse(self.page.locator("#approve-intent").is_visible())
        self.assertEqual(self.http.get("/v1/metrics", headers=OPERATOR).json()["connector_writes"], 1)

    def test_decision_taken_elsewhere_reloads_the_journey(self):
        intent = self.submit("returns.create", RETURN, "elsewhere-1")
        self.open_review(intent)
        denied = self.http.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                json={"decision": "deny", "plan_hash": intent["approval"]["plan_hash"]})
        self.assertEqual(denied.status_code, 200, denied.text)
        self.page.locator("#approve-intent").click()
        self.page.locator("#detail-status .status-denied").wait_for()
        self.assertIn("no longer accepts", self.page.locator("#detail-error").inner_text())
        self.assertFalse(self.page.locator("#approve-intent").is_visible())
        self.assertEqual(self.http.get("/v1/metrics", headers=OPERATOR).json()["connector_writes"], 0)

    def test_other_tenant_journey_offers_no_operator_action(self):
        self.open("playground")
        self.page.select_option("#agent-profile", "other")
        self.page.get_by_role("button", name="Track an order", exact=False).first.click()
        self.page.select_option("#agent-profile", "other")
        self.page.locator("#submit-intent").click()
        self.page.locator("#open-latest-journey:not([hidden])").wait_for()
        self.page.locator("#open-latest-journey").click()
        self.page.locator("#journey-dialog[open]").wait_for()
        self.assertTrue(self.page.locator("#detail-action-area").is_hidden())
        self.assertEqual(self.http.get("/v1/intents", headers=OPERATOR).json()["items"], [])


class PolicyEditing(ConsoleTestCase):
    def test_concurrent_policy_edit_reports_conflict_and_reloads(self):
        self.open("policies")
        self.page.fill("#return-window", "40")
        current = self.patch_policy(return_window_days=50)
        self.page.locator("#save-policy").click()
        self.page.locator("#feedback.error").wait_for()
        self.assertIn("Reload the current policy", self.page.locator("#feedback-text").inner_text())
        self.page.wait_for_function(f"document.getElementById('policy-form').dataset.version === '{current['version']}'")
        self.assertEqual(self.page.input_value("#return-window"), "50")
        self.assertEqual(self.policy()["return_window_days"], 50)


class Playground(ConsoleTestCase):
    def test_lost_submit_response_is_uncertain_and_replay_keeps_the_key(self):
        self.open("playground")
        key = self.page.input_value("#idempotency-key")
        sent = []

        def lose_response(route):
            if route.request.method != "POST":
                return route.continue_()
            sent.append(route.request.headers["idempotency-key"])
            route.fetch()  # the gateway accepts the request...
            route.abort()  # ...but the browser never receives the response

        self.page.route("**/v1/intents", lose_response)
        self.page.locator("#submit-intent").click()
        self.page.locator("#feedback.error").wait_for()
        self.assertIn("may have been accepted", self.page.locator("#feedback-text").inner_text())
        self.assertEqual(self.page.locator("#response-status").inner_text(), "Response unavailable")
        self.page.unroute("**/v1/intents")
        self.page.fill("#request-input", '{"query": "edited after loss"}')
        self.page.locator("#replay-intent").click()
        self.page.locator("#feedback:not(.error)").wait_for()
        self.assertIn("Original intent retrieved", self.page.locator("#feedback-text").inner_text())
        items = self.http.get("/v1/intents", headers=OPERATOR).json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["input"], {"query": "serum"})
        self.assertEqual(sent, [key])


class Accessibility(ConsoleTestCase):
    def test_dialog_keyboard_focus_and_escape(self):
        intent = self.submit("orders.track", {"order_id": "ord_1001"}, "kbd-1")
        self.open("journeys")
        trigger = self.page.get_by_role("button", name=f"Inspect intent {intent['id']}")
        trigger.focus()
        self.page.keyboard.press("Enter")
        self.page.locator("#journey-dialog[open]").wait_for()
        self.assertTrue(self.page.evaluate("document.getElementById('journey-dialog').contains(document.activeElement)"))
        self.page.keyboard.press("Escape")
        self.page.locator("#journey-dialog:not([open])").wait_for(state="attached")
        self.assertTrue(self.page.evaluate("document.activeElement.getAttribute('aria-label')").startswith("Inspect intent"))

    def test_narrow_viewport_has_no_horizontal_overflow(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        for page in ("overview", "playground", "journeys", "approvals", "policies"):
            self.open(page)
            overflow = self.page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            self.assertLessEqual(overflow, 0, page)
