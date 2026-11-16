from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Constraints(StrictModel):
    max_fee_cents: int = Field(default=0, ge=0, le=100_000)


class IntentRequest(StrictModel):
    capability: Literal["products.search", "orders.track", "returns.create"]
    input: dict[str, Any] = Field(default_factory=dict)
    constraints: Constraints = Field(default_factory=Constraints)
    note: str | None = Field(default=None, max_length=500)


class ProductInput(StrictModel):
    query: str = Field(default="", max_length=120)
    max_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)


class OrderInput(StrictModel):
    order_id: str | None = Field(default=None, min_length=1, max_length=80,
                                 pattern=r"^[a-zA-Z0-9_-]+$")


class ReturnInput(OrderInput):
    reason: str | None = Field(default=None, min_length=1, max_length=240, pattern=r"\S")


class ApprovalRequest(StrictModel):
    decision: Literal["approve", "deny"]
    plan_hash: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]+$")


class PolicyPatch(StrictModel):
    version: int = Field(ge=1)
    return_window_days: int | None = Field(default=None, ge=1, le=365)
    return_fee_cents: int | None = Field(default=None, ge=0, le=100_000)
    require_return_approval: bool | None = None


INPUT_MODELS = {
    "products.search": ProductInput,
    "orders.track": OrderInput,
    "returns.create": ReturnInput,
}

REQUIRED_FIELDS = {
    "products.search": [],
    "orders.track": ["order_id"],
    "returns.create": ["order_id", "reason"],
}


class ErrorDetail(StrictModel):
    code: str = Field(description=(
        "Stable machine-readable reason. Connector access codes: authorization_required, "
        "reauthorization_required, insufficient_scope, provider_throttled. Others include "
        "provider_conflict, provider_unreachable, connector_unavailable and policy denials."),
        examples=["insufficient_scope", "provider_throttled", "provider_conflict"])
    message: str = Field(description="Safe explanation; never contains credentials or provider bodies")


class Approval(StrictModel):
    id: str
    status: Literal["pending", "approved", "denied", "expired", "stale", "invalidated"]
    expires_at: str
    plan_hash: str


class ExecutionPlan(StrictModel):
    capability: Literal["returns.create"]
    action: Literal["create_return"]
    order_id: str
    fee_cents: int
    currency: Literal["USD"]
    policy_version: int
    verification: str


class ReadReceipt(StrictModel):
    id: str
    verification: Literal["authoritative_read", "cached_read"]
    verified_at: str
    provider: str
    as_of: str


class OperationReceipt(StrictModel):
    version: Literal["operation-receipt/v1"]
    id: str
    intent_id: str
    capability: str
    title: str
    issued_at: str
    business: dict[str, Any]
    environment: Literal["mock", "sandbox", "live"]
    simulated: bool
    simulated_notice: str | None
    outcome: Literal["completed", "denied", "unresolved", "awaiting_approval", "needs_input", "failed"]
    headline: str
    requested_by: dict[str, Any]
    authorization: dict[str, Any]
    operator_decision: dict[str, Any]
    company_confirmation: dict[str, Any]
    unresolved: list[str]
    timeline: list[dict[str, str]]


class WriteReceipt(StrictModel):
    id: str
    operation_id: str
    verification: Literal["verified"]
    verified_at: str
    provider: str
    resource: dict[str, Any]


class Event(StrictModel):
    id: str
    type: str
    created_at: str
    data: dict[str, Any]
    # The X-Request-ID of the call that recorded it; null for background worker events.
    request_id: str | None = None


class IntentResponse(StrictModel):
    id: str
    capability: Literal["products.search", "orders.track", "returns.create"]
    status: Literal["needs_input", "pending_approval", "succeeded", "denied", "failed", "verification_pending"]
    input: dict[str, Any]
    constraints: Constraints
    created_at: str
    updated_at: str
    plan: ExecutionPlan | None
    policy_version: int
    approval: Approval | None
    result: dict[str, Any] | None
    receipt: ReadReceipt | WriteReceipt | None
    error: ErrorDetail | None
    events: list[Event]


class IntentList(StrictModel):
    items: list[IntentResponse]


class Capability(StrictModel):
    id: str
    title: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool
    requires_approval: bool
    version: str


class Business(StrictModel):
    id: str
    name: str


class CapabilitiesResponse(StrictModel):
    business: Business
    capabilities: list[Capability]


class PolicyResponse(StrictModel):
    version: int
    return_window_days: int
    return_fee_cents: int
    require_return_approval: bool


class WriteControlsUpdate(StrictModel):
    writes_enabled: bool


class WriteControlsResponse(StrictModel):
    writes_enabled: bool = Field(description="Whether external writes may be sent now: both switches are on")
    global_writes_enabled: bool = Field(description="GATEWAY_WRITES_ENABLED, set at startup")
    tenant_writes_enabled: bool
    updated_by: str | None
    updated_at: str | None


class MetricsResponse(StrictModel):
    total_intents: int
    successful_intents: int
    pending_approvals: int
    verification_pending: int
    denied_intents: int
    failed_intents: int
    cache_hits: int
    cache_misses: int
    connector_writes: int
    operations_unresolved: int
    by_status: dict[str, int]
    by_capability: dict[str, int]


class WorkspaceConnector(StrictModel):
    id: str
    kind: str
    provider: str
    roles: list[Literal["read", "write", "verify"]]
    capabilities: list[str]
    status: Literal["configured", "missing_credentials", "disabled"]


class SessionResponse(StrictModel):
    tenant_id: str
    operator_id: str
    permissions: list[str]
    expires_at: str | None


class WorkspaceResponse(StrictModel):
    tenant_id: str
    display_name: str
    environment: Literal["mock", "sandbox", "live"]
    currency: str
    policy_version: int
    capabilities: list[str]
    connectors: list[WorkspaceConnector]
