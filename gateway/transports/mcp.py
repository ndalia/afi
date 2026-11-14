"""Local Streamable HTTP MCP adapter over the existing authorized HTTP service.

The in-process ASGI bridge deliberately runs the same routes, validation, limits,
policy, operation ledger, and verifier as REST. Credentials never go downstream.
"""
import json
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from ..auth import authenticate_demo
from ..identity.errors import IdentityError
from ..limits import RequestLimiter
from ..models import CapabilitiesResponse, IntentRequest, IntentResponse
from ..observability import current_request_id


class AgentGate:
    """Authenticate every protocol message before metadata or tools are served.

    Stateless MCP requests cannot inherit another customer's session. The SDK's
    default localhost Host/Origin protections remain enabled as a second boundary.
    """
    def __init__(self, mcp_app, gateway):
        self.app = mcp_app
        self.gateway = gateway
        config = gateway.state.settings
        # Protocol metadata has its own window; a tool's internal HTTP request
        # must not spend the application's principal/tenant allowance twice.
        self.limiter = RequestLimiter(principal_per_minute=config.rate_limit_per_minute,
                                      tenant_per_minute=config.limit_tenant_per_minute,
                                      max_inflight_writes_per_tenant=config.limit_max_inflight_writes)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            try:
                headers = Headers(scope=scope)
                identity = self.gateway.state.identity
                actor = identity.agent(headers) if identity else authenticate_demo(headers)
                if actor.role != "agent":
                    raise HTTPException(403, detail={"code": "agent_required",
                                                    "message": "MCP requires a customer agent credential"})
                scope.setdefault("state", {})["principal"] = actor
                self.limiter.check(actor, write=False)
            except HTTPException as exc:
                return await JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                                          headers=exc.headers)(scope, receive, send)
            except IdentityError as exc:
                return await JSONResponse({"detail": {"code": exc.code, "message": exc.message}},
                                          status_code=exc.status,
                                          headers={"WWW-Authenticate": "Bearer"} if exc.status == 401 else None)(scope, receive, send)
        await self.app(scope, receive, send)


def create_mcp(gateway):
    server = MCPServer(
        "afi_mcp", version="0.1.0", title="AFI company gateway",
        instructions=("Discover the company's permitted capabilities before submitting a structured request. "
                      "Reuse the exact idempotency key and payload after a timeout. "
                      "Approval belongs to an independently authenticated business operator. "
                      "verification_pending means the effect is unresolved: poll the original request, "
                      "never create a replacement write. Use the configured customer-agent credential, "
                      "never an operator or provider credential."))

    async def call_api(ctx, method, path, *, body=None, key=None):
        # Only these fixed application paths are callable; tool input cannot select a URL.
        headers = {"Authorization": (ctx.headers or {}).get("authorization", "")}
        if rid := current_request_id():
            headers["X-Request-ID"] = rid
        if key is not None:
            headers["Idempotency-Key"] = key
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway),
                                     base_url="http://afi.internal", follow_redirects=False) as client:
            response = await client.request(method, path, headers=headers, json=body)
        if response.status_code >= 400:
            # Gateway errors are already redacted; never reflect a raw provider exception.
            detail = response.json().get("detail", {"code": "request_failed"})
            error = {"status": response.status_code, "detail": detail,
                     "request_id": response.headers.get("x-request-id")}
            if retry_after := response.headers.get("retry-after"):
                error["retry_after_seconds"] = int(retry_after)
            raise ToolError(json.dumps(error, separators=(",", ":")))
        return response.json()

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                             idempotentHint=True, openWorldHint=True))
    async def afi_capabilities(ctx: Context) -> CapabilitiesResponse:
        """Discover permitted company capabilities, input schemas, versions and approval requirements.

        A listed capability is information about supported outcomes, not permission
        to act on another customer. Current authority is rechecked on every request.
        """
        return CapabilitiesResponse.model_validate(await call_api(ctx, "GET", "/v1/capabilities"))

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                             idempotentHint=True, openWorldHint=True))
    async def afi_request(
        request: IntentRequest,
        idempotency_key: Annotated[str, Field(min_length=1, max_length=128,
                                              pattern=r"^[A-Za-z0-9._:-]+$")],
        ctx: Context,
    ) -> IntentResponse:
        """Submit one typed business outcome with customer constraints and a stable logical request key.

        Supports only published capabilities. Returns needs_input, pending_approval,
        verification_pending, succeeded, denied or failed with evidence. A return
        creates a return record, never a refund. Reuse the same key AND exact payload
        for retries; a changed payload conflicts. Corrected input needs a new key.
        This tool cannot approve plans, change policies, or run arbitrary APIs.
        """
        return IntentResponse.model_validate(await call_api(
            ctx, "POST", "/v1/intents", body=request.model_dump(mode="json"), key=idempotency_key))

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                             idempotentHint=True, openWorldHint=True))
    async def afi_request_status(
        intent_id: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")],
        ctx: Context,
    ) -> IntentResponse:
        """Read the caller's existing intent, current state, event trace, result and receipt.

        Poll the same intent while waiting for operator approval or verification.
        Only authoritative verified outcomes are success. This read never retries a
        provider write and cannot access another customer's or tenant's intent.
        """
        return IntentResponse.model_validate(await call_api(ctx, "GET", f"/v1/intents/{intent_id}"))

    security = None
    if gateway.state.identity is not None:
        origin = gateway.state.identity.settings.public_origin.rstrip("/")
        parsed = urlsplit(origin)
        security = TransportSecuritySettings(allowed_hosts=[parsed.netloc, f"{parsed.hostname}:443"],
                                              allowed_origins=[origin])
    app = server.streamable_http_app(streamable_http_path="/", stateless_http=True,
                                      json_response=True, max_request_body_size=16_384,
                                      transport_security=security)
    return server, AgentGate(app, gateway)
