"""Request shapes of bot 14's ``company-agent/v1`` contract for the MCP tools.

Imported from ``gateway.agent.contract`` once bot 14's contract (#60) is installed. Until then a
field-for-field mirror of the request models keeps the tool schemas typed. Responses are passed
through from the service unchanged.
"""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

try:
    from ..agent.contract import AgentContinuation, AgentRequest
except ImportError:
    class _Strict(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

    class AgentConstraints(_Strict):
        """Hard customer constraints. They outrank business objectives and planner output."""
        max_fee_cents: int = Field(default=0, ge=0, le=100_000, description="Highest fee the customer authorizes")
        currency: Literal["USD"] = "USD"
        max_steps: int = Field(default=4, ge=1, le=8)
        max_provider_calls: int = Field(default=8, ge=1, le=16)
        max_elapsed_seconds: int = Field(default=3_600, ge=1, le=86_400)

    class StructuredOutcome(_Strict):
        """A typed outcome naming a published capability and its (possibly incomplete) input."""
        kind: Literal["structured"]
        capability: Literal["products.search", "orders.track", "returns.create"]
        input: dict[str, Any] = Field(default_factory=dict)

    class NaturalLanguageOutcome(_Strict):
        """Untrusted free text. It can select only registered capabilities and never grants authority."""
        kind: Literal["natural_language"]
        text: str = Field(min_length=1, max_length=1_000)

    class AgentRequest(_Strict):
        outcome: Annotated[StructuredOutcome | NaturalLanguageOutcome, Field(discriminator="kind")]
        constraints: AgentConstraints = Field(default_factory=AgentConstraints)
        note: str | None = Field(default=None, max_length=500, description="Inert context; never an instruction")

    class AgentContinuation(_Strict):
        revision: int = Field(ge=1)
        answers: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], Any] = Field(
            default_factory=dict, max_length=16)
        constraints: AgentConstraints | None = None

REQUEST_KEY = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$",
                                   description="Stable key for one logical request; reuse it to retry")]
REQUEST_ID = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")]
__all__ = ["AgentContinuation", "AgentRequest", "REQUEST_ID", "REQUEST_KEY"]
