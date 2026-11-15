"""Browser login and customer consent endpoints, backed by durable server state."""
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from pathlib import Path

from .errors import IdentityError
from .runtime import (CONSENT_VERSION, CUSTOMER_COOKIE, LOGIN_COOKIE, OPERATOR_COOKIE,
                      grant_view, secret_hash)
from ..auth import Principal
from ..limits import RequestLimiter


class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    client_id: str = Field(min_length=1, max_length=120)
    scopes: list[Literal["products.search", "orders.track", "returns.create"]] = Field(min_length=1, max_length=3)
    allowed_resources: list[str] | None = Field(default=None, max_length=100)
    expires_in_seconds: int = Field(default=3600, ge=60, le=86400)
    consent_version: Literal["afi-v1"]
    confirmed: bool


class IdentityResponseHeaders:
    """Cookie-authenticated API data and login callbacks must never be cached."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        private_path = scope.get("path", "").startswith(("/v1/", "/auth/", "/delegate"))
        async def private_send(message):
            if message["type"] == "http.response.start" and private_path:
                message["headers"] = [(k, v) for k, v in message.get("headers", [])
                                      if k.lower() not in {b"cache-control", b"referrer-policy"}]
                message["headers"].extend([(b"cache-control", b"no-store"), (b"referrer-policy", b"no-referrer")])
            await send(message)
        await self.app(scope, receive, private_send)


def install_identity_routes(app: FastAPI, identity, profiles):
    @app.get("/v1/auth/config", tags=["Authentication"])
    def auth_config():
        return {**({"local_lab_url": "/lab"} if getattr(app.state, "local_lab", False) else {}),
                "mode": "oidc" if identity else "demo",
                "operator_login_url": "/auth/login?role=operator" if identity else None,
                "customer_login_url": "/auth/login?role=customer" if identity else None}

    @app.get("/delegate", include_in_schema=False)
    def consent_page():
        return FileResponse(Path(__file__).resolve().parents[1] / "static" / "delegation.html",
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    if identity is None:
        return
    app.add_middleware(IdentityResponseHeaders)

    # One fixed public-login key bounds anonymous traffic without storing attacker IPs/IDs.
    # Deployment edge/shared limits remain required across multiple instances.
    login_limiter = RequestLimiter(principal_per_minute=30, tenant_per_minute=30,
                                   max_inflight_writes_per_tenant=4)
    login_actor = Principal("afi_login", "public_login", "public", None, frozenset())

    @app.exception_handler(IdentityError)
    async def identity_error(request, exc):
        return JSONResponse({"detail": {"code": exc.code, "message": exc.message}}, status_code=exc.status,
                            headers={"WWW-Authenticate": "Bearer"} if exc.status == 401 else None)

    def private(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/auth/login", tags=["Authentication"])
    async def login(role: Literal["operator", "customer"] = "operator"):
        login_limiter.check(login_actor, write=True)
        with login_limiter.write_slot(login_actor):
            location, binding = await identity.begin(role)
        response = private(RedirectResponse(location, status_code=303))
        response.set_cookie(LOGIN_COOKIE, binding, max_age=600, secure=True, httponly=True,
                            samesite="lax", path="/")
        return response

    @app.get("/auth/callback", tags=["Authentication"])
    async def callback(request: Request, state: str = "", code: str = "", error: str | None = None):
        if error:
            raise IdentityError(401, "login_cancelled", "Sign-in was not completed; start again")
        role, sid = await identity.complete(state, code, request.cookies.get(LOGIN_COOKIE, ""))
        response = private(RedirectResponse("/" if role == "operator" else "/delegate", status_code=303))
        response.delete_cookie(LOGIN_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
        name = OPERATOR_COOKIE if role == "operator" else CUSTOMER_COOKIE
        response.set_cookie(name, sid, max_age=identity.settings.session_seconds, secure=True,
                            httponly=True, samesite="lax", path="/")
        return response

    @app.post("/auth/logout", tags=["Authentication"])
    def logout(request: Request):
        identity.operator(request)
        identity.store.revoke_session(secret_hash(request.cookies[OPERATOR_COOKIE]))
        response = private(JSONResponse({"signed_out": True}))
        response.delete_cookie(OPERATOR_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
        return response

    @app.post("/auth/customer-logout", tags=["Authentication"])
    def customer_logout(request: Request):
        identity.customer(request)
        identity.store.revoke_session(secret_hash(request.cookies[CUSTOMER_COOKIE]))
        response = private(JSONResponse({"signed_out": True}))
        response.delete_cookie(CUSTOMER_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
        return response

    @app.get("/v1/customer-session", tags=["Customer delegation"])
    def customer_session(request: Request):
        customer = identity.customer(request)
        session = request.state.identity_session
        return private(JSONResponse({"customer_id": customer.customer_id,
                                     "csrf_token": session["csrf"], "expires_at":
                                     datetime.fromtimestamp(session["expires_at"], timezone.utc).isoformat()}))

    @app.get("/v1/delegation-clients", tags=["Customer delegation"])
    def clients(request: Request):
        customer = identity.customer(request)
        return private(JSONResponse({"clients": identity.store.clients(customer.tenant_id)}))

    @app.get("/v1/delegations", tags=["Customer delegation"])
    def delegations(request: Request):
        customer = identity.customer(request)
        return private(JSONResponse({"grants": [grant_view(g) for g in
                                     identity.grants.list_for_customer(customer.tenant_id, customer.customer_id)]}))

    @app.post("/v1/delegations", tags=["Customer delegation"])
    def consent(request: Request, body: ConsentRequest, idempotency_key: str = Header()):
        customer = identity.customer(request)
        if len(request.headers.getlist("idempotency-key")) != 1:
            raise IdentityError(422, "invalid_idempotency_key", "Supply exactly one Idempotency-Key")
        import re
        if body.allowed_resources is not None and (not body.allowed_resources or any(
                not re.fullmatch(r"order:[A-Za-z0-9_-]{1,80}", r) for r in body.allowed_resources)):
            raise IdentityError(422, "invalid_resource", "Resource restrictions must name permitted order references")
        profile = profiles.get(customer.tenant_id)
        enabled = profile.available_capabilities() if profile else frozenset()
        grant, token = identity.delegate(customer, body, idempotency_key, enabled)
        return private(JSONResponse({"grant": grant_view(grant), "agent_token": token,
            "message": "Copy this agent credential once; it is not stored in retrievable form." if token else
                       "Consent already exists. Its secret cannot be shown again; revoke and re-consent if it was lost."}))

    @app.delete("/v1/delegations/{grant_id}", tags=["Customer delegation"])
    def revoke(request: Request, grant_id: str):
        customer = identity.customer(request)
        grant = identity.grants.get_record(customer.tenant_id, grant_id)
        if grant is None or grant.customer_id != customer.customer_id:
            raise IdentityError(404, "not_found", "Delegation not found")
        grant = identity.grants.revoke(customer.tenant_id, grant_id,
                                      datetime.fromtimestamp(identity.clock(), timezone.utc))
        return private(JSONResponse({"grant": grant_view(grant)}))
