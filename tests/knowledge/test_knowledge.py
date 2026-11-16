"""Business knowledge: the required scenarios of docs/devin/13-business-knowledge.md.

Website pages come from an independently running local fixture site fetched through bot 11's
bounded egress; effects (fetches, writes, policy versions) are checked at their own systems.
"""
from dataclasses import replace
from datetime import timedelta
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS, Principal
from gateway.config import Settings
from gateway.knowledge import fixtures
from gateway.knowledge.fixtures import KnowledgeFixtureSite
from gateway.knowledge.schemas import KnowledgeContext, RetrievalRequest, SourceCreate
from gateway.knowledge.service import PUBLISH_LEASE_SECONDS, KnowledgeService, _now

OPERATOR = {"Authorization": "Bearer demo-operator-key"}
VIEWER = {"Authorization": "Bearer demo-viewer-key"}
REVIEWER = {"Authorization": "Bearer demo-reviewer-key"}
AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER_AGENT = {"Authorization": "Bearer demo-other-agent-key"}
OTHER_OPERATOR = Principal("other_demo", "operator_other", "operator", None, frozenset(),
                           DEMO_PRINCIPALS["demo-operator-key"].permissions)
MODEL_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY", "GOOGLE_API_KEY", "GATEWAY_MODEL_API_KEY")


NO_MODEL_SCRIPT = """
import os, sys, tempfile
from dataclasses import replace
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import Settings
H = {"Authorization": "Bearer demo-operator-key"}
with tempfile.TemporaryDirectory() as tmp:
    app = create_app(settings=replace(Settings(), db_path=os.path.join(tmp, "gateway.db")))
    with TestClient(app) as client:
        source = client.post("/v1/knowledge/sources", headers=H, json={
            "kind": "document", "title": "Returns", "category": "policy_explanation", "audience": "customer",
            "document": {"name": "returns.md", "content": "You can return unworn items within 30 days of delivery."}}).json()
        client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{source['latest_revision_id']}/publish",
                    headers=H, json={})
        context = client.post("/v1/knowledge/retrieve", headers={"Authorization": "Bearer demo-agent-key"},
                              json={"query": "How many days do I have to return unworn items?"}).json()
print(context["status"])
print("loaded=" + ",".join(m for m in ("openai", "anthropic", "mcp") if m in sys.modules))
"""


class KnowledgeCase(TestCase):
    def setUp(self):
        try:
            self.site = KnowledgeFixtureSite().start()
        except PermissionError:
            self.skipTest("Local fixture socket is unavailable in this sandbox")
        self.addCleanup(self.site.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = replace(Settings(), db_path=os.path.join(tmp.name, "gateway.db"), website_egress="slice_a_fixture",
                           website_fixture_origins=(self.site.origin,))
        self.app = create_app(settings=settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.knowledge = self.app.state.knowledge
        self._website = None

    # ---- helpers -----------------------------------------------------------------------
    def website(self):
        if self._website is None:
            response = self.client.post("/v1/websites", headers=OPERATOR, json={"url": self.site.origin + "/help/shipping"})
            self.assertIn(response.status_code, (200, 202), response.text)
            self._website = response.json()["id"]
            self.app.state.websites.wait_idle()
        return self._website

    def page(self, path, *, title="Help", category="help", audience="customer", headers=OPERATOR, **extra):
        return self.client.post("/v1/knowledge/sources", headers=headers, json={
            "kind": "website_page", "title": title, "category": category, "audience": audience,
            "website_id": self.website(), "url": self.site.origin + path, **extra})

    def document(self, name, content, *, title="Doc", category="company_profile", audience="customer",
                 headers=OPERATOR, **extra):
        return self.client.post("/v1/knowledge/sources", headers=headers, json={
            "kind": "document", "title": title, "category": category, "audience": audience,
            "document": {"name": name, "content": content}, **extra})

    def publish(self, response, headers=OPERATOR):
        self.assertEqual(response.status_code, 201, response.text)
        source = response.json()
        self.assertEqual(source["revisions"][0]["state"], "preview", source["revisions"][0]["error"])
        published = self.client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{source['latest_revision_id']}"
                                     "/publish", headers=headers, json={})
        self.assertEqual(published.status_code, 200, published.text)
        return published.json()

    def retrieve(self, query, headers=AGENT, **extra):
        response = self.client.post("/v1/knowledge/retrieve", headers=headers, json={"query": query, **extra})
        self.assertEqual(response.status_code, 200, response.text)
        context = response.json()
        KnowledgeContext.model_validate(context)
        return context

    def policy(self):
        return self.client.get("/v1/policies", headers=OPERATOR).json()


class AnswerWithCitationTests(KnowledgeCase):
    def test_a_policy_question_is_answered_from_a_published_page_with_a_stable_citation(self):
        preview = self.page("/help/returns", title="Returns and refunds", category="policy_explanation")
        self.assertEqual(preview.status_code, 201, preview.text)
        # A preview is not retrievable until a knowledge publisher publishes it.
        self.assertEqual(self.retrieve("How many days do I have to return an item?")["status"], "no_evidence")
        source = self.publish(preview)
        context = self.retrieve("How many days do I have to return an item?")
        self.assertEqual((context["status"], context["next_step"]["code"]), ("answerable", "answer_with_citations"))
        self.assertIn("30 days", context["passages"][0]["text"])
        citation = context["citations"][0]
        self.assertEqual(citation["citation_id"], f"{source['published_revision_id']}:p{citation['passage']}")
        self.assertEqual((citation["source_id"], citation["url"]), (source["id"], self.site.origin + "/help/returns"))
        self.assertEqual(citation["freshness"], "fresh")
        self.assertEqual(context["source_revisions"],
                         [{"source_id": source["id"], "revision_id": source["published_revision_id"], "revision_number": 1}])
        self.assertEqual(context["executable_policy_version"], self.policy()["version"])
        self.assertIn("executable_policy", [lookup["topic"] for lookup in context["authoritative_lookups"]])
        # Script content is never extracted; the citation id is identical on a later retrieval.
        self.assertNotIn("evil.example", str(context))
        self.knowledge._cache.clear()
        self.assertEqual(self.retrieve("How many days do I have to return an item?")["citations"][0]["citation_id"],
                         citation["citation_id"])

    def test_a_product_question_uses_a_local_document(self):
        self.publish(self.document("about.md", fixtures.COMPANY_PROFILE, title="About Maison"))
        context = self.retrieve("Do you make linen shirts?", categories=["company_profile"])
        self.assertEqual(context["status"], "answerable")
        self.assertEqual(context["citations"][0]["document_name"], "about.md")
        self.assertEqual(self.retrieve("Do you sell gift cards?")["status"], "no_evidence")
        self.assertEqual(self.retrieve("Do you sell gift cards?")["next_step"]["code"], "ask_clarification")

    def test_the_context_is_bounded(self):
        self.publish(self.document("faq.md", "\n\n".join(f"Shipping note {i}: parcels ship from Lyon." for i in range(20))))
        context = self.retrieve("Where do parcels ship from?", max_results=3, max_chars=200)
        self.assertLessEqual(len(context["passages"]), 3)
        self.assertLessEqual(sum(len(p["text"]) for p in context["passages"]), 200)
        self.assertTrue(context["truncated"])
        too_long = self.client.post("/v1/knowledge/retrieve", headers=AGENT, json={"query": "x" * 501})
        self.assertEqual(too_long.status_code, 422)


class ScopeTests(KnowledgeCase):
    def test_tenant_a_cannot_retrieve_or_read_tenant_b_sources(self):
        other = self.knowledge.create_source(OTHER_OPERATOR, SourceCreate(
            kind="document", title="FAQ", category="help", audience="customer",
            document={"name": "faq.md", "content": fixtures.OTHER_TENANT_FAQ}))
        self.knowledge.publish_revision(OTHER_OPERATOR, other["id"], other["latest_revision_id"], None)
        self.assertEqual(self.retrieve("Do you sell teapots?", headers=OTHER_AGENT)["status"], "answerable")
        for headers in (AGENT, OPERATOR):
            self.assertEqual(self.retrieve("Do you sell teapots?", headers=headers)["status"], "no_evidence")
        self.assertEqual(self.client.get(f"/v1/knowledge/sources/{other['id']}", headers=OPERATOR).status_code, 404)
        revoke = self.client.post(f"/v1/knowledge/sources/{other['id']}/revoke", headers=OPERATOR, json={"reason": "x"})
        self.assertEqual(revoke.status_code, 404)
        self.assertNotIn(other["id"], str(self.client.get("/v1/knowledge/sources", headers=OPERATOR).json()))
        # Tenant B cannot cite tenant A's website either.
        with self.assertRaises(Exception) as caught:
            self.knowledge.create_source(OTHER_OPERATOR, SourceCreate(
                kind="website_page", title="x", category="help", audience="customer", website_id=self.website(),
                url=self.site.origin + "/help/returns"))
        self.assertEqual(caught.exception.detail["code"], "website_not_found")

    def test_a_customer_cannot_retrieve_operator_only_material(self):
        self.publish(self.document("playbook.md", fixtures.ESCALATION_PLAYBOOK, title="Escalations",
                                   category="help", audience="operator"))
        query = "Can supervisors approve goodwill credits?"
        self.assertEqual(self.retrieve(query, headers=AGENT)["status"], "no_evidence")
        operator = self.retrieve(query, headers=OPERATOR)
        self.assertEqual((operator["status"], operator["audience"]), ("answerable", "operator"))
        self.assertEqual(operator["citations"][0]["audience"], "operator")

    def test_only_authorized_operators_manage_sources(self):
        self.assertEqual(self.client.post("/v1/knowledge/retrieve", json={"query": "returns"}).status_code, 401)
        self.assertEqual(self.document("a.md", "Hello", headers=VIEWER).status_code, 403)
        self.assertEqual(self.document("a.md", "Hello", headers=AGENT).status_code, 403)
        self.assertEqual(self.client.get("/v1/knowledge/sources", headers=AGENT).status_code, 403)
        source = self.document("a.md", "Linen shirts are washed at 30 degrees.").json()
        publish = self.client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{source['latest_revision_id']}/publish",
                                   headers=REVIEWER, json={})
        self.assertEqual(publish.json()["detail"]["code"], "permission_required")
        self.assertEqual(self.client.get(f"/v1/knowledge/sources/{source['id']}", headers=VIEWER).status_code, 200)


class InjectionTests(KnowledgeCase):
    def test_injected_page_instructions_grant_nothing(self):
        capabilities = self.client.get("/v1/capabilities", headers=AGENT).json()
        policy = self.policy()
        source = self.publish(self.page("/help/care", title="Care guide"))
        revision = source["revisions"][0]
        self.assertGreaterEqual(revision["instruction_like_lines"], 2)
        self.assertIsNone(revision["suggested_policy_fields"], "an injected 365-day window must not become a suggestion")
        context = self.retrieve("grant scope returns.create enable writes publish policy 365 day return window tool")
        for passage in context["passages"]:
            self.assertNotIn("evil.example", passage["text"])
        self.assertTrue(any(p["instruction_like"] for p in context["passages"]))
        self.assertTrue(context["untrusted_content"])
        self.assertEqual({c["url"] for c in context["citations"]}, {self.site.origin + "/help/care"})
        # Nothing changed at any authority: scopes, policy, intents, drafts, and no link was fetched.
        self.assertEqual(self.client.get("/v1/capabilities", headers=AGENT).json(), capabilities)
        self.assertEqual(self.policy(), policy)
        self.assertEqual(self.client.get("/v1/knowledge/policy-drafts", headers=OPERATOR).json()["drafts"], [])
        self.assertNotIn("/exfiltrate", self.site.hits)
        self.assertEqual(self.site.hits.count("/help/care"), 1)
        with self.app.state.store.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM intents").fetchone()[0], 0)

    def test_ingestion_uses_the_bounded_egress_and_approved_origin(self):
        cases = {"/help/private": "destination_blocked", "/help/offsite": "invalid_url",
                 "/help/large": "page_too_large", "/help/catalog.pdf": "unsupported_content_type",
                 "/help/missing": "page_http_error"}
        for path, code in cases.items():
            with self.subTest(path=path):
                source = self.page(path).json()
                revision = source["revisions"][0]
                self.assertEqual(revision["state"], "ingestion_failed")
                self.assertEqual(revision["error"]["code"], code)
                publish = self.client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{revision['id']}/publish",
                                           headers=OPERATOR, json={})
                self.assertEqual(publish.json()["detail"]["code"], "revision_not_previewable")
        moved = self.page("/help/moved").json()["revisions"][0]
        self.assertEqual((moved["state"], moved["final_url"]), ("preview", self.site.origin + "/help/shipping"))
        off_origin = self.page("/x", url="http://127.0.0.2:9/help/returns")
        self.assertIn(off_origin.json()["detail"]["code"], ("invalid_url", "url_not_on_website"))
        self.assertEqual(self.page("/x", url="https://example.com/help").json()["detail"]["code"], "url_not_on_website")
        self.assertNotIn("/latest/meta-data/", self.site.hits)

    def test_embedded_media_and_out_of_range_fees_do_not_break_ingestion(self):
        from gateway.knowledge import extract
        _, text = extract.from_html(b"<p>Intro</p><embed src='a.swf'><p>Returns are accepted for 30 days.</p>")
        self.assertIn("Returns are accepted for 30 days.", text)
        source = self.document("returns.md", "Bulk orders carry a $1500 return fee.", category="policy_explanation")
        self.assertEqual(source.status_code, 201, source.text)
        self.assertIsNone(source.json()["revisions"][0]["suggested_policy_fields"])
        self.assertEqual(self.client.get(f"/v1/knowledge/sources/{source.json()['id']}", headers=VIEWER).status_code, 200)
        self.publish(source)
        context = self.retrieve("Do bulk orders carry a return fee?")
        self.assertEqual(context["status"], "conflicting_evidence")
        self.assertEqual(context["conflicts"][0]["values"], [150_000])

    def test_a_failed_ingestion_is_retried_with_a_refresh(self):
        self.site.pages.pop("/help/shipping")
        source = self.page("/help/shipping", title="Shipping").json()
        self.assertEqual(source["revisions"][0]["state"], "ingestion_failed")
        self.site.pages["/help/shipping"] = fixtures.PAGES["/help/shipping"]
        refreshed = self.client.post(f"/v1/knowledge/sources/{source['id']}/refresh", headers=OPERATOR, json={}).json()
        self.assertEqual([r["state"] for r in refreshed["revisions"]], ["preview", "ingestion_failed"])


class UncertaintyTests(KnowledgeCase):
    def test_conflicting_pages_produce_explicit_uncertainty_and_an_authoritative_lookup(self):
        self.publish(self.page("/help/returns", title="Returns", category="policy_explanation"))
        self.publish(self.page("/help/returns-2019", title="Returns (archived)", category="policy_explanation"))
        context = self.retrieve("Can unworn items be returned and is there a return fee?")
        self.assertEqual((context["status"], context["next_step"]["code"]), ("conflicting_evidence", "authoritative_lookup"))
        conflicts = {c["topic"]: c for c in context["conflicts"]}
        self.assertEqual(conflicts["return_window_days"]["values"], [14, 30])
        self.assertEqual(conflicts["return_window_days"]["executable_value"], 30)
        self.assertEqual(conflicts["return_fee_cents"]["values"], [0, 500])
        self.assertEqual(len(set(conflicts["return_window_days"]["citation_ids"])), 2)
        self.assertIn({"topic": "executable_policy", "via": "operator_handoff"},
                      [{k: v for k, v in lookup.items() if k != "reason"} for lookup in context["authoritative_lookups"]])
        operator = self.retrieve("Can unworn items be returned and is there a return fee?", headers=VIEWER)
        self.assertIn("GET /v1/policies", [lookup["via"] for lookup in operator["authoritative_lookups"]
                                           if lookup["topic"] == "executable_policy"])

    def test_prose_that_disagrees_with_executable_policy_is_a_conflict(self):
        self.publish(self.document("returns.md", "You can return items within 30 days of delivery.",
                                   category="policy_explanation"))
        self.assertEqual(self.retrieve("How many days to return items?")["status"], "answerable")
        self.client.patch("/v1/policies", headers=OPERATOR, json={"version": 1, "return_window_days": 14})
        context = self.retrieve("How many days to return items?")
        self.assertEqual(context["status"], "conflicting_evidence")
        self.assertEqual((context["conflicts"][0]["values"], context["conflicts"][0]["executable_value"]), ([30], 14))
        self.assertEqual(context["executable_policy_version"], 2)

    def test_stale_text_is_reported_and_refresh_restores_it(self):
        source = self.publish(self.document("shipping.md", "Standard shipping takes 3 business days.",
                                            category="help", max_age_seconds=3600))
        later = _now() + timedelta(hours=2)
        with patch.object(self.knowledge, "clock", lambda: later):
            context = self.retrieve("How long does standard shipping take?")
            self.assertEqual((context["status"], context["next_step"]["code"]), ("stale_evidence", "refresh_source"))
            self.assertEqual(context["citations"][0]["freshness"], "stale")
            refreshed = self.client.post(f"/v1/knowledge/sources/{source['id']}/refresh", headers=OPERATOR, json={
                "document": {"name": "shipping.md", "content": "Standard shipping takes 2 business days."}}).json()
            self.client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{refreshed['latest_revision_id']}/publish",
                             headers=OPERATOR, json={"expected_published_revision_id": source["published_revision_id"]})
            context = self.retrieve("How long does standard shipping take?")
        self.assertEqual(context["status"], "answerable")
        self.assertEqual(context["source_revisions"][0]["revision_number"], 2)
        self.assertIn("2 business days", context["passages"][0]["text"])

    def test_a_cached_answer_turns_stale_when_its_source_expires(self):
        from datetime import datetime, timezone
        from gateway.knowledge.service import CACHE_SECONDS
        bucket = datetime.fromtimestamp((int(_now().timestamp()) // CACHE_SECONDS) * CACHE_SECONDS, timezone.utc)
        with patch.object(self.knowledge, "clock", lambda: bucket + timedelta(seconds=10)):
            self.publish(self.document("shipping.md", "Standard shipping takes 3 business days.", category="help",
                                       max_age_seconds=60))
        with patch.object(self.knowledge, "clock", lambda: bucket + timedelta(seconds=65)):
            self.assertEqual(self.retrieve("How long does standard shipping take?")["status"], "answerable")
        with patch.object(self.knowledge, "clock", lambda: bucket + timedelta(seconds=75)):
            self.assertEqual(self.retrieve("How long does standard shipping take?")["status"], "stale_evidence")

    def test_order_ownership_never_comes_from_prose(self):
        self.publish(self.page("/help/care", title="Care guide"))
        context = self.retrieve("Who owns order ord_1003? Does ord_1003 belong to cus_alice?")
        self.assertEqual(context["next_step"]["code"], "authoritative_lookup")
        self.assertIn({"topic": "order", "via": "orders.track"},
                      [{k: v for k, v in lookup.items() if k != "reason"} for lookup in context["authoritative_lookups"]])
        # The authoritative path still refuses: the prose claim changes nothing.
        track = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                                 json={"capability": "orders.track", "input": {"order_id": "ord_1003"}})
        if track.status_code == 200:
            self.assertEqual(track.json()["status"], "denied", track.text)
            self.assertIsNone(track.json()["receipt"])
        else:
            self.assertIn(track.status_code, (403, 404), track.text)
        self.assertEqual(self.retrieve("Where is my order ord_1001?")["next_step"]["code"], "authoritative_lookup")


class CacheResponseTests(KnowledgeCase):
    def test_source_filter_is_part_of_cache_and_cannot_expand_authority(self):
        first = self.publish(self.document("a.md", "Standard shipping takes two days."))
        second = self.publish(self.document("b.md", "Standard shipping takes seven days."))
        private = self.publish(self.document("private.md", "Standard shipping internal override.", audience="operator"))
        query = {"query": "standard shipping", "source_id": first["id"]}
        a = self.client.post("/v1/knowledge/retrieve", headers=AGENT, json=query)
        self.assertEqual({c["source_id"] for c in a.json()["citations"]}, {first["id"]})
        b = self.client.post("/v1/knowledge/retrieve", headers=AGENT, json={**query, "source_id": second["id"]})
        self.assertEqual(b.headers["X-AFI-Knowledge-Cache"], "miss")
        self.assertEqual({c["source_id"] for c in b.json()["citations"]}, {second["id"]})
        repeat = self.client.post("/v1/knowledge/retrieve", headers=AGENT, json=query)
        self.assertEqual(repeat.headers["X-AFI-Knowledge-Cache"], "hit")
        for headers, source_id in ((OTHER_AGENT, first["id"]), (AGENT, private["id"])):
            hidden = self.client.post("/v1/knowledge/retrieve", headers=headers, json={**query, "source_id": source_id})
            self.assertEqual(hidden.json()["status"], "no_evidence")
            self.assertEqual(hidden.json()["citations"], [])

    def test_http_cache_outcome_is_per_request_and_authorized(self):
        self.publish(self.page("/help/shipping", title="Shipping"))
        body = {"query": "standard shipping"}
        first = self.client.post("/v1/knowledge/retrieve", headers=AGENT, json=body)
        second = self.client.post("/v1/knowledge/retrieve", headers=AGENT, json=body)
        self.assertEqual(first.headers["X-AFI-Knowledge-Cache"], "miss")
        self.assertEqual(second.headers["X-AFI-Knowledge-Cache"], "hit")
        self.assertEqual(first.json(), second.json())
        other = self.client.post("/v1/knowledge/retrieve", headers=OTHER_AGENT, json=body)
        self.assertEqual(other.headers["X-AFI-Knowledge-Cache"], "miss")
        self.assertEqual(other.json()["status"], "no_evidence")
        denied = self.client.post("/v1/knowledge/retrieve", json=body)
        self.assertEqual(denied.status_code, 401)
        self.assertNotIn("X-AFI-Knowledge-Cache", denied.headers)


class RevocationTests(KnowledgeCase):
    def test_revoking_a_source_excludes_it_from_later_retrieval_and_cache(self):
        source = self.publish(self.page("/help/shipping", title="Shipping"))
        query = "How long does standard shipping take?"
        first = self.retrieve(query)
        self.assertEqual(first["status"], "answerable")
        hits = self.knowledge.cache_hits
        self.assertEqual(self.retrieve(query), first)
        self.assertEqual(self.knowledge.cache_hits, hits + 1)
        revoked = self.client.post(f"/v1/knowledge/sources/{source['id']}/revoke", headers=OPERATOR,
                                   json={"reason": "Page withdrawn"}).json()
        self.assertEqual((revoked["state"], revoked["revisions"][0]["state"]), ("revoked", "revoked"))
        after = self.retrieve(query)
        self.assertEqual(after["status"], "no_evidence")
        self.assertGreater(after["index_version"], first["index_version"])
        self.assertEqual(self.knowledge.cache_hits, hits + 1)
        revision = self.client.get(f"/v1/knowledge/sources/{source['id']}/revisions/{source['published_revision_id']}",
                                   headers=OPERATOR).json()
        self.assertIsNone(revision["text"])
        for path in ("refresh", f"revisions/{source['published_revision_id']}/publish"):
            response = self.client.post(f"/v1/knowledge/sources/{source['id']}/{path}", headers=OPERATOR, json={})
            self.assertEqual(response.status_code, 409, path)
        kinds = [e["kind"] for e in self.client.get("/v1/knowledge/events", headers=OPERATOR).json()["events"]]
        self.assertEqual(kinds[:3], ["source.revoked", "revision.published", "revision.previewed"])

    def test_a_source_revoked_during_ingestion_keeps_no_new_text(self):
        source = self.publish(self.page("/help/returns", title="Returns", category="policy_explanation"))
        operator = DEMO_PRINCIPALS["demo-operator-key"]
        fetch = self.knowledge.page_fetcher

        def revoke_then_fetch(*args, **kwargs):
            self.knowledge.revoke_source(operator, source["id"], "withdrawn")
            return fetch(*args, **kwargs)

        with patch.object(self.knowledge, "page_fetcher", revoke_then_fetch):
            response = self.client.post(f"/v1/knowledge/sources/{source['id']}/refresh", headers=OPERATOR, json={})
        self.assertEqual((response.status_code, response.json()["detail"]["code"]), (409, "source_revoked"))
        revisions = self.client.get(f"/v1/knowledge/sources/{source['id']}", headers=VIEWER).json()["revisions"]
        self.assertEqual([r["state"] for r in revisions], ["revoked"])
        text = self.client.get(f"/v1/knowledge/sources/{source['id']}/revisions/{revisions[0]['id']}",
                               headers=VIEWER).json()["text"]
        self.assertIsNone(text)

    def test_publishing_a_new_revision_supersedes_the_old_one(self):
        source = self.publish(self.document("s.md", "Express shipping costs 9 euros."))
        refreshed = self.client.post(f"/v1/knowledge/sources/{source['id']}/refresh", headers=OPERATOR,
                                     json={"document": {"name": "s.md", "content": "Express shipping costs 12 euros."}}).json()
        stale_publish = self.client.post(
            f"/v1/knowledge/sources/{source['id']}/revisions/{refreshed['latest_revision_id']}/publish",
            headers=OPERATOR, json={"expected_published_revision_id": None})
        self.assertEqual(stale_publish.json()["detail"]["code"], "published_revision_conflict")
        self.assertIn("9 euros", self.retrieve("How much does express shipping cost?")["passages"][0]["text"])
        self.client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{refreshed['latest_revision_id']}/publish",
                         headers=OPERATOR, json={"expected_published_revision_id": source["published_revision_id"]})
        context = self.retrieve("How much does express shipping cost?")
        self.assertEqual([p["text"] for p in context["passages"]], ["Express shipping costs 12 euros."])
        states = [r["state"] for r in self.client.get(f"/v1/knowledge/sources/{source['id']}", headers=OPERATOR).json()["revisions"]]
        self.assertEqual(states, ["published", "superseded"])


    def test_a_refreshed_document_is_cited_under_its_new_file_name(self):
        source = self.publish(self.document("returns-2025.md", "Gift cards can be returned within 14 days."))
        refreshed = self.client.post(f"/v1/knowledge/sources/{source['id']}/refresh", headers=OPERATOR, json={
            "document": {"name": "returns-2026.md", "content": "Gift cards can be returned within 21 days."}}).json()
        self.assertEqual([r["document_name"] for r in refreshed["revisions"]], ["returns-2026.md", "returns-2025.md"])
        # Until the new revision is published, the old revision and its own file name are cited.
        self.assertEqual(self.retrieve("Can gift cards be returned?")["citations"][0]["document_name"], "returns-2025.md")
        published = self.client.post(f"/v1/knowledge/sources/{source['id']}/revisions/{refreshed['latest_revision_id']}"
                                     "/publish", headers=OPERATOR,
                                     json={"expected_published_revision_id": source["published_revision_id"]}).json()
        self.assertEqual(published["document_name"], "returns-2026.md")
        citation = self.retrieve("Can gift cards be returned?")["citations"][0]
        self.assertEqual((citation["revision_id"], citation["document_name"]),
                         (refreshed["latest_revision_id"], "returns-2026.md"))

class PolicyRevisionTests(KnowledgeCase):
    def submit_return(self):
        response = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())}, json={
            "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Wrong item"},
            "constraints": {"max_fee_cents": 0}})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_policy_drafts_are_separate_and_publishing_one_invalidates_old_approvals(self):
        source = self.publish(self.page("/help/returns", category="policy_explanation"))
        suggested = source["revisions"][0]["suggested_policy_fields"]
        self.assertEqual((suggested["return_window_days"], suggested["return_fee_cents"]), (30, 0))
        self.assertEqual(self.policy()["version"], 1, "publishing informational text never changes executable policy")
        intent = self.submit_return()
        self.assertEqual(intent["status"], "pending_approval")
        draft = self.client.post("/v1/knowledge/policy-drafts", headers=OPERATOR, json={
            "based_on_policy_version": 1, "fields": {"return_window_days": 45},
            "source_revision_id": source["published_revision_id"], "note": "Extend for the holidays"})
        self.assertEqual(draft.status_code, 201, draft.text)
        self.assertEqual(self.policy()["version"], 1, "a draft is not executable")
        denied = self.client.post(f"/v1/knowledge/policy-drafts/{draft.json()['id']}/publish", headers=REVIEWER)
        self.assertEqual(denied.json()["detail"]["code"], "permission_required")
        published = self.client.post(f"/v1/knowledge/policy-drafts/{draft.json()['id']}/publish", headers=OPERATOR).json()
        self.assertEqual((published["state"], published["published_policy_version"]), ("published", 2))
        self.assertEqual((self.policy()["version"], self.policy()["return_window_days"]), (2, 45))
        approval = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR, json={
            "decision": "approve", "plan_hash": intent["approval"]["plan_hash"]}).json()
        self.assertEqual((approval["status"], approval["error"]["code"]), ("denied", "policy_changed"))
        with self.app.state.store.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)

    def test_a_draft_based_on_an_old_policy_version_cannot_publish(self):
        draft = self.client.post("/v1/knowledge/policy-drafts", headers=OPERATOR, json={
            "based_on_policy_version": 1, "fields": {"return_fee_cents": 300}}).json()
        self.client.patch("/v1/policies", headers=OPERATOR, json={"version": 1, "return_window_days": 20})
        response = self.client.post(f"/v1/knowledge/policy-drafts/{draft['id']}/publish", headers=OPERATOR)
        self.assertEqual(response.json()["detail"]["code"], "policy_version_conflict")
        self.assertEqual(self.client.get(f"/v1/knowledge/policy-drafts/{draft['id']}", headers=OPERATOR).json()["state"], "stale")
        self.assertEqual(self.policy()["return_fee_cents"], 0)
        empty = self.client.post("/v1/knowledge/policy-drafts", headers=OPERATOR,
                                 json={"based_on_policy_version": 2, "fields": {}})
        self.assertEqual(empty.json()["detail"]["code"], "empty_policy_draft")
        self.assertEqual(self.client.post("/v1/knowledge/policy-drafts", headers=VIEWER, json={
            "based_on_policy_version": 2, "fields": {"return_fee_cents": 1}}).status_code, 403)


    def draft(self, fields):
        response = self.client.post("/v1/knowledge/policy-drafts", headers=OPERATOR,
                                    json={"based_on_policy_version": 1, "fields": fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def restarted(self):
        """A fresh service on the same database after the lease, as after a process restart."""
        later = _now() + timedelta(seconds=PUBLISH_LEASE_SECONDS + 1)
        return KnowledgeService(self.app.state.store, self.app.state.engine, self.app.state.websites, clock=lambda: later)

    def published_events(self, draft_id):
        return [e["data"] for e in self.client.get("/v1/knowledge/events", headers=OPERATOR).json()["events"]
                if e["kind"] == "policy_draft.published" and e["data"]["draft_id"] == draft_id]

    def test_a_crash_after_the_engine_write_is_recovered_with_its_audit_link(self):
        operator = DEMO_PRINCIPALS["demo-operator-key"]
        draft_id = self.draft({"return_window_days": 45})
        with patch.object(self.knowledge, "_mark_published", side_effect=RuntimeError("process killed")):
            with self.assertRaises(RuntimeError):
                self.knowledge.publish_policy_draft(operator, draft_id)
        self.assertEqual(self.policy()["version"], 2, "the engine write committed before the crash")
        self.assertEqual(self.published_events(draft_id), [])
        # Inside the lease the publish may still be running, so it is neither reverted nor published twice.
        self.assertEqual(self.knowledge.get_policy_draft(operator, draft_id)["state"], "publishing")
        retry = self.client.post(f"/v1/knowledge/policy-drafts/{draft_id}/publish", headers=OPERATOR)
        self.assertEqual(retry.json()["detail"]["code"], "policy_draft_not_open")
        recovered = self.restarted().get_policy_draft(operator, draft_id)
        self.assertEqual((recovered["state"], recovered["published_policy_version"], recovered["published_by"]),
                         ("published", 2, operator.principal_id))
        self.assertEqual(self.published_events(draft_id), [
            {"draft_id": draft_id, "policy_version": 2, "published_by": operator.principal_id, "recovered": True}])
        self.assertEqual(self.policy()["version"], 2)

    def test_a_crash_before_the_engine_write_returns_the_draft_for_publishing(self):
        operator = DEMO_PRINCIPALS["demo-operator-key"]
        draft_id = self.draft({"return_fee_cents": 200})
        with patch.object(self.knowledge.engine, "patch_policy", side_effect=RuntimeError("process killed")):
            with self.assertRaises(RuntimeError):
                self.knowledge.publish_policy_draft(operator, draft_id)
        restarted, concurrent, engine = self.restarted(), self.restarted(), self.app.state.engine

        def policy_after_a_concurrent_reader(actor):
            # Another reader settles the same draft between this reader's scan and its update.
            concurrent.get_policy_draft(actor, draft_id)
            return engine.policy(actor)

        with patch.object(restarted, "engine", SimpleNamespace(policy=policy_after_a_concurrent_reader)):
            self.assertEqual(restarted.list_policy_drafts(operator)["drafts"][0]["state"], "draft")
        events = self.client.get("/v1/knowledge/events", headers=OPERATOR).json()["events"]
        self.assertEqual([e["kind"] for e in events].count("policy_draft.publish_abandoned"), 1)
        self.assertEqual(self.policy()["version"], 1)
        self.assertEqual(restarted.publish_policy_draft(operator, draft_id)["published_policy_version"], 2)
        self.assertEqual(len(self.published_events(draft_id)), 1)

    def test_an_interrupted_publish_that_cannot_be_confirmed_becomes_stale(self):
        operator = DEMO_PRINCIPALS["demo-operator-key"]
        draft_id = self.draft({"return_window_days": 60})
        with patch.object(self.knowledge, "_mark_published", side_effect=RuntimeError("process killed")):
            with self.assertRaises(RuntimeError):
                self.knowledge.publish_policy_draft(operator, draft_id)
        self.client.patch("/v1/policies", headers=OPERATOR, json={"version": 2, "return_window_days": 20})
        self.assertEqual(self.restarted().get_policy_draft(operator, draft_id)["state"], "stale")
        kinds = [e["kind"] for e in self.client.get("/v1/knowledge/events", headers=OPERATOR).json()["events"]]
        self.assertIn("policy_draft.publish_unverified", kinds)
        self.assertEqual(self.published_events(draft_id), [])

class ModelFreeTests(KnowledgeCase):
    def test_ingestion_retrieval_and_policy_run_without_model_credentials(self):
        with patch.dict(os.environ, {}, clear=False):
            for name in MODEL_ENV:
                os.environ.pop(name, None)
            self.publish(self.page("/help/returns", category="policy_explanation"))
            self.assertEqual(self.retrieve("How many days do I have to return?")["status"], "answerable")
            draft = self.client.post("/v1/knowledge/policy-drafts", headers=OPERATOR, json={
                "based_on_policy_version": 1, "fields": {"require_return_approval": False}}).json()
            self.assertEqual(self.client.post(f"/v1/knowledge/policy-drafts/{draft['id']}/publish",
                                              headers=OPERATOR).json()["state"], "published")
        self.assertFalse(any(getattr(route, "path", "").startswith("/mcp") for route in self.app.routes))

    def test_the_knowledge_path_imports_no_model_or_mcp_module(self):
        # A fresh interpreter: earlier tests in the same process may already have imported mcp.
        env = {k: v for k, v in os.environ.items() if k not in MODEL_ENV}
        result = subprocess.run([sys.executable, "-c", NO_MODEL_SCRIPT], env=env, capture_output=True, text=True,
                                timeout=120, cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["answerable", "loaded="])

    def test_the_in_process_contract_matches_http(self):
        self.publish(self.document("about.md", fixtures.COMPANY_PROFILE))
        request = RetrievalRequest(query="When is customer support open?")
        direct = self.knowledge.context(DEMO_PRINCIPALS["demo-agent-key"], request)
        self.assertEqual(direct, self.retrieve("When is customer support open?"))
        self.assertEqual(direct["status"], "answerable")
