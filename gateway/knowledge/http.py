"""HTTP routes for business knowledge. Tenant, audience and actor come only from the authenticated principal."""
from typing import Annotated, Any, Callable

from fastapi import APIRouter, Depends, Response

from gateway.identity.context import OperatorPermission
from gateway.identity.http import require_permission
from gateway.knowledge.schemas import (KnowledgeContext, KnowledgeEventList, PolicyDraft, PolicyDraftCreate,
                                       PolicyDraftList, PageCandidates, PageCandidatesRequest, RetrievalRequest, RevisionPreview, RevisionPublish, Source,
                                       SourceCreate, SourceList, SourceRefresh, SourceRevoke)
from gateway.knowledge.service import KnowledgeService

ERRORS = {401: {"description": "Missing or invalid credential"},
          403: {"description": "operator_required, permission_required or knowledge_audience_denied"},
          404: {"description": "source_not_found, revision_not_found, website_not_found or policy_draft_not_found"},
          409: {"description": "source_revoked, revision_not_previewable, published_revision_conflict,"
                               " policy_draft_not_open or policy_version_conflict"},
          422: {"description": "invalid_source, invalid_url, url_not_on_website, empty_policy_draft or invalid_request"}}


def _errors(*codes):
    return {k: v for k, v in ERRORS.items() if k in codes}


def knowledge_router(service: KnowledgeService, operator: Callable[..., Any], reader: Callable[..., Any]) -> APIRouter:
    viewer = require_permission(OperatorPermission.VIEWER, operator)
    publisher = require_permission(OperatorPermission.KNOWLEDGE_PUBLISHER, operator)
    editor = require_permission(OperatorPermission.POLICY_EDITOR, operator)
    policy_publisher = require_permission(OperatorPermission.POLICY_PUBLISHER, operator)
    router = APIRouter(prefix="/v1/knowledge", tags=["Business knowledge"])

    @router.post("/retrieve", response_model=KnowledgeContext, responses={
        200: {"headers": {"X-AFI-Knowledge-Cache": {
            "description": "This authorized request's knowledge cache outcome",
            "schema": {"type": "string", "enum": ["hit", "miss"]}}}},
        **_errors(401, 403, 422)})
    def retrieve_knowledge(body: RetrievalRequest, response: Response, actor: Annotated[Any, Depends(reader)]):
        """The bounded ``knowledge-context/v1``. Agents see customer material; operators also see operator material."""
        context, cache_status = service.context_with_cache(actor, body)
        response.headers["X-AFI-Knowledge-Cache"] = cache_status
        return context

    @router.post("/page-candidates", response_model=PageCandidates, responses=_errors(401, 403, 404, 422))
    def page_candidates(body: PageCandidatesRequest, actor: Annotated[Any, Depends(publisher)]):
        """Read one bounded public HTML sample and return same-origin content links; no crawling."""
        return service.page_candidates(actor, body.website_id, body.url)

    @router.get("/sources", response_model=SourceList, responses=_errors(401, 403))
    def list_knowledge_sources(actor: Annotated[Any, Depends(viewer)], website_id: str | None = None,
                               url: str | None = None, audience: str | None = None, category: str | None = None):
        return service.list_sources(actor, website_id, url, audience, category)

    @router.post("/sources", response_model=Source, status_code=201, responses=_errors(401, 403, 404, 422))
    def create_knowledge_source(body: SourceCreate, actor: Annotated[Any, Depends(publisher)]):
        """Register an approved source and ingest its first revision as a preview. Nothing is retrievable until published."""
        return service.create_source(actor, body)

    @router.get("/sources/{source_id}", response_model=Source, responses=_errors(401, 403, 404))
    def get_knowledge_source(source_id: str, actor: Annotated[Any, Depends(viewer)]):
        return service.get_source(actor, source_id)

    @router.get("/sources/{source_id}/revisions/{revision_id}", response_model=RevisionPreview,
                responses=_errors(401, 403, 404))
    def get_knowledge_revision(source_id: str, revision_id: str, actor: Annotated[Any, Depends(viewer)]):
        return service.get_revision(actor, source_id, revision_id)

    @router.post("/sources/{source_id}/refresh", response_model=Source, responses=_errors(401, 403, 404, 409, 422))
    def refresh_knowledge_source(source_id: str, body: SourceRefresh, actor: Annotated[Any, Depends(publisher)]):
        return service.refresh_source(actor, source_id, body.document, body.html_budget)

    @router.post("/sources/{source_id}/revisions/{revision_id}/publish", response_model=Source,
                 responses=_errors(401, 403, 404, 409, 422))
    def publish_knowledge_revision(source_id: str, revision_id: str, body: RevisionPublish,
                                   actor: Annotated[Any, Depends(publisher)]):
        return service.publish_revision(actor, source_id, revision_id, body.expected_published_revision_id)

    @router.post("/sources/{source_id}/revoke", response_model=Source, responses=_errors(401, 403, 404, 422))
    def revoke_knowledge_source(source_id: str, body: SourceRevoke, actor: Annotated[Any, Depends(publisher)]):
        return service.revoke_source(actor, source_id, body.reason)

    @router.get("/policy-drafts", response_model=PolicyDraftList, responses=_errors(401, 403))
    def list_policy_drafts(actor: Annotated[Any, Depends(viewer)]):
        return service.list_policy_drafts(actor)

    @router.post("/policy-drafts", response_model=PolicyDraft, status_code=201, responses=_errors(401, 403, 404, 422))
    def create_policy_draft(body: PolicyDraftCreate, actor: Annotated[Any, Depends(editor)]):
        """Propose structured policy fields. A draft never changes executable policy until a policy publisher publishes it."""
        return service.create_policy_draft(actor, body)

    @router.get("/policy-drafts/{draft_id}", response_model=PolicyDraft, responses=_errors(401, 403, 404))
    def get_policy_draft(draft_id: str, actor: Annotated[Any, Depends(viewer)]):
        return service.get_policy_draft(actor, draft_id)

    @router.post("/policy-drafts/{draft_id}/publish", response_model=PolicyDraft, responses=_errors(401, 403, 404, 409))
    def publish_policy_draft(draft_id: str, actor: Annotated[Any, Depends(policy_publisher)]):
        """Publish through the engine's versioned policy update; approvals bound to the old version stop authorizing."""
        return service.publish_policy_draft(actor, draft_id)

    @router.get("/events", response_model=KnowledgeEventList, responses=_errors(401, 403))
    def list_knowledge_events(actor: Annotated[Any, Depends(viewer)]):
        return service.events(actor)

    return router
