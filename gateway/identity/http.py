"""FastAPI bindings for operator permissions, layered on the app's own operator dependency."""
from typing import Annotated, Any, Callable

from fastapi import Depends, HTTPException

from .context import OperatorContext, OperatorPermission


def permission_error(permission: OperatorPermission) -> HTTPException:
    return HTTPException(403, detail={"code": "permission_required",
                                      "message": f"This action requires the {permission.value} permission",
                                      "permission": permission.value})


def require_permission(permission: OperatorPermission,
                       operator: Callable[..., Any]) -> Callable[..., OperatorContext]:
    """Route dependency requiring ``permission``.

    ``operator`` is the app's dependency that authenticates an operator (and holds the tenant write
    slot), so authentication, rate limiting and the operator check run exactly as before.
    """
    def dependency(actor: Annotated[Any, Depends(operator)]) -> OperatorContext:
        if permission not in getattr(actor, "permissions", frozenset()):
            raise permission_error(permission)
        return actor

    return dependency


def session_view(context: OperatorContext) -> dict[str, Any]:
    """The only operator session fields the console receives."""
    return {"tenant_id": context.tenant_id, "operator_id": context.operator_id,
            "permissions": sorted(permission.value for permission in context.permissions),
            "expires_at": context.expires_at.isoformat() if context.expires_at else None}
