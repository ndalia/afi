"""Website registration and inspection contract, version website-inspection/v1.

Published for the console (bot 06) and the connection lab (bot 12). Every field is
public, bounded evidence: no fetched secrets, cookies or full page bodies.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "website-inspection/v1"

WebsiteStatus = Literal["queued", "inspecting", "reachable", "unreachable", "blocked_destination",
                        "unsupported_site", "integration_candidate"]
InspectionResult = Literal["reachable", "unreachable", "blocked_destination", "unsupported_site",
                           "integration_candidate"]
InspectionState = Literal["queued", "running", "completed", "interrupted"]
Outcome = Literal["passed", "failed", "partial", "skipped"]
NextActionCode = Literal["connect_account", "configure_custom_api", "supply_descriptor", "review_descriptor",
                         "retry_inspection", "fix_url", "integration_not_supported"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DescriptorInput(_Model):
    """An operator-supplied integration descriptor. Only OpenAPI 3 JSON is analyzed in v1."""
    kind: Literal["openapi"]
    url: str = Field(min_length=1, max_length=2048)


class WebsiteCreate(_Model):
    url: str = Field(min_length=1, max_length=2048, description="Public HTTPS URL of the business website")
    descriptor: DescriptorInput | None = None


class InspectionCreate(_Model):
    descriptor: DescriptorInput | None = None


class SafeError(_Model):
    code: str
    message: str


class Observation(_Model):
    source: str | None = Field(description="URL the check ran against, when one was contacted")
    check: str
    outcome: Outcome
    code: str


class NotPerformed(_Model):
    check: str
    reason: str


class PlatformHint(_Model):
    platform: str
    confidence: Literal["hint_only"]
    evidence: str
    source: str


class DeclaredDescriptor(_Model):
    kind: Literal["openapi", "mcp"]
    url: str
    status: Literal["declared_unverified"]
    fetched: Literal[False]
    source: str


class RouteMatch(_Model):
    requirement: str
    label: str
    capability: str
    role: str
    expected: str
    status: Literal["ready", "needs_adapter", "partial", "missing"]
    endpoint: str | None
    operation_id: str | None
    notes: list[str]
    alternatives: list[str]


class GuaranteeObservation(_Model):
    setting: str
    proposed: bool | int | None
    spec_suggests: bool
    evidence: str
    confirm: str


class WriteProposal(_Model):
    endpoint: str | None
    status: Literal["not_enabled"]
    reason: str


class DescriptorAnalysis(_Model):
    """OpenAPI analysis of an operator-supplied descriptor. A proposal only: nothing is enabled."""
    kind: Literal["openapi"]
    url: str
    final_url: str | None
    status: Literal["analyzed", "fetch_failed", "rejected"]
    proposal_only: Literal[True] = True
    title: str | None = None
    spec_version: str | None = None
    declared_base_url: str | None = Field(default=None, description="Untrusted; from the descriptor's servers")
    endpoint_count: int = 0
    external_refs_ignored: int = 0
    matches: list[RouteMatch] = []
    guarantees: list[GuaranteeObservation] = []
    missing: list[str] = []
    write: WriteProposal | None = None
    ignored: list[str] = []
    error: SafeError | None = None


class RequiredConnection(_Model):
    adapter_id: str
    auth: str
    account_verification: Literal["required"]
    description: str


class UnavailableCapability(_Model):
    capability: str
    reason: str


class IntegrationCandidate(_Model):
    adapter_id: str
    adapter_name: str
    implementation: Literal["implemented", "planned"]
    confidence: Literal["descriptor_match", "partial_descriptor_match", "hint_only"]
    selected: Literal[False] = Field(default=False, description="A suggestion; the operator selects and connects")
    evidence: list[str]
    required_connection: RequiredConnection | None
    supported_capabilities: list[str]
    unavailable_capabilities: list[UnavailableCapability]
    missing_requirements: list[str]
    next_action: NextActionCode


class NextAction(_Model):
    action: NextActionCode
    adapter_id: str | None = None
    url: str | None = None
    message: str


class Inspection(_Model):
    id: str
    website_id: str
    state: InspectionState
    result: InspectionResult | None
    egress_profile: str = Field(description="'public', or the named local test configuration that allowed fixtures")
    requested_at: str
    requested_by: str
    started_at: str | None
    completed_at: str | None
    duration_ms: int | None
    public_inspection_only: Literal[True] = True
    private_access: Literal[False] = False
    write_ready: Literal[False] = False
    final_url: str | None = None
    final_origin: str | None = None
    http_status: int | None = None
    redirect_count: int = 0
    content_truncated: bool = False
    content_sample_bytes: int = 0
    title: str | None = None
    description: str | None = None
    observations: list[Observation] = []
    platform_hints: list[PlatformHint] = []
    declared_descriptors: list[DeclaredDescriptor] = []
    descriptor_analysis: DescriptorAnalysis | None = None
    integration_candidates: list[IntegrationCandidate] = []
    tests_not_performed: list[NotPerformed] = []
    error: SafeError | None = None
    next_actions: list[NextAction] = []


class InspectionSummary(_Model):
    id: str
    state: InspectionState
    result: InspectionResult | None
    requested_at: str
    completed_at: str | None


class WebsiteResponse(_Model):
    schema_version: Literal["website-inspection/v1"] = SCHEMA_VERSION
    id: str
    submitted_url: str
    normalized_url: str
    origin: str
    descriptor_url: str | None
    status: WebsiteStatus
    created_at: str
    created_by: str
    inspected_at: str | None
    latest_inspection: Inspection | None
    inspections: list[InspectionSummary] = Field(description="Most recent first, at most 20")
