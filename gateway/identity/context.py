"""Authenticated contexts handed to the service. Agent and operator authority never mix."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import ClassVar

from .errors import IdentityError


class OperatorPermission(StrEnum):
    VIEWER = "viewer"
    REVIEWER = "reviewer"
    POLICY_EDITOR = "policy_editor"
    CONNECTOR_ADMIN = "connector_admin"
    KNOWLEDGE_PUBLISHER = "knowledge_publisher"
    POLICY_PUBLISHER = "policy_publisher"
    LAB_READER = "lab_reader"
    LAB_PREVIEWER = "lab_previewer"
    LAB_EXECUTOR = "lab_executor"
    TRACE_EXPORTER = "trace_exporter"
    CAPABILITY_ADMIN = "capability_admin"
    OPTIMIZATION_REVIEWER = "optimization_reviewer"


@dataclass(frozen=True)
class AgentContext:
    """An agent client acting for one customer under one stored grant.

    ``scopes`` is the intersection of the token's scopes and the grant's scopes at
    authentication time; callers still recheck the stored grant before protected work.
    """
    role: ClassVar[str] = "agent"
    tenant_id: str
    client_id: str
    customer_id: str
    grant_id: str
    scopes: frozenset[str]
    expires_at: datetime | None = None
    permissions: frozenset[OperatorPermission] = field(default=frozenset(), init=False)

    @property
    def principal_id(self) -> str:
        return self.client_id


@dataclass(frozen=True)
class OperatorContext:
    """A business operator. Operators never carry a customer delegation or agent scopes."""
    role: ClassVar[str] = "operator"
    tenant_id: str
    operator_id: str
    permissions: frozenset[OperatorPermission]
    expires_at: datetime | None = None
    customer_id: None = field(default=None, init=False)
    grant_id: None = field(default=None, init=False)
    client_id: None = field(default=None, init=False)
    scopes: frozenset[str] = field(default=frozenset(), init=False)

    @property
    def principal_id(self) -> str:
        return self.operator_id

    def require(self, permission: OperatorPermission) -> "OperatorContext":
        if permission not in self.permissions:
            raise IdentityError(403, "permission_required", f"This action requires the {permission.value} permission")
        return self
