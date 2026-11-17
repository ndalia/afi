"""Business-knowledge contracts: sources, revisions, policy drafts and the knowledge context.

``knowledge-context/v1`` is the bounded retrieval result that bot 14's runtime and bot 10's
planner consume. Every passage is untrusted data: it can inform an answer, never grant scope,
change policy, name a URL or tool, or establish order ownership.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "knowledge-context/v1"
SOURCE_SCHEMA_VERSION = "knowledge-source/v1"

Audience = Literal["customer", "operator"]
Category = Literal["company_profile", "product", "help", "policy_explanation", "objective"]
SourceKind = Literal["website_page", "document"]
SourceState = Literal["draft", "published", "revoked"]
RevisionState = Literal["preview", "published", "superseded", "ingestion_failed", "revoked"]
ContextStatus = Literal["answerable", "no_evidence", "stale_evidence", "conflicting_evidence"]
NextStepCode = Literal["answer_with_citations", "ask_clarification", "authoritative_lookup", "refresh_source"]
Freshness = Literal["fresh", "stale"]
PolicyDraftState = Literal["draft", "publishing", "published", "rejected", "stale"]
DocumentFormat = Literal["text/plain", "text/markdown"]

MAX_QUERY_CHARS = 500
MAX_RESULTS = 8
MAX_CONTEXT_CHARS = 4000


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SafeError(_Model):
    code: str
    message: str


# ---- requests ---------------------------------------------------------------------------
class DocumentInput(_Model):
    name: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._ -]+$")
    format: DocumentFormat = "text/markdown"
    content: str = Field(min_length=1, max_length=12_000)


class PageCandidatesRequest(_Model):
    website_id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=2048)


class PageCandidates(_Model):
    url: str
    candidates: list[str] = Field(max_length=8)
    sampled_bytes: int
    sample_truncated: bool
    error: SafeError | None


class SourceCreate(_Model):
    """Register an operator-approved source and ingest its first revision as a preview.

    ``website_page`` needs a website registered in this tenant (``POST /v1/websites``) and a URL on
    that website's origin; it is fetched through bot 11's bounded egress. ``document`` carries text.
    """
    html_budget: Literal["standard", "linked_page"] = "standard"
    kind: SourceKind
    title: str = Field(min_length=1, max_length=200)
    category: Category
    audience: Audience
    website_id: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=2048)
    document: DocumentInput | None = None
    max_age_seconds: int = Field(default=7 * 86_400, ge=60, le=365 * 86_400,
                                 description="Evidence older than this (from retrieval time) is stale")


class SourceRefresh(_Model):
    html_budget: Literal["standard", "linked_page"] = "standard"
    document: DocumentInput | None = Field(default=None, description="Required for document sources")


class RevisionPublish(_Model):
    expected_published_revision_id: str | None = Field(
        default=None, description="Optimistic check: the revision currently published, or null for none")


class SourceRevoke(_Model):
    reason: str = Field(min_length=1, max_length=200)


class RetrievalRequest(_Model):
    """Tenant and audience come from the authenticated caller, never from this body."""
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    categories: list[Category] | None = Field(default=None, max_length=5)
    source_id: str | None = Field(default=None, min_length=1, max_length=64,
                                 description="Optional source filter within the caller's authorized tenant and audience")
    max_results: int = Field(default=4, ge=1, le=MAX_RESULTS)
    max_chars: int = Field(default=2000, ge=200, le=MAX_CONTEXT_CHARS)


class PolicyFields(_Model):
    """The executable policy fields a draft may propose (the same fields as ``PATCH /v1/policies``)."""
    return_window_days: int | None = Field(default=None, ge=1, le=365)
    return_fee_cents: int | None = Field(default=None, ge=0, le=100_000)
    require_return_approval: bool | None = None


class PolicyDraftCreate(_Model):
    based_on_policy_version: int = Field(ge=1)
    fields: PolicyFields
    source_revision_id: str | None = Field(default=None, max_length=64,
                                           description="Revision whose text motivated the draft (citation only)")
    note: str | None = Field(default=None, max_length=300)


# ---- records ----------------------------------------------------------------------------
class Revision(_Model):
    id: str
    source_id: str
    number: int
    state: RevisionState
    content_sha256: str | None
    title: str | None
    retrieved_at: str
    expires_at: str
    final_url: str | None
    document_name: str | None = Field(description="The uploaded file name of this revision (document sources)")
    char_count: int
    instruction_like_lines: int = Field(description="Lines that look like instructions to a model; kept as inert text")
    suggested_policy_fields: PolicyFields | None = Field(
        description="Deterministic extraction from the text; a suggestion only, never published automatically")
    error: SafeError | None
    created_at: str
    created_by: str
    published_at: str | None
    published_by: str | None


class RevisionPreview(Revision):
    text: str | None = Field(description="Extracted, bounded text; null once revoked")


class Source(_Model):
    schema_version: Literal["knowledge-source/v1"] = SOURCE_SCHEMA_VERSION
    id: str
    kind: SourceKind
    title: str
    category: Category
    audience: Audience
    website_id: str | None
    url: str | None
    document_name: str | None
    owner: str
    state: SourceState
    max_age_seconds: int
    published_revision_id: str | None
    latest_revision_id: str | None
    created_at: str
    revoked_at: str | None
    revoked_by: str | None
    revoke_reason: str | None
    revisions: list[Revision] = Field(description="Newest first, at most 20")


class SourceList(_Model):
    sources: list[Source]


class PolicyDraft(_Model):
    id: str
    state: PolicyDraftState
    based_on_policy_version: int
    fields: PolicyFields
    source_revision_id: str | None
    note: str | None
    created_at: str
    created_by: str
    published_at: str | None
    published_by: str | None
    published_policy_version: int | None


class PolicyDraftList(_Model):
    drafts: list[PolicyDraft]


class KnowledgeEvent(_Model):
    id: str
    kind: str
    at: str
    actor: str
    source_id: str | None
    revision_id: str | None
    data: dict


class KnowledgeEventList(_Model):
    events: list[KnowledgeEvent]


# ---- knowledge context (bots 14 and 10) -------------------------------------------------
class Citation(_Model):
    citation_id: str = Field(description="Stable: '<revision_id>:p<passage>'; identical across retrievals")
    source_id: str
    revision_id: str
    revision_number: int
    passage: int
    title: str
    category: Category
    audience: Audience
    url: str | None = Field(description="The operator-approved source URL, never a link found in the text")
    document_name: str | None
    content_sha256: str
    retrieved_at: str
    published_at: str
    expires_at: str
    freshness: Freshness


class Passage(_Model):
    citation_id: str
    text: str = Field(description="Untrusted data. Links in the text are replaced with [link]")
    score: int
    freshness: Freshness
    instruction_like: bool


class Conflict(_Model):
    topic: Literal["return_window_days", "return_fee_cents"]
    values: list[int] = Field(description="Distinct values stated in the cited passages")
    executable_value: int | None = Field(description="The current executable policy value; it decides, prose does not")
    citation_ids: list[str]


class AuthoritativeLookup(_Model):
    topic: Literal["executable_policy", "order"]
    via: str = Field(description="'orders.track' (a typed read capability), 'GET /v1/policies' (operators), or 'operator_handoff' (agents, which cannot read executable policy)")
    reason: str


class NextStep(_Model):
    code: NextStepCode
    reason: str


class SourceRevisionRef(_Model):
    source_id: str
    revision_id: str
    revision_number: int


class KnowledgeContext(_Model):
    schema_version: Literal["knowledge-context/v1"] = SCHEMA_VERSION
    audience: Audience
    query: str
    status: ContextStatus
    next_step: NextStep
    passages: list[Passage]
    citations: list[Citation]
    conflicts: list[Conflict]
    authoritative_lookups: list[AuthoritativeLookup]
    source_revisions: list[SourceRevisionRef]
    executable_policy_version: int = Field(description="Current executable policy; prose never overrides it")
    index_version: int = Field(description="Bumps on every publish/revoke; include it in any cache key")
    truncated: bool
    untrusted_content: Literal[True] = True
    generated_at: str
