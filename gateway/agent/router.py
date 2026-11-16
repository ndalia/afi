"""HTTP surface for the company agent. Protocol adapters (MCP, bot 09) call these same routes."""
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from gateway.agent.contract import AgentContinuation, AgentRequest, AgentRequestView, CancelRequest

TAGS = ["Company agent"]


def _key(request: Request, value: str) -> str:
    if len(request.headers.getlist("idempotency-key")) != 1 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
        raise HTTPException(422, detail={"code": "invalid_idempotency_key",
                                         "message": "Supply exactly one Idempotency-Key of 1–128 letters, digits, "
                                                    "dots, colons, underscores, or hyphens"})
    return value


def agent_router(service, agent) -> APIRouter:
    router = APIRouter(prefix="/v1/agent", tags=TAGS)
    Agent = Annotated[object, Depends(agent)]
    Key = Annotated[str, Header(min_length=1, max_length=128)]

    @router.post("/requests", response_model=AgentRequestView)
    def submit(request: Request, body: AgentRequest, actor: Agent, idempotency_key: Key):
        """Submit a business outcome. The Idempotency-Key is the stable request key."""
        return service.submit(actor, body, _key(request, idempotency_key))

    @router.get("/requests/{request_id}", response_model=AgentRequestView)
    def status(request_id: str, actor: Agent):
        """Current state; advances approved or settled steps through the engine first."""
        return service.get(actor, request_id)

    @router.post("/requests/{request_id}/continuations", response_model=AgentRequestView)
    def continue_request(request: Request, request_id: str, body: AgentContinuation, actor: Agent,
                         idempotency_key: Key):
        """Answer a needs_input clarification; creates the next revision."""
        return service.continue_(actor, request_id, body, _key(request, idempotency_key))

    @router.post("/requests/{request_id}/cancel", response_model=AgentRequestView)
    def cancel(request_id: str, body: CancelRequest, actor: Agent):
        """Stop future dispatch. Committed effects are reported, never reversed."""
        return service.cancel(actor, request_id, body)

    return router
