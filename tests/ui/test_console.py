"""Browser acceptance checks for the operator console (docs/devin/06-operator-console.md)."""
import json

from tests.ui.harness import AGENT, OPERATOR, ConsoleTestCase

RETURN = {"order_id": "ord_1001", "reason": "Wrong item"}


class ChatStates(ConsoleTestCase):
    def test_chat_off_is_informational_and_disables_controls(self):
        self.open("chat")
        status = self.page.locator("#chat-status.environment-notice")
        status.wait_for()
        self.assertIn("Console chat is off", status.inner_text())
        self.assertNotIn("error", status.get_attribute("class").split())
        for control in ("question", "send", "repeat", "clear"):
            self.assertTrue(self.page.locator(f"#chat-{control}").is_disabled())
        question = self.page.locator("#chat-question")
        self.assertEqual(question.evaluate("node => getComputedStyle(node).cursor"), "not-allowed")
        self.assertEqual(question.evaluate("node => getComputedStyle(node).backgroundColor"),
                         question.evaluate("node => getComputedStyle(node).borderTopColor"))

    def test_ready_chat_enables_controls_and_preserves_busy_state(self):
        self.page.route("**/v1/console-chat/status", lambda route: route.fulfill(
            json={"enabled": True, "ready": True, "message": "Ready for questions."}))
        self.open("chat")
        self.page.locator("#chat-status").filter(has_text="Ready for questions.").wait_for()
        for control in ("question", "send", "clear"):
            self.assertTrue(self.page.locator(f"#chat-{control}").is_enabled())
        self.assertTrue(self.page.locator("#chat-repeat").is_disabled())
        self.assertEqual(self.page.locator("#chat-question").get_attribute("placeholder"),
                         "What does Stripe focus on, and what does it build?")
        pending = []
        self.page.route("**/v1/console-chat/messages", lambda route: pending.append(route))
        self.page.fill("#chat-question", "What does Stripe build?")
        self.page.locator("#chat-send").click()
        self.page.locator("#chat-status").filter(has_text="Retrieving through MCP").wait_for()
        for control in ("question", "send", "repeat", "clear"):
            self.assertTrue(self.page.locator(f"#chat-{control}").is_disabled())
        self.assertEqual(len(pending), 1)
        pending[0].fulfill(json={
            "answer": "Stripe builds payments tools.", "status": "answered", "model": "codex",
            "duration_ms": 20, "citations": [], "tool_calls": []})
        self.page.locator("#chat-status").filter(has_text="Answer complete.").wait_for()
        self.assertTrue(self.page.locator("#chat-repeat").is_enabled())

    def test_chat_configuration_and_request_failures_remain_errors(self):
        for failure in ("configuration", "request"):
            with self.subTest(failure=failure):
                self.page.unroute("**/v1/console-chat/status")
                self.page.route("**/v1/console-chat/status", lambda route: route.fulfill(
                    json={"enabled": True, "ready": False, "message": "Publish the prepared Stripe public page before using chat."}
                ) if failure == "configuration" else route.abort())
                self.open("chat")
                self.page.locator("#chat-status.error").wait_for()
                self.assertNotIn("environment-notice", self.page.locator("#chat-status").get_attribute("class").split())
                for control in ("question", "send", "repeat", "clear"):
                    self.assertTrue(self.page.locator(f"#chat-{control}").is_disabled())


class ConsoleStates(ConsoleTestCase):
    def test_needs_input_receipt_omits_unevaluated_grant(self):
        intent = self.submit("returns.create", {}, "receipt-needs-input")
        self.assertEqual(intent["status"], "needs_input")
        self.open("journeys")
        self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
        card = self.page.locator(".receipt-card")
        card.wait_for()
        authorization = card.locator("dd").nth(1)
        self.assertIn("Not evaluated", authorization.inner_text())
        self.assertNotIn("Grant:", authorization.text_content())
        self.assertEqual(authorization.locator(".receipt-scope").inner_text().strip(), "Scope: returns.create")
        self.assertEqual(authorization.locator(".receipt-scope").evaluate(
            "node => getComputedStyle(node).display"), "block")
        self.page.evaluate("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async text => { window.receiptCopy = text; }}})")
        self.page.get_by_role("button", name="Copy receipt", exact=True).click()
        self.assertIn("authorization check. Scope: returns.create", self.page.evaluate("window.receiptCopy"))

    def test_denied_authorization_preserves_grant_and_sentence_separator(self):
        intent = self.submit("returns.create", {**RETURN, "order_id": "ord_2001"}, "receipt-auth-denied")
        self.open("journeys")
        self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
        authorization = self.page.locator(".receipt-card dd").nth(1)
        self.assertEqual(authorization.text_content(),
                         "Denied — The order is unavailable to this customer. Grant: grant_demo_alice Scope: returns.create")
        self.assertEqual(authorization.locator(".receipt-scope").inner_text().strip(), "Scope: returns.create")
        for reason in ("Access denied.", "Access denied!", "Access denied?"):
            with self.subTest(reason=reason):
                rendered = self.page.evaluate("""reason => receiptRows({
                    authorization: {decision: 'denied', reason, grant_id: 'grant_demo_alice', scope: 'returns.create'},
                    requested_by: {}, operator_decision: {}, company_confirmation: {}, unresolved: []
                })[1][1].map(part => typeof part === 'string' ? part : part.textContent).join('')""", reason)
                self.assertEqual(rendered, f"Denied — {reason} Grant: grant_demo_alice Scope: returns.create")

    def test_plain_language_receipt_renders(self):
        intent = self.submit("returns.create", RETURN, "receipt-ui")
        self.open("journeys")
        self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
        self.page.locator(".receipt-card").wait_for()
        card = self.page.locator(".receipt-card")
        self.assertIn("waiting for operator approval", card.inner_text())
        self.assertIn("Simulated: fixture/test provider data", card.inner_text())
        self.assertIn("grant_demo_alice", card.inner_text())
        self.assertIn("Still unresolved", card.text_content())
        self.assertIn("Waiting for an operator", card.text_content())
        self.assertIn("Allowed — customer grant grant_demo_alice covers starting a return", card.text_content())
        self.assertIn("Not confirmed by the company's system", card.text_content())
        self.assertTrue(self.page.locator("#operation-receipt").evaluate(
            "section => !!(section.compareDocumentPosition(document.querySelector('#detail-events')) & Node.DOCUMENT_POSITION_FOLLOWING)"))
        self.assertEqual(self.page.get_by_role("button", name="Copy receipt", exact=True).count(), 1)
        self.screenshot("receipt")

    def test_approved_receipt_wording_timestamps_and_copy(self):
        intent = self.submit("returns.create", RETURN, "receipt-approved")
        response = self.http.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                  json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.page.set_viewport_size({"width": 1280, "height": 1200})
        self.open("journeys")
        self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
        card = self.page.locator(".receipt-card")
        card.wait_for()
        self.assertIn("agent_alice, acting for customer cus_alice", card.text_content())
        self.assertIn("Approved by operator_demo", card.text_content())
        self.assertIn("Confirmed by Local demo commerce · return ", card.text_content())
        self.assertEqual(card.locator(".receipt-outcome.status-succeeded").inner_text(), "Completed")
        self.assertEqual(card.locator(".receipt-time").count(), 3)
        for timestamp in card.locator(".receipt-time").all():
            self.assertEqual(timestamp.evaluate("node => getComputedStyle(node).whiteSpace"), "nowrap")
            self.assertEqual(timestamp.locator("xpath=..").evaluate(
                "node => node.scrollWidth <= node.clientWidth"), True)
        self.page.evaluate("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async text => { window.receiptCopy = text; }}})")
        self.page.get_by_role("button", name="Copy receipt", exact=True).click()
        copied = self.page.evaluate("window.receiptCopy")
        self.assertIn("Operator decision: Approved by operator_demo", copied)
        self.assertIn("Company confirmation: Confirmed by Local demo commerce", copied)
        self.assertIn("Authorization: Allowed — customer grant grant_demo_alice covers starting a return", copied)
        self.page.locator("#operation-receipt").scroll_into_view_if_needed()
        self.screenshot("approved-verified-receipt")

    def test_denied_receipt_uses_operator_wording(self):
        intent = self.submit("returns.create", RETURN, "receipt-denied")
        self.http.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                       json={"decision": "deny", "plan_hash": intent["approval"]["plan_hash"]}).raise_for_status()
        self.open("journeys")
        self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
        card = self.page.locator(".receipt-card")
        card.wait_for()
        self.assertIn("Declined by operator_demo", card.text_content())
        self.assertEqual(card.locator(".receipt-outcome.status-denied").inner_text(), "Denied")

    def test_read_receipts_describe_capability_in_plain_language(self):
        for capability, input, activity in [
            ("orders.track", {"order_id": "ord_1001"}, "tracking an order"),
            ("products.search", {}, "searching products"),
        ]:
            with self.subTest(capability=capability):
                intent = self.submit(capability, input, f"receipt-{capability}")
                self.open("journeys")
                self.page.locator("#refresh-button").click()
                self.page.get_by_role("button", name=f"Inspect intent {intent['id']}").click()
                card = self.page.locator(".receipt-card")
                card.wait_for()
                self.assertIn(f"covers {activity}", card.text_content())
                self.assertIn("Not required", card.text_content())
                self.assertIn("Retrieved from Local demo commerce", card.text_content())
                self.page.locator("#close-dialog").click()

    def test_empty_workspace_shows_explicit_no_data_states(self):
        self.open()
        self.assertIn("Your first journey starts here", self.page.locator("#recent-journeys").inner_text())
        self.assertEqual(self.page.locator("#metric-total").inner_text(), "0")
        self.open("approvals")
        self.assertIn("Nothing awaiting review", self.page.locator("#approval-list").inner_text())
        self.assertIn("No uncertain writes", self.page.locator("#recovery-list").inner_text())

    def test_unreachable_gateway_shows_unavailable_not_empty(self):
        self.open("journeys")
        self.page.route("**/v1/**", lambda route: route.abort())
        self.page.reload()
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


class SignIn(ConsoleTestCase):
    def sign_in(self, operator: str, agent: str = ""):
        self.page.goto(self.base)
        self.page.fill("#operator-credential", operator)
        self.page.fill("#agent-credential", agent)
        self.page.locator("#sign-in-submit").click()

    def test_console_assets_embed_no_credentials(self):
        for asset in ("/", "/static/app.js"):
            body = self.http.get(asset).text
            for token in ("demo-operator-key", "demo-agent-key", "demo-other-agent-key"):
                self.assertNotIn(token, body, asset)

    def test_unknown_credential_is_refused_without_loading_data(self):
        reads = []
        self.page.on("request", lambda request: reads.append(request.url) if "/v1/intents" in request.url else None)
        self.sign_in("not-a-real-key")
        self.page.locator("#sign-in-error:not([hidden])").wait_for()
        self.assertIn("Operator credential was not recognized", self.page.locator("#sign-in-error").inner_text())
        self.assertTrue(self.page.locator("#page-overview").is_hidden())
        self.assertEqual(reads, [])

    def test_agent_credential_cannot_sign_in_as_operator(self):
        self.sign_in("demo-agent-key")
        self.page.locator("#sign-in-error:not([hidden])").wait_for()
        self.assertIn("requires a business operator credential", self.page.locator("#sign-in-error").inner_text())
        self.assertTrue(self.page.locator("#page-overview").is_hidden())

    def test_operator_without_agent_credential_cannot_submit_intents(self):
        self.sign_in("demo-operator-key")
        self.page.locator("#connection.online").wait_for()
        self.assertEqual(self.page.locator("#operator-mode").inner_text(), "Viewer · Reviewer · Policy editor · Connector admin")
        self.page.goto(f"{self.base}/#playground")
        self.assertTrue(self.page.locator("#submit-intent").is_disabled())
        self.assertIn("Sign in with an agent credential", self.page.locator("#agent-profile-hint").inner_text())

    def test_expired_session_returns_to_sign_in_and_forgets_the_credential(self):
        self.open("journeys")
        self.page.route("**/v1/**", lambda route: route.fulfill(status=401, content_type="application/json",
                                                               body='{"detail": {"code": "unauthorized", "message": "A valid demo credential is required"}}'))
        self.page.locator("#refresh-button").click()
        self.page.locator("body.signed-out").wait_for(state="attached")
        self.assertIn("session has expired", self.page.locator("#sign-in-error").inner_text())
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('afi.console.session')"))
        self.assertTrue(self.page.locator("#operator-credential").evaluate("node => node === document.activeElement"))

    def test_operator_credential_is_refused_as_the_agent(self):
        self.sign_in("demo-operator-key", "demo-operator-key")
        self.page.locator("#sign-in-error:not([hidden])").wait_for()
        self.assertIn("is an operator credential", self.page.locator("#sign-in-error").inner_text())
        self.assertTrue(self.page.locator("#page-overview").is_hidden())

    def test_sign_out_leaves_no_agent_response_for_the_next_session(self):
        self.open("playground")
        self.page.locator("#submit-intent").click()
        self.page.locator("#open-latest-journey:not([hidden])").wait_for()
        intent_id = self.http.get("/v1/intents", headers=OPERATOR).json()["items"][0]["id"]
        self.page.locator("#sign-out").click()
        self.page.locator("body.signed-out").wait_for(state="attached")
        self.page.fill("#operator-credential", "demo-operator-key")
        self.page.locator("#sign-in-submit").click()
        self.page.locator("#connection.online").wait_for()
        self.assertNotIn(intent_id, self.page.locator("#response-json").text_content())
        self.assertTrue(self.page.locator("#response-content").is_hidden())

    def test_expired_session_while_opening_a_journey_does_not_reopen_it(self):
        self.open("playground")
        self.page.locator("#submit-intent").click()
        self.page.locator("#open-latest-journey:not([hidden])").wait_for()
        self.page.route("**/v1/intents/*", lambda route: route.fulfill(status=401, content_type="application/json",
                                                                      body='{"detail": {"code": "unauthorized", "message": "expired"}}'))
        self.page.locator("#open-latest-journey").click()
        self.page.locator("#sign-in-error:not([hidden])").wait_for()
        self.assertFalse(self.page.locator("#journey-dialog").evaluate("node => node.open"))

    def test_sign_out_clears_the_session(self):
        self.open()
        self.page.locator("#sign-out").click()
        self.page.reload()
        self.page.locator("#sign-in").wait_for()
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('afi.console.session')"))

    def test_without_demo_file_only_manual_sign_in_is_offered(self):
        self.page.route("**/static/demo.js", lambda route: route.fulfill(status=404, body=""))
        self.page.goto(self.base)
        self.page.locator("#sign-in").wait_for()
        self.assertTrue(self.page.locator("#demo-sign-in").is_hidden())
        self.sign_in("demo-operator-key", "demo-agent-key")
        self.page.locator("#connection.online").wait_for()
        self.page.goto(f"{self.base}/#playground")
        self.page.locator("#submit-intent").click()
        self.page.locator("#open-latest-journey:not([hidden])").wait_for()
        self.assertEqual(len(self.http.get("/v1/intents", headers=OPERATOR).json()["items"]), 1)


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
        self.page.locator("#submit-intent").click()
        self.page.locator("#open-latest-journey:not([hidden])").wait_for()
        self.page.locator("#open-latest-journey").click()
        self.page.locator("#journey-dialog[open]").wait_for()
        self.assertTrue(self.page.locator("#detail-action-area").is_hidden())
        self.assertEqual(self.http.get("/v1/intents", headers=OPERATOR).json()["items"], [])


class PlaygroundPresets(ConsoleTestCase):
    def request_input(self) -> dict:
        return json.loads(self.page.locator("#request-input").input_value())

    def test_capability_change_fills_in_the_selected_identitys_order(self):
        self.open("playground")
        for profile, order in (("other", "ord_2001"), ("alice", "ord_1001")):
            self.page.select_option("#agent-profile", profile)
            self.page.select_option("#capability", "orders.track")
            self.assertEqual(self.request_input(), {"order_id": order})
            self.page.select_option("#capability", "returns.create")
            self.assertEqual(self.request_input(), {"order_id": order, "reason": "Wrong item"})
            self.assertEqual(self.page.locator("#agent-profile").input_value(), profile)

    def test_scenario_keeps_the_selected_identity(self):
        self.open("playground")
        self.page.select_option("#agent-profile", "other")
        self.page.locator("[data-preset=track]").click()
        self.assertEqual(self.page.locator("#agent-profile").input_value(), "other")
        self.assertEqual(self.request_input(), {"order_id": "ord_2001"})
        self.page.locator("#submit-intent").click()
        self.page.locator("#open-latest-journey:not([hidden])").wait_for()
        self.assertEqual(json.loads(self.page.locator("#response-json").text_content())["status"], "succeeded")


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

    def test_narrow_sidebar_keeps_sign_out_inside_it(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.open()
        sidebar = self.page.locator(".sidebar").bounding_box()
        sign_out = self.page.locator("#sign-out")
        self.assertTrue(sign_out.is_visible())
        box = sign_out.bounding_box()
        self.assertGreaterEqual(box["x"], sidebar["x"])
        self.assertLessEqual(box["x"] + box["width"], sidebar["x"] + sidebar["width"])
        self.assertTrue(self.page.locator("#operator-name").is_hidden())


WORKSPACE = {
    "tenant_id": "example_co", "display_name": "Example Co", "environment": "sandbox", "currency": "EUR",
    "policy_version": 3, "capabilities": ["products.search", "orders.track", "returns.create"],
    "connectors": [
        {"id": "erp_api", "kind": "http", "provider": "Existing company API", "roles": ["read", "verify"],
         "capabilities": ["products.search", "orders.track", "returns.create"], "status": "configured"},
        {"id": "returns_hook", "kind": "http", "provider": "Zapier or Pipedream workflow", "roles": ["write"],
         "capabilities": ["returns.create"], "status": "missing_credentials"},
    ],
}


class CompanySetup(ConsoleTestCase):
    """GET /v1/workspace: the real demo profile, plus stubbed sandbox, live and error responses."""

    def serve_workspace(self, status=200, body=None):
        import json
        self.page.route("**/v1/workspace", lambda route: route.fulfill(
            status=status, content_type="application/json", body=json.dumps(WORKSPACE if body is None else body)))

    def test_real_demo_profile_renders(self):
        self.open("workspace")
        content = self.page.locator("#workspace-content")
        content.get_by_text("Connected systems").wait_for()
        self.assertEqual(self.page.locator("#workspace-environment-pill").inner_text(), "Mock environment")
        self.assertIn("Local demo commerce", content.inner_text())
        self.assertIn("Fixture data", content.inner_text())

    def test_tenant_without_profile_says_so(self):
        self.serve_workspace(404, {"detail": {"code": "workspace_not_configured", "message": "No company profile"}})
        self.open("workspace")
        self.page.locator("#workspace-content").get_by_text("No company profile yet").wait_for()

    def test_profile_renders_systems_capabilities_and_readiness(self):
        self.serve_workspace()
        self.open("workspace")
        content = self.page.locator("#workspace-content")
        content.get_by_text("Connected systems").wait_for()
        self.assertEqual(self.page.locator("#workspace-name").inner_text(), "Example Co")
        self.assertEqual(self.page.locator("#workspace-monogram").inner_text(), "E")
        self.assertEqual(self.page.locator("#workspace-environment-pill").inner_text(), "Sandbox environment")
        self.assertIn("Sandbox", self.page.locator("#environment-name").inner_text())
        text = content.inner_text()
        for expected in ("EUR", "v3", "Zapier or Pipedream workflow", "Missing credentials", "Configured",
                         "Waiting on Zapier or Pipedream workflow", "read, verify", "Company HTTP API"):
            self.assertIn(expected, text)
        self.screenshot("profile")

    def test_unexpected_fields_are_never_rendered(self):
        leaky = {**WORKSPACE, "connectors": [{**WORKSPACE["connectors"][0], "credential_ref": "SECRET_REF",
                                               "settings": {"base_url": "https://erp.example.com"}}]}
        self.serve_workspace(body=leaky)
        self.open("workspace")
        self.page.locator("#workspace-content").get_by_text("Connected systems").wait_for()
        html = self.page.locator("#page-workspace").inner_html()
        self.assertNotIn("SECRET_REF", html)
        self.assertNotIn("erp.example.com", html)

    def test_no_connectors_and_no_capabilities_are_explicit(self):
        self.serve_workspace(body={**WORKSPACE, "capabilities": [], "connectors": []})
        self.open("workspace")
        content = self.page.locator("#workspace-content")
        content.get_by_text("No systems connected").wait_for()
        self.assertIn("No capabilities enabled", content.inner_text())

    def test_unreachable_workspace_is_unavailable_not_pending(self):
        self.page.route("**/v1/workspace", lambda route: route.abort())
        self.open("workspace")
        content = self.page.locator("#workspace-content")
        content.get_by_text("Company setup unavailable").wait_for()

    def test_live_environment_is_labelled_as_real(self):
        self.serve_workspace(body={**WORKSPACE, "environment": "live"})
        self.open("workspace")
        self.page.locator("#workspace-environment-pill.environment-live").wait_for()
        self.assertIn("real customers", self.page.locator("#workspace-content").inner_text())

    def test_narrow_viewport_does_not_overflow(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.serve_workspace()
        self.open("workspace")
        self.page.locator("#workspace-content").get_by_text("Connected systems").wait_for()
        overflow = self.page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        self.assertLessEqual(overflow, 0)
        self.screenshot("narrow")


class OperatorRoles(ConsoleTestCase):
    def sign_in(self, operator: str, page: str = "overview"):
        self.page.goto(f"{self.base}/#{page}")
        self.page.fill("#operator-credential", operator)
        self.page.locator("#sign-in-submit").click()
        self.page.locator("#connection.online").wait_for()

    def open_review(self):
        self.open_page("approvals")
        self.page.get_by_role("button", name="Review execution plan →").click()
        self.page.locator("#journey-dialog[open]").wait_for()

    def open_page(self, page: str):
        self.page.goto(f"{self.base}/#{page}")
        self.page.locator("#connection.online").wait_for()

    def test_viewer_reads_everything_but_cannot_approve_or_edit_policy(self):
        intent = self.submit("returns.create", RETURN, "viewer-1")
        self.sign_in("demo-viewer-key")
        self.assertEqual(self.page.locator("#operator-mode").inner_text(), "Viewer")
        self.open_review()
        self.assertTrue(self.page.locator("#approve-intent").is_hidden())
        self.assertTrue(self.page.locator("#deny-intent").is_hidden())
        self.assertIn("requires the reviewer permission", self.page.locator("#detail-action-copy").inner_text())
        self.assertIn(intent["approval"]["plan_hash"], self.page.locator("#detail-plan").text_content())
        self.screenshot("review")
        self.page.keyboard.press("Escape")
        self.open_page("policies")
        self.page.wait_for_function("document.getElementById('policy-form').dataset.loaded === 'true'")
        for field in ("#return-window", "#return-fee", "#require-approval", "#save-policy"):
            self.assertTrue(self.page.locator(field).is_disabled(), field)
        self.assertIn("requires the policy editor permission", self.page.locator("#policy-access").inner_text())
        self.assertEqual(self.intent(intent["id"])["status"], "pending_approval")

    def test_reviewer_approves_but_cannot_edit_policy(self):
        intent = self.submit("returns.create", RETURN, "reviewer-1")
        self.sign_in("demo-reviewer-key")
        self.assertEqual(self.page.locator("#operator-mode").inner_text(), "Viewer · Reviewer")
        self.open_review()
        self.page.locator("#approve-intent").click()
        self.page.locator("#detail-status .status-succeeded").wait_for()
        self.assertEqual(self.intent(intent["id"])["status"], "succeeded")
        self.page.keyboard.press("Escape")
        self.open_page("policies")
        self.page.wait_for_function("document.getElementById('policy-form').dataset.loaded === 'true'")
        self.assertTrue(self.page.locator("#save-policy").is_disabled())
        self.assertFalse(self.page.locator("#policy-access").is_hidden())

    def test_full_operator_can_edit_policy(self):
        self.open("policies")
        self.page.wait_for_function("document.getElementById('policy-form').dataset.loaded === 'true'")
        self.assertTrue(self.page.locator("#policy-access").is_hidden())
        self.page.fill("#return-window", "40")
        self.page.locator("#save-policy").click()
        self.page.locator("#feedback:not(.error)").wait_for()
        self.assertEqual(self.policy()["return_window_days"], 40)

    def test_permission_revoked_mid_session_surfaces_the_403(self):
        intent = self.submit("returns.create", RETURN, "revoked-1")
        self.sign_in("demo-reviewer-key")
        self.open_review()
        self.page.route("**/v1/intents/*/approval", lambda route: route.fulfill(
            status=403, content_type="application/json",
            body='{"detail": {"code": "permission_required", "permission": "reviewer", '
                 '"message": "This action requires the reviewer permission"}}'))
        self.page.locator("#approve-intent").click()
        self.page.locator("#detail-error:not([hidden])").wait_for()
        self.assertIn("requires the reviewer permission", self.page.locator("#detail-error").inner_text())
        self.assertEqual(self.intent(intent["id"])["status"], "pending_approval")

    def test_viewer_credential_is_refused_as_the_agent(self):
        self.page.goto(self.base)
        self.page.fill("#operator-credential", "demo-viewer-key")
        self.page.fill("#agent-credential", "demo-viewer-key")
        self.page.locator("#sign-in-submit").click()
        self.page.locator("#sign-in-error:not([hidden])").wait_for()
        self.assertIn("is an operator credential", self.page.locator("#sign-in-error").inner_text())
