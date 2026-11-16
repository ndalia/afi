"""Fixture business knowledge until bot 13's ``KnowledgeSource`` lands.

Informational only: it explains, it never decides ownership, eligibility, fees or authority.
"""
from datetime import datetime, timezone

from gateway.agent.contract import KnowledgeContext, KnowledgeItem

_FIXTURES = {
    "maison_demo": [
        ("ks_return_policy", "1", "Returns policy", ("returns.create", "orders.track"),
         "Delivered orders can be returned within the business return window. A business operator reviews "
         "each return plan before it is created. A return is not a refund."),
        ("ks_delivery_faq", "1", "Delivery and tracking", ("orders.track",),
         "Tracking numbers appear once an order ships. Delivered orders show the delivery time."),
    ],
}


class FixtureKnowledge:
    def __init__(self, fixtures=None, clock=lambda: datetime.now(timezone.utc)):
        self.fixtures, self.clock = _FIXTURES if fixtures is None else fixtures, clock

    def retrieve(self, *, tenant_id, audience, query, capabilities) -> KnowledgeContext:
        now = self.clock().isoformat()
        items = [KnowledgeItem(source_id=sid, revision=rev, title=title, excerpt=text, url=None, audience="public",
                               retrieved_at=now, freshness="fresh")
                 for sid, rev, title, caps, text in self.fixtures.get(tenant_id, ())
                 if any(c in caps for c in capabilities)]
        return KnowledgeContext(status="found" if items else "no_evidence", items=items[:8])
