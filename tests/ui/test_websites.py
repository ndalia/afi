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
