"""Per-(tenant, connector) budget for the writes the outbox worker sends to a provider."""
import logging

from . import WINDOW_SECONDS, InMemoryWindow, LimiterUnavailable, WindowBackend

log = logging.getLogger("gateway.limits")


class ProviderBudget:
    """At most `writes_per_minute` dispatches per tenant through each pinned write connector.

    `take` runs inside the worker's `dispatching` transaction, so a backend must answer from
    local state without blocking. When it cannot answer, the write waits as if the budget were spent.
    """
    def __init__(self, *, writes_per_minute: int, backend: WindowBackend | None = None,
                 unavailable_retry_seconds: float = 5):
        if writes_per_minute < 1:
            raise ValueError("Provider budget must be positive")
        self.writes_per_minute, self.unavailable_retry_seconds = writes_per_minute, unavailable_retry_seconds
        self.backend = backend or InMemoryWindow()

    def take(self, tenant_id: str, connector_id: str) -> float | None:
        return self._ask(self.backend.hit, tenant_id, connector_id)

    def wait(self, tenant_id: str, connector_id: str) -> float | None:
        return self._ask(self.backend.wait, tenant_id, connector_id)

    def _ask(self, call, tenant_id: str, connector_id: str) -> float | None:
        try:
            return call(f"provider:{tenant_id}:{connector_id}", self.writes_per_minute, WINDOW_SECONDS)
        except LimiterUnavailable:
            log.warning("provider budget unavailable; holding writes",
                        extra={"tenant_id": tenant_id, "connector_id": connector_id})
            return self.unavailable_retry_seconds
