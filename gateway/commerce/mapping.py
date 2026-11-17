"""A read-only connector described by a mapping document instead of code (``kind: "mapped_http"``).

The ``http`` kind needs the company to serve the gateway's own routes. A mapping instead
describes the company's existing endpoints: which path to call for each read, how to fill
it from the typed input, which credential header to send, and which response fields become
the contract's ``Product`` and ``Order`` records. Onboarding a store then means reviewing a
mapping, not writing an adapter.

Mappings never write. Their guarantees are empty, so the registry refuses to bind the
write or verify role to them. Provider output stays untrusted: every record is parsed
into the strict contract models, and an order the caller does not own is reported as
not visible.
"""
import json
import re
from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator, model_validator

from ..company import ConnectorConfig, looks_secret
from .contract import (CommerceContext, Guarantees, InvalidEvidence, KnownRejection, Order, OrderEvidence, Product,
                       ProductQuery, VerificationUnavailable, parse)
from .http_connector import LOOPBACK_HOSTS, access_code, retry_after
from .registry import ConnectorConfigError

MAPPING_VERSION = 1
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
MAX_PROVIDER_ROWS = 500
MAX_RESULTS = 50
SELECTOR = r"^[A-Za-z0-9_$-]+(\.[A-Za-z0-9_$-]+){0,7}$"
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
PRODUCT_INPUTS = frozenset({"query", "max_price_cents"})
ORDER_INPUTS = frozenset({"customer_id", "order_id"})
HEADER_NAME = r"^[A-Za-z][A-Za-z0-9-]{0,63}$"
FORBIDDEN_HEADERS = frozenset({"host", "cookie", "content-length", "transfer-encoding", "connection"})


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FromPath(_Model):
    path: str = Field(pattern=SELECTOR, description="Dotted selector into one response record, e.g. price.amount")
    default: str | int | bool | None = None
    transform: Literal["string", "integer", "dollars_to_cents"] | None = None


class Const(_Model):
    const: str | int | bool | None


class Join(_Model):
    join: list[Annotated[str, Field(pattern=SELECTOR)]] = Field(min_length=1, max_length=8)
    sep: str = Field(default=", ", max_length=8)


FieldSpec = Annotated[str, Field(pattern=SELECTOR)] | FromPath | Const | Join
FIELD_SPEC = TypeAdapter(FieldSpec)


class Endpoint(_Model):
    path: str = Field(min_length=1, max_length=300, description="Path under base_url; {placeholders} from the input")
    params: dict[Annotated[str, Field(pattern=r"^[A-Za-z0-9_.\[\]-]{1,64}$")], Annotated[str, Field(max_length=200)]] = \
        Field(default_factory=dict, max_length=16)
    items: str | None = Field(default=None, pattern=SELECTOR,
                              description="Selector of the record (order) or record list (products); omit for the root")
    fields: dict[str, FieldSpec]

    @field_validator("path")
    @classmethod
    def relative(cls, path):
        split = urlsplit(path)
        if not path.startswith("/") or path.startswith("//") or split.query or split.fragment or ".." in path:
            raise ValueError("path must be a plain absolute path without a query, fragment or '..'")
        return path

    @field_validator("params")
    @classmethod
    def no_secret_params(cls, params):
        for key in params:
            if looks_secret(key):
                raise ValueError(f"parameter {key!r} looks like a secret; use the connector's credential_ref")
        return params

    def placeholders(self) -> set[str]:
        return {*PLACEHOLDER.findall(self.path), *(p for v in self.params.values() for p in PLACEHOLDER.findall(v))}


class ProductsEndpoint(Endpoint):
    filter: Literal["gateway", "provider"] = Field(
        default="gateway", description="gateway: the gateway filters the returned list by query and price")

    @model_validator(mode="after")
    def check(self):
        unknown = self.placeholders() - PRODUCT_INPUTS
        if unknown:
            raise ValueError(f"unknown placeholders {sorted(unknown)}; products may use {sorted(PRODUCT_INPUTS)}")
        missing = {"id", "name", "price_cents"} - set(self.fields)
        extra = set(self.fields) - set(Product.model_fields)
        if missing or extra:
            raise ValueError(f"products fields: missing {sorted(missing)}, unknown {sorted(extra)}")
        return self


class OrderEndpoint(Endpoint):
    @model_validator(mode="after")
    def check(self):
        unknown = self.placeholders() - ORDER_INPUTS
        if unknown:
            raise ValueError(f"unknown placeholders {sorted(unknown)}; orders may use {sorted(ORDER_INPUTS)}")
        if "order_id" not in self.placeholders():
            raise ValueError("an order endpoint must use {order_id}")
        missing = {"id", "customer_id", "status", "total_cents"} - set(self.fields)
        extra = set(self.fields) - set(Order.model_fields)
        if missing or extra:
            raise ValueError(f"order fields: missing {sorted(missing)}, unknown {sorted(extra)}")
        return self


class Auth(_Model):
    scheme: Literal["none", "bearer", "header"] = "bearer"
    header: str | None = Field(default=None, pattern=HEADER_NAME)

    @model_validator(mode="after")
    def check(self):
        if (self.scheme == "header") != (self.header is not None):
            raise ValueError("auth.header is required for, and only for, scheme 'header'")
        if self.header and self.header.lower() in FORBIDDEN_HEADERS:
            raise ValueError(f"auth.header {self.header!r} is not allowed")
        return self


class ReadMapping(_Model):
    version: Literal[1] = MAPPING_VERSION
    base_url: str = Field(min_length=1, max_length=300)
    auth: Auth = Auth()
    currency: Literal["USD"] = "USD"
    timeout_ms: int = Field(default=5000, ge=100, le=30_000)
    products: ProductsEndpoint | None = None
    order: OrderEndpoint | None = None

    @field_validator("base_url")
    @classmethod
    def safe_base(cls, value):
        url = urlsplit(value)
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in LOOPBACK_HOSTS):
            raise ValueError("base_url must be https (plain http only for loopback)")
        if not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("base_url may not carry credentials, a query or a fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def something(self):
        if self.products is None and self.order is None:
            raise ValueError("a mapping must describe products or order")
        return self

    def capabilities(self) -> frozenset[str]:
        return frozenset({"products.search"} if self.products else set()) | (
            frozenset({"orders.track"}) if self.order else frozenset())


def load_mapping(value: Any) -> ReadMapping:
    try:
        return ReadMapping.model_validate(value)
    except ValidationError as exc:
        raise ConnectorConfigError(f"Invalid mapping: {exc.errors(include_url=False, include_input=False, include_context=False)}") from exc


_MISSING = object()


def select(record: Any, selector: str | None) -> Any:
    """Follow a dotted selector; list segments are numeric indexes. Missing parts give _MISSING."""
    if not selector:
        return record
    value = record
    for part in selector.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return value


def _cents(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value * 100
    if isinstance(value, float):
        return round(value * 100)
    if isinstance(value, str) and re.fullmatch(r"\d{1,12}(\.\d{1,2})?", value.strip()):
        whole, _, frac = value.strip().partition(".")
        return int(whole) * 100 + int((frac + "00")[:2])
    return value


def resolve_field(record: Any, spec: Any) -> Any:
    if isinstance(spec, dict):
        try:
            spec = FIELD_SPEC.validate_python(spec)
        except ValidationError as exc:
            raise InvalidEvidence("Invalid field mapping") from exc
    if isinstance(spec, str):
        spec = FromPath(path=spec)
    if isinstance(spec, Const):
        return spec.const
    if isinstance(spec, Join):
        parts: list[str] = []
        for selector in spec.join:
            value = select(record, selector)
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, (str, int, float)) and not isinstance(item, bool) and str(item).strip():
                    parts.append(str(item).strip())
        return spec.sep.join(parts)
    value = select(record, spec.path)
    if value is _MISSING or value is None:
        return spec.default
    if spec.transform == "string" and isinstance(value, (int, str)) and not isinstance(value, bool):
        return str(value)
    if spec.transform == "dollars_to_cents":
        return _cents(value)
    if spec.transform == "integer":
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        if isinstance(value, float) and value.is_integer():
            return int(value)
    return value
    return value


def build(record: Any, fields: dict[str, Any], defaults: dict[str, Any]) -> dict:
    if not isinstance(record, dict):
        raise InvalidEvidence("Provider record is not an object")
    out = dict(defaults)
    for name, spec in fields.items():
        value = resolve_field(record, spec)
        if value is not None or name not in out:
            out[name] = value
    return out


class MappedHttpConnector:
    """Reads through a reviewed mapping of the company's own endpoints."""

    guarantees = Guarantees()

    def __init__(self, spec: ConnectorConfig, credential: str | None, *,
                 transport: httpx.BaseTransport | None = None):
        if spec.mapping is None:
            raise ConnectorConfigError(f"{spec.id}: a mapped_http connector needs a mapping")
        if set(spec.roles) - {"read"}:
            raise ConnectorConfigError(f"{spec.id}: mapped_http connectors are read-only; only the read role is allowed")
        self.mapping = load_mapping(spec.mapping)
        auth = self.mapping.auth
        if auth.scheme != "none" and not credential:
            raise ConnectorConfigError(f"{spec.id}: auth scheme {auth.scheme} needs a credential_ref")
        headers = {"Accept": "application/json"}
        if auth.scheme == "bearer":
            headers["Authorization"] = f"Bearer {credential}"
        elif auth.scheme == "header":
            headers[auth.header] = credential
        self.id, self.provider = spec.id, spec.provider
        self._client = httpx.Client(base_url=self.mapping.base_url, timeout=self.mapping.timeout_ms / 1000,
                                    transport=transport, headers=headers, follow_redirects=False)

    def close(self):
        self._client.close()

    def supports(self, capability: str) -> bool:
        return capability in self.mapping.capabilities()

    @staticmethod
    def _fill(template: str, values: dict[str, Any], *, in_path: bool) -> str:
        def sub(match):
            value = values.get(match.group(1))
            text = "" if value is None else str(value)
            return quote(text, safe="") if in_path else text
        return PLACEHOLDER.sub(sub, template)

    def _get(self, endpoint: Endpoint, values: dict[str, Any]) -> Any | None:
        path = self._fill(endpoint.path, values, in_path=True)
        params = {}
        for key, template in endpoint.params.items():
            value = self._fill(template, values, in_path=False)
            if value != "":
                params[key] = value
        try:
            with self._client.stream("GET", path, params=params) as response:
                limit = MAX_RESPONSE_BYTES if response.status_code == 200 else MAX_ERROR_BYTES
                content = self._bounded(response, limit)
        except httpx.HTTPError as exc:
            raise VerificationUnavailable(f"{self.provider} read failed: {type(exc).__name__}") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            # Only the status and headers decide; a truncated error body can at most refine a 401.
            # The body is already decoded, so its transfer headers must not make httpx decode it again.
            headers = {k: v for k, v in response.headers.items()
                       if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
            seen = httpx.Response(response.status_code, headers=headers, content=content or b"")
            raise VerificationUnavailable(f"{self.provider} read returned HTTP {response.status_code}",
                                          code=access_code(seen), retry_after_seconds=retry_after(seen))
        if content is None:
            raise InvalidEvidence(f"{self.provider} response exceeds the {MAX_RESPONSE_BYTES} byte limit")
        try:
            body = json.loads(content)
        except ValueError as exc:
            raise InvalidEvidence(f"{self.provider} returned non-JSON data") from exc
        value = select(body, endpoint.items)
        if value is _MISSING:
            raise InvalidEvidence(f"{self.provider} response has no {endpoint.items!r}")
        return value

    @staticmethod
    def _bounded(response: httpx.Response, limit: int) -> bytes | None:
        """The body, read no further than ``limit`` bytes; None when it is longer."""
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            return None
        chunks, size = [], 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > limit:
                return None
            chunks.append(chunk)
        return b"".join(chunks)

    def search_products(self, ctx: CommerceContext, query: ProductQuery) -> list[Product]:
        endpoint = self.mapping.products
        if endpoint is None:
            raise KnownRejection("This connection does not map product search", code="capability_not_mapped")
        rows = self._get(endpoint, {"query": query.query, "max_price_cents": query.max_price_cents})
        if not isinstance(rows, list):
            raise InvalidEvidence(f"{self.provider} returned an invalid product list")
        defaults = {"description": "", "currency": self.mapping.currency, "inventory": None}
        products = [parse(Product, build(row, endpoint.fields, defaults)) for row in rows[:MAX_PROVIDER_ROWS]]
        text = query.query.strip().lower()
        if endpoint.filter == "gateway" and text:
            products = [p for p in products if text in f"{p.name} {p.description}".lower()]
        if query.max_price_cents is not None:
            products = [p for p in products if p.price_cents <= query.max_price_cents]
        return products[:MAX_RESULTS]

    def get_order(self, ctx: CommerceContext, order_id: str) -> Order | None:
        endpoint = self.mapping.order
        if endpoint is None:
            raise KnownRejection("This connection does not map order lookup", code="capability_not_mapped")
        if not ctx.customer_id:
            raise KnownRejection("A customer context is required", code="customer_required")
        value = self._get(endpoint, {"customer_id": ctx.customer_id, "order_id": order_id})
        if value is None:
            return None
        defaults = {"delivered_at": None, "currency": self.mapping.currency, "carrier": "", "tracking_number": ""}
        order = parse(Order, build(value, endpoint.fields, defaults))
        # An endpoint looked up by order id alone may return another customer's order: not visible.
        if order.id != order_id or order.customer_id != ctx.customer_id:
            return None
        return order

    def order_evidence(self, ctx: CommerceContext, order_id: str) -> OrderEvidence | None:
        """Ownership facts from the order record. ``return_exists`` is false because a mapping never writes."""
        order = self.get_order(ctx, order_id)
        if order is None:
            return None
        return OrderEvidence(order_id=order.id, customer_id=order.customer_id, status=order.status,
                             delivered_at=order.delivered_at, return_exists=False,
                             as_of=datetime.now(timezone.utc).isoformat(), source=f"{self.provider} order record")


def mapped_http_factory(spec: ConnectorConfig, credential: str | None) -> MappedHttpConnector:
    return MappedHttpConnector(spec, credential)
