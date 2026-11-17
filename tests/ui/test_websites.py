"""Console public-page flow against the existing bounded local website fixture."""
import os
from unittest.mock import patch

from gateway.knowledge.fixtures import KnowledgeFixtureSite
from tests.ui.harness import ConsoleTestCase


class PublicWebsiteConsole(ConsoleTestCase):
    def setUp(self):
        self.site = KnowledgeFixtureSite().start()
        self.addCleanup(self.site.stop)
        with patch.dict(os.environ, {
            "GATEWAY_WEBSITE_EGRESS": "slice_a_fixture",
            "GATEWAY_WEBSITE_FIXTURE_ORIGINS": self.site.origin,
        }):
            super().setUp()

    def test_preview_publication_citations_cache_and_failures(self):
        self.open("websites")
        self.page.get_by_label("Public website URL").fill(self.site.origin + "/help/shipping")
        self.page.get_by_role("button", name="Inspect website", exact=True).click()
        self.page.get_by_text("Inspection reachable.", exact=True).wait_for()
        self.page.get_by_role("button", name="Ingest preview", exact=True).click()
        self.page.get_by_text("Page ingested. Review the preview before publishing.", exact=True).wait_for()
        self.assertIn("Standard shipping", self.page.locator("#website-preview").inner_text())
        self.page.get_by_label("Question", exact=True).fill("standard shipping")
        self.page.get_by_role("button", name="Retrieve citations", exact=True).click()
        self.page.locator("#website-answer").get_by_text("no_evidence · Knowledge cache: miss", exact=True).wait_for()
        self.page.get_by_role("button", name="Publish reviewed page", exact=True).click()
        self.page.get_by_text("Reviewed page published locally. No external action was performed.", exact=True).wait_for()
        self.page.get_by_role("button", name="Retrieve citations", exact=True).click()
        self.page.locator("#website-answer").get_by_text("answerable · Knowledge cache: miss", exact=True).wait_for()
        self.assertIn(self.site.origin + "/help/shipping", self.page.locator("#website-answer").inner_text())
        self.page.get_by_role("button", name="Repeat last query", exact=True).click()
        self.page.locator("#website-answer").get_by_text("answerable · Knowledge cache: hit", exact=True).wait_for()
        self.page.get_by_label("Page URL", exact=True).fill(self.site.origin + "/help/large")
        self.page.get_by_role("button", name="Ingest preview", exact=True).click()
        self.page.locator("#website-preview").get_by_text("page_too_large", exact=False).wait_for()
        self.assertTrue(self.page.get_by_role("button", name="Publish reviewed page").is_disabled())
        self.page.get_by_role("button", name="Test a blocked destination").click()
        self.page.get_by_text("Inspection blocked_destination.", exact=True).wait_for()
        self.assertIn("destination_blocked", self.page.locator("#website-inspection").inner_text())
        self.assertTrue(self.page.get_by_role("button", name="Ingest preview").is_disabled())

    def test_run_all_checks_and_revokes_temporary_source(self):
        self.open("websites")
        self.page.get_by_label("Public website URL").fill(self.site.origin + "/help/shipping")
        self.page.get_by_role("button", name="Run all tests", exact=True).click()
        self.page.locator("#website-run-summary").get_by_text("8 passed · 0 failed · 0 skipped", exact=True).wait_for(timeout=30000)
        self.assertEqual(self.page.locator('#website-run-checks [data-status="Passed"]').count(), 8)
        sources = self.http.get("/v1/knowledge/sources", headers={"Authorization": "Bearer demo-operator-key"}).json()["sources"]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["state"], "revoked")
        self.assertIn("historical evidence", self.page.locator("#website-publication").inner_text())

    def test_run_all_skips_content_checks_after_ingestion_failure(self):
        self.open("websites")
        self.page.get_by_label("Public website URL").fill(self.site.origin + "/help/large")
        self.page.get_by_role("button", name="Run all tests", exact=True).click()
        self.page.locator("#website-run-summary").get_by_text("4 passed · 1 failed · 3 skipped", exact=True).wait_for(timeout=30000)
        self.assertIn("Ingestion — Failed: No eligible same-origin content links found in the bounded sample.", self.page.locator("#website-run-checks").inner_text())
        self.assertEqual(self.page.locator('#website-run-checks [data-status="Skipped"]').count(), 3)

    def test_generated_question_refreshes_when_switching_urls(self):
        self.open("websites")
        questions = []
        for path in ("/help/shipping", "/help/returns"):
            self.page.get_by_label("Public website URL").fill(self.site.origin + path)
            self.page.get_by_role("button", name="Run all tests", exact=True).click()
            self.page.get_by_role("button", name="Run all tests", exact=True).wait_for(state="visible")
            self.page.locator("#website-run-summary").get_by_text("8 passed · 0 failed · 0 skipped", exact=True).wait_for(timeout=30000)
            questions.append(self.page.get_by_label("Question", exact=True).input_value())
            self.assertIn(self.site.origin + path, self.page.locator("#website-history").inner_text())
        self.assertNotEqual(*questions)

    def test_large_homepage_automatically_uses_linked_page_and_cleans_both(self):
        self.site.pages['/large-home'] = ('text/html', b'<a href="/about">About</a>' + b' ' * 80000)
        self.site.pages['/about'] = ('text/html', b'<head><title>About the fixture company</title><style>' + b' ' * 80000 + b'</style></head><h1>About the fixture company</h1><p>Our company makes reliable widgets for customers.</p>')
        self.open('websites')
        self.page.get_by_label('Public website URL').fill(self.site.origin + '/large-home')
        self.page.get_by_role('button', name='Run all tests', exact=True).click()
        self.page.locator('#website-run-summary').get_by_text('8 passed · 0 failed · 0 skipped', exact=True).wait_for(timeout=30000)
        self.assertEqual(self.page.get_by_label('Page URL', exact=True).input_value(), self.site.origin + '/about')
        self.assertIn('/about — selected', self.page.locator('#website-fallback').inner_text())
        sources = self.http.get('/v1/knowledge/sources', headers={'Authorization': 'Bearer demo-operator-key'}).json()['sources']
        self.assertEqual(len(sources), 2)
        self.assertTrue(all(s['state'] == 'revoked' for s in sources))
