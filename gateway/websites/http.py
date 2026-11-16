"""HTTP routes for website onboarding. Tenant and actor come only from the authenticated principal."""
from typing import Annotated, Any, Callable

from fastapi import APIRouter, Depends, Response

from gateway.websites.schemas import InspectionCreate, WebsiteCreate, WebsiteResponse
from gateway.websites.service import WebsiteService

ERRORS = {401: {"description": "Missing or invalid credential"},
          403: {"description": "Operator permission required"},
          404: {"description": "website_not_found"},
          409: {"description": "website_already_registered"},
          422: {"description": "invalid_url, invalid_descriptor_url or invalid_request"},
          429: {"description": "inspection_limit_reached or request rate limit; see Retry-After"}}


def website_router(service: WebsiteService, viewer: Callable[..., Any]) -> APIRouter:
    # Provisional owner decision ("for now anyone can register a website"): any authenticated operator with
    # `viewer` in the tenant may register and re-inspect. Tenant scoping, egress controls and per-tenant limits
    # remain the safeguards.
    router = APIRouter(prefix="/v1/websites", tags=["Website onboarding"])

    @router.post("", response_model=WebsiteResponse, status_code=202,
                 responses={200: {"model": WebsiteResponse, "description": "Already registered with this descriptor"},
                            **{k: v for k, v in ERRORS.items() if k != 404}})
    def register_website(body: WebsiteCreate, response: Response, actor: Annotated[Any, Depends(viewer)]):
        status, view = service.register(actor, body.url, body.descriptor.url if body.descriptor else None)
        response.status_code = status
        return view

    @router.get("/{website_id}", response_model=WebsiteResponse,
                responses={k: v for k, v in ERRORS.items() if k in (401, 403, 404)})
    def get_website(website_id: str, actor: Annotated[Any, Depends(viewer)]):
        return service.get(actor, website_id)

    @router.post("/{website_id}/inspections", response_model=WebsiteResponse, status_code=202,
                 responses={k: v for k, v in ERRORS.items() if k != 409})
    def reinspect_website(website_id: str, body: InspectionCreate, actor: Annotated[Any, Depends(viewer)]):
        return service.reinspect(actor, website_id, body.descriptor.url if body.descriptor else None)

    return router
