"""Run locally: python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000."""
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Annotated
import re
from uuid import uuid4
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from .auth import DEMO_PRINCIPALS, Principal, authenticate_demo
from .commerce import ConnectorConfigError, ConnectorRegistry, http_factory, mapped_http_factory
from .commerce.demo import demo_factories
from .company import load_profiles
from .config import Settings
from .connections import ConnectionRegistry, ConnectionService, FixtureSecrets, InspectionWebsites
from .connections.routes import build_router as connection_router
from .connlab.service import LabService
from .db import SqliteEngineStore, Store
from .models import PolicySimulationDraft, PolicySimulationResponse
from .policy_simulation import simulate
from .engine import Engine, api_error
from .identity import OperatorContext, OperatorPermission
from .identity.http import permission_error, require_permission, session_view
from .intake import IntakeService, resolve as resolve_planner
from .intake.decisions import DecisionLog
from .intake.routes import build_router as intake_router
from .limits import RequestLimiter
from .limits.provider import ProviderBudget
from .workers.loop import WorkerLoop
from .websites import EgressPolicy, WebsiteService, website_router
from .websites.mapping_proposal import ProposalError, fetch_json, propose_from_openapi, propose_from_sample
from .agent.wiring import company_agent_router
from .knowledge import KnowledgeService, knowledge_router
from .models import (IntentRequest, ApprovalRequest, PolicyPatch, IntentResponse, IntentList,
                     AnalyticsResponse, MappingProposalRequest, CapabilitiesResponse, PolicyResponse, MetricsResponse, SessionResponse,
                     WorkspaceResponse, WriteControlsResponse, WriteControlsUpdate, OperationReceipt)
from .observability import RequestContext, configure_logging
from .receipts import load_receipt
from .console_chat import console_chat_router

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Investigation stays available when writes are paused: reconcile only reads the provider.
# The kill switch must work while write slots are exhausted, so it never queues behind them.
INVESTIGATION_ROUTES = {("POST", "/v1/intents/{intent_id}/reconcile"), ("PUT", "/v1/controls/writes")}



class ConsoleAssets(StaticFiles):
    """Console assets. The local demo credentials in demo.js are served only in demo mode."""

    def __init__(self, *, demo: bool, **kwargs):
        super().__init__(**kwargs)
        self.demo = demo

    def lookup_path(self, path: str):
        if not self.demo and path == "demo.js":
            return "", None
        return super().lookup_path(path)


class BodySizeLimit:
    """Bound request bodies before JSON parsing, including chunked uploads."""
    def __init__(self, app, max_bytes=16_384):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        response = JSONResponse({"detail": {"code": "body_too_large", "message": "Maximum body size is 16 KiB"}}, 413)
        length = dict(scope.get("headers", [])).get(b"content-length")
        if length:
            try:
                too_large = int(length) > self.max_bytes or int(length) < 0
            except ValueError:
                too_large = True
            if too_large:
                return await response(scope, receive, send)
        chunks, total = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > self.max_bytes:
                return await response(scope, receive, send)
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        delivered = False
        async def buffered_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()
        await self.app(scope, buffered_receive, send)


def create_app(db_path: str | None = None, *, settings: Settings | None = None,
               configure_logs: bool = False) -> FastAPI:
    config = settings or Settings.from_env()
    if db_path is not None:
        config = replace(config, db_path=db_path)
    if not config.demo:
        raise RuntimeError("This reference implementation only supports local demo mode. Production identity and connectors must be implemented before disabling GATEWAY_DEMO.")
    if config.cache_ttl_seconds < 0 or config.approval_ttl_seconds < 0:
        raise ValueError("TTLs cannot be negative")
    mcp_factory = None
    if config.mcp_enabled:
        try:
            from .transports.mcp import create_mcp
        except ModuleNotFoundError as exc:
            raise RuntimeError("MCP requires the optional dependency: pip install -e '.[mcp]'") from exc
        mcp_factory = create_mcp
    profiles = load_profiles(config.company_config)
    store = Store(config.db_path)
    factories = {**demo_factories(store), "http": http_factory, "mapped_http": mapped_http_factory}
    unsupported = sorted({f"{p.tenant_id}:{c.id} ({c.kind})" for p in profiles.values()
                          for c in p.connectors if c.kind not in factories})
    try:
        if unsupported:
            raise RuntimeError("No connector implementation is registered for: " + ", ".join(unsupported)
                               + ". The gateway will not fall back to demo commerce.")
        registry = ConnectorRegistry.from_profiles(profiles.values(), factories)
        connections = ConnectionService(store, secrets=FixtureSecrets.from_file(config.connection_fixture_secrets))
        registry = ConnectionRegistry(registry, connections)
    except ConnectorConfigError as exc:
        store.close()
        raise RuntimeError(f"{exc}. The gateway will not fall back to demo commerce.") from exc
    except Exception:
        store.close()
        raise
    engine_store, worker = SqliteEngineStore(store), None
    if config.database_url:
        # Imported only here: the default SQLite demo needs no PostgreSQL driver.
        from .persistence.engine_store import open_engine_store
        from .persistence.operation_store import PostgresOperationStore
        from .websites.postgres import PostgresWebsiteRepository
        from .workers.commerce import CommerceConnectors
        from .workers.worker import Worker
        from .connections.postgres import PostgresConnectionStore
        try:
            engine_store = open_engine_store(config.database_url, config.migration_database_url,
                                             list(profiles.values()), registry)
            connections.db = PostgresConnectionStore(engine_store.pool)
        except Exception:
            store.close()
            raise
    def tenant_capabilities(tenant_id: str) -> frozenset[str]:
        profile = profiles.get(tenant_id)
        return registry.enabled(tenant_id, profile.available_capabilities() if profile else frozenset())

    engine = Engine(engine_store, config, registry, enabled_capabilities=tenant_capabilities)
    if config.database_url:
        # In PostgreSQL mode only the outbox worker dispatches, so no write is ever sent twice.
        budget = (ProviderBudget(writes_per_minute=config.limit_provider_writes_per_minute)
                  if config.limit_provider_writes_per_minute > 0 else None)
        worker = Worker(PostgresOperationStore(engine_store.pool), CommerceConnectors(registry), engine,
                        lambda: datetime.now(timezone.utc), owner="gateway-" + uuid4().hex[:8], budget=budget)
    try:
        websites = WebsiteService(
            PostgresWebsiteRepository(engine_store.pool) if config.database_url else store,
            policy=EgressPolicy.named(config.website_egress, config.website_fixture_origins, demo=config.demo),
            implemented_kinds=factories)
        connections.websites = InspectionWebsites(websites.lookup)
        knowledge = KnowledgeService(store, engine, websites, policy=websites.policy)
    except Exception:
        store.close()
        raise
    limiter = RequestLimiter(principal_per_minute=config.rate_limit_per_minute,
                             tenant_per_minute=config.limit_tenant_per_minute,
                             max_inflight_writes_per_tenant=config.limit_max_inflight_writes)
    mcp_server = None
    pools = [connections.db] if config.database_url else []
    @asynccontextmanager
    async def lifespan(app):
        if configure_logs:
            configure_logging(config.log_level)
        loop = (WorkerLoop(worker, config.worker_poll_seconds).start()
                if worker is not None and config.worker_poll_seconds > 0 else None)
        try:
            async with AsyncExitStack() as stack:
                if mcp_server is not None:
                    await stack.enter_async_context(mcp_server.session_manager.run())
                yield
        finally:
            if loop is not None:
                loop.stop()
            websites.close()
            for extra in pools:
                extra.close()
            if worker is not None:
                engine_store.pool.close()
            store.close()

    app = FastAPI(lifespan=lifespan, title="Agent Gateway", version="0.1.0", description=(
        "Local reference implementation of a governed business outcome API. "
        "All commerce data, credentials, approvals, and side effects are demo fixtures. "
        + ("The optional local MCP adapter is enabled; production OAuth and A2A are not implemented."
         if config.mcp_enabled else "This is a custom REST API, not an MCP or A2A protocol implementation.")))
    app.state.store = store
    app.state.engine = engine
    app.state.worker = worker
    app.state.settings = config
    app.state.limiter = limiter
    app.state.profiles = profiles
    app.state.registry = registry
    app.state.connections = connections
    app.state.websites = websites
    app.state.knowledge = knowledge
    app.add_middleware(BodySizeLimit)
    app.add_middleware(RequestContext, access_log_enabled=config.log_access)
    bearer = HTTPBearer(auto_error=False)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Never reflect arbitrary payload values in validation responses/logs.
        issues = [{k: v for k, v in e.items() if k not in {"input", "ctx", "url"}} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": {"code": "invalid_request", "errors": issues}})

    def authenticated(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        principal = authenticate_demo(request.headers)
        request.state.principal = principal
        route = request.scope.get("route")
        write = (request.method not in SAFE_METHODS
                 and (request.method, getattr(route, "path", None)) not in INVESTIGATION_ROUTES)
        limiter.check(principal, write=write)
        if not write:
            yield principal
            return
        with limiter.write_slot(principal):
            yield principal

    def agent(actor: Annotated[Principal, Depends(authenticated)]):
        if actor.role != "agent":
            raise api_error(403, "agent_required", "This route requires an agent credential")
        return actor

    def operator(actor: Annotated[Principal, Depends(authenticated)]):
        if actor.role != "operator":
            raise api_error(403, "operator_required", "This route requires a business operator credential")
        return actor

    viewer = require_permission(OperatorPermission.VIEWER, operator)
    app.include_router(console_chat_router(app, viewer))
    reviewer = require_permission(OperatorPermission.REVIEWER, operator)
    policy_editor = require_permission(OperatorPermission.POLICY_EDITOR, operator)
    app.include_router(website_router(websites, viewer))

    def reader(actor: Annotated[Principal, Depends(authenticated)]):
        if actor.role == "operator" and OperatorPermission.VIEWER not in actor.permissions:
            raise permission_error(OperatorPermission.VIEWER)
        return actor

    @app.get("/healthz", tags=["Health"])
    def health():
        return {"status": "ok", "mode": "local_demo", "version": "0.1.0"}

    def enabled_capabilities(actor: Principal) -> frozenset[str]:
        return tenant_capabilities(actor.tenant_id)

    @app.get("/v1/capabilities", response_model=CapabilitiesResponse, tags=["Discovery"])
    def capabilities(actor: Annotated[Principal, Depends(reader)]):
        result = engine.capabilities(actor)
        enabled = enabled_capabilities(actor)
        result["capabilities"] = [c for c in result["capabilities"] if c["id"] in enabled]
        return result

    @app.get("/v1/session", response_model=SessionResponse, tags=["Operator console"])
    def session(actor: Annotated[Principal, Depends(operator)]):
        return session_view(OperatorContext(actor.tenant_id, actor.principal_id, actor.permissions))

    @app.get("/v1/workspace", response_model=WorkspaceResponse, tags=["Operator console"])
    def workspace(actor: Annotated[Principal, Depends(viewer)]):
        profile = profiles.get(actor.tenant_id)
        if profile is None:
            raise api_error(404, "workspace_not_configured", "No company profile is configured for this tenant")
        return profile.workspace(engine.policy(actor)["version"])

    @app.post("/v1/intents", response_model=IntentResponse, tags=["Agent intents"])
    def create_intent(request: Request, body: IntentRequest, actor: Annotated[Principal, Depends(agent)],
                      idempotency_key: Annotated[str, Header(min_length=1, max_length=128)]):
        if len(request.headers.getlist("idempotency-key")) != 1:
            raise api_error(422, "invalid_idempotency_key", "Supply exactly one Idempotency-Key header")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", idempotency_key):
            raise api_error(422, "invalid_idempotency_key", "Use 1–128 letters, digits, dots, colons, underscores, or hyphens")
        return engine.create(actor, body, idempotency_key, enabled_capabilities(actor))

    @app.get("/v1/intents", response_model=IntentList, tags=["Operator console"])
    def list_intents(actor: Annotated[Principal, Depends(viewer)]):
        return engine.list(actor)

    @app.get("/v1/intents/{intent_id}", response_model=IntentResponse, tags=["Agent intents"])
    def get_intent(intent_id: str, actor: Annotated[Principal, Depends(reader)]):
        return engine.get(actor, intent_id)

    @app.get("/v1/intents/{intent_id}/receipt", response_model=OperationReceipt, tags=["Operator console"])
    def intent_receipt(intent_id: str, actor: Annotated[Principal, Depends(viewer)]):
        return load_receipt(engine, actor, intent_id, profiles[actor.tenant_id])

    @app.post("/v1/intents/{intent_id}/approval", response_model=IntentResponse, tags=["Operator console"])
    def approval(intent_id: str, body: ApprovalRequest, actor: Annotated[Principal, Depends(reviewer)]):
        intent = engine.get(actor, intent_id)
        if (body.decision == "approve" and intent["status"] == "pending_approval"
                and intent["capability"] not in enabled_capabilities(actor)):
            raise api_error(403, "capability_not_enabled", "This capability is not enabled for the company")
        return engine.approve(actor, intent_id, body)

    @app.post("/v1/intents/{intent_id}/reconcile", response_model=IntentResponse, tags=["Operator console"])
    def reconcile(intent_id: str, actor: Annotated[Principal, Depends(reviewer)]):
        return engine.reconcile(actor, intent_id)

    @app.get("/v1/metrics", response_model=MetricsResponse, tags=["Operator console"])
    def metrics(actor: Annotated[Principal, Depends(viewer)]):
        return engine.metrics(actor)

    @app.get("/v1/analytics", response_model=AnalyticsResponse, tags=["Operator console"])
    def analytics(actor: Annotated[Principal, Depends(viewer)],
                  days: Annotated[int, Query(ge=1, le=90, description="Window ending now, in days")] = 30):
        return engine.analytics(actor, days)

    @app.post("/v1/integrations/mapping-proposals", tags=["Website onboarding"])
    def mapping_proposal(body: MappingProposalRequest, actor: Annotated[Principal, Depends(viewer)]) -> dict:
        """Draft a read-only mapped_http connector for review. Nothing is bound, published or stored."""
        try:
            document = body.document
            if document is None:
                if not body.url:
                    raise ProposalError("document_required", "Supply the document or a URL to fetch it from")
                document = fetch_json(body.url, websites.policy)
            if body.kind == "sample":
                if not body.url:
                    raise ProposalError("url_required", "A sample needs the URL it was read from")
                return propose_from_sample(document, url=body.url, provider=body.provider, tenant_id=actor.tenant_id)
            return propose_from_openapi(document, provider=body.provider, tenant_id=actor.tenant_id,
                                        base_url=body.base_url)
        except ProposalError as exc:
            raise api_error(422, exc.code, str(exc)) from None

    @app.get("/v1/policies", response_model=PolicyResponse, tags=["Operator console"])
    def policies(actor: Annotated[Principal, Depends(viewer)]):
        return engine.policy(actor)

    @app.post("/v1/policies/simulate", response_model=PolicySimulationResponse, tags=["Operator console"])
    def simulate_policy(body: PolicySimulationDraft, actor: Annotated[Principal, Depends(viewer)]):
        try:
            return simulate(engine_store, actor.tenant_id, body.model_dump())
        except ValueError as exc:
            raise api_error(409, "simulation_unavailable", str(exc)) from None

    @app.patch("/v1/policies", response_model=PolicyResponse, tags=["Operator console"])
    def update_policy(body: PolicyPatch, actor: Annotated[Principal, Depends(policy_editor)]):
        return engine.patch_policy(actor, body)

    @app.get("/v1/controls/writes", response_model=WriteControlsResponse, tags=["Operator console"])
    def write_controls(actor: Annotated[Principal, Depends(viewer)]):
        return engine.write_controls(actor)

    @app.put("/v1/controls/writes", response_model=WriteControlsResponse, tags=["Operator console"])
    def set_write_controls(body: WriteControlsUpdate, actor: Annotated[Principal, Depends(policy_editor)]):
        """Switch external writes off or on for the caller's business. Reads and reconciliation keep working."""
        return engine.set_write_controls(actor, body)

    if config.database_url:
        from .agent.postgres import PostgresAgentStore
        from .intake.decisions import PostgresDecisionLog
        agent_store, decisions = PostgresAgentStore(engine_store.pool), PostgresDecisionLog(engine_store.pool)
        pools.append(agent_store)
    else:
        agent_store, decisions = None, DecisionLog(store)
    app.state.intake = IntakeService(*resolve_planner(), decisions)
    app.include_router(company_agent_router(app, store, engine, registry, tenant_capabilities, agent,
                                            planner=app.state.intake.runtime_planner(), agent_store=agent_store))
    lab = LabService(connections, engine, registry, DEMO_PRINCIPALS, tenant_capabilities)
    app.include_router(connection_router(connections, lab, operator=operator, viewer=viewer))
    app.include_router(knowledge_router(knowledge, operator, reader))
    app.include_router(intake_router(app.state.intake, viewer))

    static = Path(__file__).parent / "static"
    static.mkdir(exist_ok=True)
    app.mount("/static", ConsoleAssets(directory=static, demo=config.demo), name="static")

    @app.get("/", include_in_schema=False)
    def console():
        path = static / "index.html"
        if path.exists():
            return FileResponse(path)
        return JSONResponse({"name": "Agent Gateway", "docs": "/docs", "message": "Console assets are not installed"})

    if mcp_factory is not None:
        mcp_server, mcp_app = mcp_factory(app)
        app.mount("/mcp", mcp_app, name="mcp")

    return app



@cache
def _default_app() -> FastAPI:
    return create_app(configure_logs=True)


def __getattr__(name: str):
    # `gateway.app:app` is built on first access, so importing this module opens no database.
    if name == "app":
        return _default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
