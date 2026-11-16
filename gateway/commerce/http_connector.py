"""A connector for any company system that speaks the gateway connector HTTP protocol v1.

This covers a company's existing API, or a Zapier/Pipedream flow that adapts its
tools to these routes (documented in docs/commerce-connectors.md). What the
endpoint guarantees is declared in the profile settings ``idempotent_writes``,
``lookup_by_operation`` and ``absence_authoritative_after_seconds``; the defaults
guarantee nothing, which keeps writes disabled.
"""
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .contract import (ACCESS_CODES, CREDENTIAL_EXPIRED, CREDENTIAL_REJECTED, PROVIDER_THROTTLED, SCOPE_MISSING,
                       AmbiguousOutcome, CommerceContext, Guarantees, InvalidEvidence, KnownRejection, Order,
                       OrderEvidence, Product, ProductQuery, ReturnRecord, ReturnRequest, SafePreDispatchFailure,
                       VerificationUnavailable, owned, parse, verify_return)
from ..company import ConnectorConfig
from .registry import ConnectorConfigError

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# The connection was never established, so the request cannot have been processed.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
EXPIRED_CODES = frozenset({"token_expired", "credential_expired", "expired_token"})
MAX_RETRY_AFTER_SECONDS = 86_400


def _body_code(response: httpx.Response) -> str | None:
    try:
        code = response.json().get("code")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) and code else None


def access_code(response: httpx.Response) -> str | None:
    """The connector-access code for a 401, 403 or 429, decided by the HTTP status.

    The body only tells an expired credential from a rejected one (or RFC 6750's
    ``error_description``); it can never turn some other status into an access code.
    """
    if response.status_code == 429:
        return PROVIDER_THROTTLED
    if response.status_code == 403:
        return SCOPE_MISSING
    if response.status_code == 401:
        challenge = response.headers.get("www-authenticate", "").lower()
        return CREDENTIAL_EXPIRED if _body_code(response) in EXPIRED_CODES or "expired" in challenge else CREDENTIAL_REJECTED
    return None


def retry_after(response: httpx.Response) -> int | None:
    """Retry-After in whole seconds, when it is a plain bounded number; HTTP dates are ignored."""
    value = response.headers.get("retry-after", "").strip()
    return min(int(value), MAX_RETRY_AFTER_SECONDS) if value.isascii() and value.isdigit() else None


class HttpCommerceConnector:
    def __init__(self, spec: ConnectorConfig, credential: str | None, *, transport: httpx.BaseTransport | None = None):
        settings = spec.settings
        base_url = settings.get("base_url")
        if not isinstance(base_url, str):
            raise ConnectorConfigError(f"{spec.id}: settings.base_url is required")
        url = urlsplit(base_url)
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in LOOPBACK_HOSTS):
            raise ConnectorConfigError(f"{spec.id}: base_url must be https (plain http only for loopback)")
        if not credential:
            raise ConnectorConfigError(f"{spec.id}: an http connector needs a credential_ref")
        flags = {name: settings.get(name, False) for name in ("idempotent_writes", "lookup_by_operation")}
        absence = settings.get("absence_authoritative_after_seconds")
        timeout_ms = settings.get("timeout_ms", 5000)
        if (any(type(flag) is not bool for flag in flags.values())
                or not (absence is None or (type(absence) is int and absence >= 0))
                or type(timeout_ms) is not int or timeout_ms <= 0):
            raise ConnectorConfigError(f"{spec.id}: invalid http connector settings")
        self.guarantees = Guarantees(idempotent_by_key=flags["idempotent_writes"],
                                     lookup_by_key=flags["lookup_by_operation"],
                                     absence_authoritative_after_seconds=absence)
        timeout = timeout_ms / 1000
        self.id, self.provider = spec.id, spec.provider
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
                                    headers={"Authorization": f"Bearer {credential}"}, follow_redirects=False)

    def close(self):
        self._client.close()

    def _read(self, path: str, params: dict | None = None) -> Any | None:
        """GET for evidence. Any failure means evidence is unavailable, never that it is absent."""
        try:
            response = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise VerificationUnavailable(f"{self.provider} read failed: {type(exc).__name__}") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise VerificationUnavailable(f"{self.provider} read returned HTTP {response.status_code}",
                                          code=access_code(response), retry_after_seconds=retry_after(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise InvalidEvidence(f"{self.provider} returned non-JSON evidence") from exc
        if body is None:
            raise InvalidEvidence(f"{self.provider} returned null evidence; absence must be a 404")
        return body

    @staticmethod
    def _customer_path(ctx: CommerceContext, order_id: str) -> str:
        if not ctx.customer_id:
            raise KnownRejection("A customer context is required", code="customer_required")
        return f"/v1/customers/{quote(ctx.customer_id, safe='')}/orders/{quote(order_id, safe='')}"

    def search_products(self, ctx: CommerceContext, query: ProductQuery) -> list[Product]:
        params = {"query": query.query}
        if query.max_price_cents is not None:
            params["max_price_cents"] = query.max_price_cents
        rows = self._read("/v1/products", params)
        if not isinstance(rows, list):
            raise InvalidEvidence(f"{self.provider} returned an invalid product list")
        return [parse(Product, row) for row in rows]

    def get_order(self, ctx: CommerceContext, order_id: str) -> Order | None:
        value = self._read(self._customer_path(ctx, order_id))
        return self._owned(ctx, order_id, parse(Order, value) if value is not None else None)

    def order_evidence(self, ctx: CommerceContext, order_id: str) -> OrderEvidence | None:
        value = self._read(self._customer_path(ctx, order_id) + "/evidence")
        return self._owned(ctx, order_id, parse(OrderEvidence, value) if value is not None else None)

    def _owned(self, ctx, order_id, record):
        if record is None:
            return None
        if not owned(ctx, record) or getattr(record, "id", getattr(record, "order_id", None)) != order_id:
            raise InvalidEvidence(f"{self.provider} returned an order outside the caller's scope")
        return record

    def create_return(self, ctx: CommerceContext, request: ReturnRequest) -> ReturnRecord:
        if not ctx.customer_id:
            raise KnownRejection("A customer context is required", code="customer_required")
        body = {"customer_id": ctx.customer_id, "order_id": request.order_id, "reason": request.reason,
                "fee_cents": request.fee_cents, "currency": request.currency}
        try:
            response = self._client.post("/v1/returns", json=body, headers={"Idempotency-Key": request.operation_key})
        except NOT_SENT as exc:
            raise SafePreDispatchFailure(f"{self.provider} was not reached: {type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise AmbiguousOutcome(f"{self.provider} may have committed: {type(exc).__name__}") from exc
        if response.status_code in (200, 201):
            try:
                return verify_return(ctx, request, response.json())
            except ValueError as exc:
                raise InvalidEvidence(f"{self.provider} returned non-JSON evidence") from exc
        if 400 <= response.status_code < 500 and response.status_code != 408:
            # A 429 was not processed, but the write is still not resent: the intent fails and says why.
            code = access_code(response)
            if code is None:
                body = _body_code(response)
                code = body if body and body not in ACCESS_CODES else "provider_rejected"
            raise KnownRejection(f"{self.provider} rejected the return (HTTP {response.status_code})", code=code,
                                 retry_after_seconds=retry_after(response))
        raise AmbiguousOutcome(f"{self.provider} returned HTTP {response.status_code}; outcome unknown")

    def find_return(self, ctx: CommerceContext, operation_key: str) -> ReturnRecord | None:
        if ctx.customer_id is None:
            raise VerificationUnavailable("Reconciliation needs the operation's customer in ctx")
        value = self._read(f"/v1/returns/{quote(operation_key, safe='')}")
        if value is None:
            return None
        record = parse(ReturnRecord, value)
        if record.operation_key != operation_key or record.customer_id != ctx.customer_id:
            raise InvalidEvidence(f"{self.provider} returned a return outside the caller's scope")
        return record


def http_factory(spec: ConnectorConfig, credential: str | None) -> HttpCommerceConnector:
    return HttpCommerceConnector(spec, credential)
