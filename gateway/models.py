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


class PolicySimulationDraft(StrictModel):
    return_window_days: int = Field(ge=1, le=365)
    return_fee_cents: int = Field(ge=0, le=100_000)
    require_return_approval: bool


class SimulationOutcome(StrictModel):
    outcome: Literal["approved", "denied", "other"]
    code: str | None
    reason: str


class ActualSimulationOutcome(SimulationOutcome):
    policy_version: int | None


class PolicySimulationRow(StrictModel):
    intent_id: str
    order_id: str | None
    created_at: str
    actual: ActualSimulationOutcome
    simulated: SimulationOutcome
    change: Literal["approved_to_denied", "denied_to_approved", "unchanged", "not_replayable"]


class PolicySimulationSummary(StrictModel):
    replayed: int
    approved_to_denied: int
    denied_to_approved: int
    unchanged: int
    not_replayable: int


class PolicySimulationResponse(StrictModel):
    simulated: Literal[True]
    notice: str
    draft: PolicySimulationDraft
    current_policy_version: int
    summary: PolicySimulationSummary
    rows: list[PolicySimulationRow]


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
    status: Literal["pending", "approved", "denied", "expired", "stale", "invalidated", "withdrawn"]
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


class ReceiptBusiness(StrictModel):
    tenant_id: str
    display_name: str


class ReceiptRequester(StrictModel):
    principal_id: str
    customer_id: str | None
    at: str


class ReceiptTerms(StrictModel):
    fee_cents: int
    currency: Literal["USD"]


class ReceiptAuthorization(StrictModel):
    grant_id: str | None
    scope: str
    decision: Literal["allowed", "denied", "not_evaluated"]
    reason: str
    policy_version: int | None
    policy_decision: Literal["allowed", "denied", "not_evaluated"]
    policy_code: str | None
    policy_reason: str
    terms: ReceiptTerms | None


class ReceiptOperatorDecision(StrictModel):
    status: Literal["not_required", "pending", "approved", "denied", "expired", "stale", "invalidated", "withdrawn"]
    operator_id: str | None
    at: str | None


class ReceiptCompanyConfirmation(StrictModel):
    status: Literal["verified", "authoritative_read", "cached_read", "not_confirmed"]
    provider: str | None
    return_id: str | None
    verified_at: str | None
    as_of: str | None
    operation_id: str | None
    operation_state: str | None


class ReceiptTimelineEntry(StrictModel):
    at: str
    sentence: str
    type: str


class OperationReceipt(StrictModel):
    version: Literal["operation-receipt/v1"]
    id: str
    intent_id: str
    capability: str
    title: str
    issued_at: str
    business: ReceiptBusiness
    environment: Literal["mock", "sandbox", "live"]
    simulated: bool
    simulated_notice: str | None
    outcome: Literal["completed", "denied", "unresolved", "awaiting_approval", "needs_input", "failed"]
    headline: str
    requested_by: ReceiptRequester
    authorization: ReceiptAuthorization
    operator_decision: ReceiptOperatorDecision
    company_confirmation: ReceiptCompanyConfirmation
    unresolved: list[str]
    timeline: list[ReceiptTimelineEntry]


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


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Percentiles(_Report):
    count: int
    p50_seconds: float | None
    p95_seconds: float | None


class AnalyticsRequests(_Report):
    total: int
    by_status: dict[str, int]
    fulfilled_rate: float | None
    denied_rate: float | None
    needs_input_rate: float | None
    failed_rate: float | None
    open: int


class AnalyticsCapability(_Report):
    capability: str
    total: int
    by_status: dict[str, int]
    time_to_outcome: Percentiles


class AnalyticsAgent(_Report):
    principal_id: str
    total: int
    by_status: dict[str, int]


class AnalyticsReason(_Report):
    code: str
    count: int


class AnalyticsApprovals(_Report):
    waiting: int
    decided: int
    wait: Percentiles


class AnalyticsCache(_Report):
    hits: int
    misses: int
    hit_rate: float | None


class AnalyticsProvider(_Report):
    operation_failures: int
    verification_pending_events: int
    verification_mismatches: int
    unresolved_operations: int
    oldest_unresolved_seconds: float | None


class AnalyticsDay(_Report):
    date: str
    total: int
    succeeded: int


class AnalyticsResponse(_Report):
    window_days: int
    since: str
    generated_at: str
    environment: str
    traffic_class: str = Field(description="fixture, sandbox or live; fixture traffic is never customer adoption")
    truncated: bool = Field(description="True when the window held more intents than were analysed")
    requests: AnalyticsRequests
    by_capability: list[AnalyticsCapability]
    by_agent: list[AnalyticsAgent]
    reasons: dict[str, list[AnalyticsReason]]
    approvals: AnalyticsApprovals
    cache: AnalyticsCache
    provider: AnalyticsProvider
    daily: list[AnalyticsDay]


class MappingProposalRequest(_Report):
    kind: Literal["sample", "openapi"] = Field(description="sample: one JSON response of the catalog endpoint")
    provider: str = Field(min_length=1, max_length=80, description="Human label for the store")
    url: str | None = Field(default=None, max_length=500,
                            description="sample: the catalog endpoint URL; openapi: where the spec is served")
    document: Any = Field(default=None, description="The sample response or OpenAPI document; fetched from url if omitted")
    base_url: str | None = Field(default=None, max_length=300, description="openapi: override the spec's server URL")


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
