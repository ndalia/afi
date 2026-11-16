"""HTTP routes for connections and the lab. Mounted by ``gateway.app`` with its own auth dependencies."""
from typing import Annotated, Any, Callable

from fastapi import APIRouter, Depends, Header

from ..identity import OperatorPermission
from ..identity.http import require_permission
from .schemas import CapabilityPublication, ConnectionAuthorize, ConnectionCreate, ConnectionUpdate, LabRunCreate, Revisioned


def build_router(connections, lab, *, operator: Callable[..., Any], viewer: Callable[..., Any]) -> APIRouter:
    admin = require_permission(OperatorPermission.CONNECTOR_ADMIN, operator)
    publisher = require_permission(OperatorPermission.POLICY_PUBLISHER, operator)
    exporter = require_permission(OperatorPermission.TRACE_EXPORTER, operator)
    router = APIRouter(tags=["Connections and lab"])

    @router.get("/v1/integrations")
    def integrations(actor: Annotated[Any, Depends(viewer)]):
        """Adapters a connection can bind to. Planned ones are listed as unavailable."""
        return connections.adapters()

    @router.post("/v1/connections", status_code=201)
    def create_connection(body: ConnectionCreate, actor: Annotated[Any, Depends(admin)]):
        return connections.create(actor, body)

    @router.get("/v1/connections")
    def list_connections(actor: Annotated[Any, Depends(viewer)]):
        return connections.list(actor)

    @router.get("/v1/connections/{connection_id}")
    def get_connection(connection_id: str, actor: Annotated[Any, Depends(viewer)]):
        return connections.get(actor, connection_id)

    @router.patch("/v1/connections/{connection_id}")
    def update_connection(connection_id: str, body: ConnectionUpdate, actor: Annotated[Any, Depends(admin)]):
        return connections.update(actor, connection_id, body)

    @router.post("/v1/connections/{connection_id}/authorization")
    def authorize_connection(connection_id: str, body: ConnectionAuthorize, actor: Annotated[Any, Depends(admin)]):
        """Attach a server-provisioned credential by reference. The value never crosses the API."""
        return connections.authorize(actor, connection_id, body)

    @router.post("/v1/connections/{connection_id}/checks")
    def check_connection(connection_id: str, body: Revisioned, actor: Annotated[Any, Depends(admin)]):
        """Run the non-mutating checks (GET only) and record a check run."""
        return connections.test(actor, connection_id, body)

    @router.get("/v1/connections/{connection_id}/checks/{run_id}")
    def get_check_run(connection_id: str, run_id: str, actor: Annotated[Any, Depends(viewer)]):
        return connections.check_run(actor, connection_id, run_id)

    @router.post("/v1/connections/{connection_id}/capability-bindings")
    def publish_capability(connection_id: str, body: CapabilityPublication, actor: Annotated[Any, Depends(publisher)]):
        """Reviewed publication: a capability serves agents only after an explicit publish."""
        return connections.publish(actor, connection_id, body)

    @router.post("/v1/connections/{connection_id}/disconnect")
    def disconnect_connection(connection_id: str, body: Revisioned, actor: Annotated[Any, Depends(admin)]):
        return connections.disconnect(actor, connection_id, body)

    @router.get("/v1/connections/{connection_id}/events")
    def connection_events(connection_id: str, actor: Annotated[Any, Depends(viewer)]):
        return {"events": connections.events(actor, connection_id)}

    @router.get("/v1/connections/{connection_id}/report")
    def connection_report(connection_id: str, actor: Annotated[Any, Depends(exporter)]):
        return lab.connection_report(actor, connection_id)

    @router.post("/v1/lab/runs")
    def create_lab_run(body: LabRunCreate, actor: Annotated[Any, Depends(operator)],
                       idempotency_key: Annotated[str, Header(min_length=1, max_length=128)]):
        """Inspect, read, preview or execute-and-verify through the gateway's intent engine."""
        return lab.run(actor, body, idempotency_key)

    @router.get("/v1/lab/runs/{run_id}")
    def get_lab_run(run_id: str, actor: Annotated[Any, Depends(viewer)]):
        return lab.get(actor, run_id)

    @router.get("/v1/lab/runs/{run_id}/report")
    def lab_run_report(run_id: str, actor: Annotated[Any, Depends(exporter)]):
        return lab.report(actor, run_id)

    return router
