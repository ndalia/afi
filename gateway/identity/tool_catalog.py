"""Filters a transport's tool catalog to what the authenticated context may see.

Customer-agent tools require a delegated scope; operator tools require an operator permission.
No tool carries both, so an agent token never lists an operator power and an operator never lists
customer-delegated tools.
"""
from dataclasses import dataclass
from typing import Iterable

from .context import AgentContext, OperatorContext, OperatorPermission


@dataclass(frozen=True)
class ToolSpec:
    name: str
    required_scope: str | None = None
    required_permission: OperatorPermission | None = None

    def __post_init__(self) -> None:
        if (self.required_scope is None) == (self.required_permission is None):
            raise ValueError(f"Tool {self.name!r} must require exactly one agent scope or operator permission")


def visible_tools(context: AgentContext | OperatorContext, tools: Iterable[ToolSpec]) -> tuple[ToolSpec, ...]:
    if isinstance(context, AgentContext):
        return tuple(tool for tool in tools
                     if tool.required_permission is None and tool.required_scope in context.scopes)
    if isinstance(context, OperatorContext):
        return tuple(tool for tool in tools
                     if tool.required_scope is None and tool.required_permission in context.permissions)
    raise TypeError("Unknown identity context")
