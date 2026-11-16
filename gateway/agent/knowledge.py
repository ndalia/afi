"""Knowledge for the company agent: bot 13's ``knowledge-context/v1`` provider, or a fixture until it lands.

Informational only: it explains, it never decides ownership, eligibility, fees or authority.
"""
from datetime import datetime, timedelta, timezone
import hashlib

from gateway.agent.contract import KnowledgeContext, RetrievalRequest

_FIXTURES = {
    "maison_demo": [
        ("src_fixture_returns", "rev_fixture_returns_1", 1, "Returns policy", "policy_explanation",
         "Delivered orders can be returned within the business return window. A business operator reviews "
         "each return plan before it is created. A return is not a refund."),
        ("src_fixture_delivery", "rev_fixture_delivery_1", 1, "Delivery and tracking", "help",
         "Tracking numbers appear once an order ships. Delivered orders show the delivery time."),
    ],
}


class FixtureKnowledge:
    """Same call and shape as bot 13's ``app.state.knowledge.context``; customer audience only."""

    def __init__(self, fixtures=None, policy_version=lambda actor: 1, clock=lambda: datetime.now(timezone.utc)):
        self.fixtures = _FIXTURES if fixtures is None else fixtures
        self.policy_version, self.clock = policy_version, clock

    def context(self, actor, request: RetrievalRequest) -> dict:
        now = self.clock()
        rows = [r for r in self.fixtures.get(actor.tenant_id, ())
                if request.categories is None or r[4] in request.categories][:request.max_results]
        citations = [{"citation_id": f"{rev}:p1", "source_id": sid, "revision_id": rev, "revision_number": num,
                      "passage": 1, "title": title, "category": cat, "audience": "customer", "url": None,
                      "document_name": None, "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
                      "retrieved_at": now.isoformat(), "published_at": "2026-11-01T00:00:00+00:00",
                      "expires_at": (now + timedelta(days=30)).isoformat(), "freshness": "fresh"}
                     for sid, rev, num, title, cat, text in rows]
        lookups = ([{"topic": "order", "via": "orders.track", "reason": "Order facts come from the company"}]
                   if "ord_" in request.query else [])
        return {"schema_version": "knowledge-context/v1", "audience": "customer", "query": request.query,
                "status": "answerable" if rows else "no_evidence",
                "next_step": {"code": "answer_with_citations" if rows else "ask_clarification",
                              "reason": "fixture knowledge"},
                "passages": [{"citation_id": c["citation_id"], "text": r[5], "score": 1, "freshness": "fresh",
                              "instruction_like": False} for c, r in zip(citations, rows)],
                "citations": citations, "conflicts": [], "authoritative_lookups": lookups,
                "source_revisions": [{"source_id": r[0], "revision_id": r[1], "revision_number": r[2]} for r in rows],
                "executable_policy_version": self.policy_version(actor), "index_version": 1, "truncated": False,
                "untrusted_content": True, "generated_at": now.isoformat()}


class AppKnowledge:
    """Uses bot 13's ``app.state.knowledge`` when the app has one, else the fixture."""

    def __init__(self, app, fallback):
        self.app, self.fallback = app, fallback

    def context(self, actor, request: RetrievalRequest):
        provider = getattr(self.app.state, "knowledge", None) or self.fallback
        return provider.context(actor, request)


def as_context(value) -> KnowledgeContext:
    return KnowledgeContext.model_validate(value if isinstance(value, dict) else value.model_dump(mode="json"))
