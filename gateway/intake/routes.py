"""Operator-only planner status and decision records. No agent-facing planning route: the runtime (bot 14) calls
the planner in-process through ``app.state.intake.planner_for(actor)``."""
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from gateway.auth import Principal
from gateway.agent.contract import CONTRACT_VERSION
from gateway.knowledge.schemas import SCHEMA_VERSION as KNOWLEDGE_SCHEMA_VERSION

from gateway.intake.contracts import PROPOSAL_CONTRACT
from gateway.intake.decisions import LIST_LIMIT
from gateway.intake.planner import IntakeService

EvidenceClass = Literal["deterministic_fixture", "recorded_fixture", "model"]


class PlannerStatusView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str
    state: Literal["ready", "missing_config", "disabled", "invalid_mode"]
    evidence_class: EvidenceClass | None
    missing_settings: list[str]
    model: str | None
    planner_id: str
    planner_version: str
    planner_contract: str
    knowledge_contract: str
    record_contract: str


class DecisionView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    principal_id: str
    revision: int
    input_digest: str
    outcome_kind: Literal["structured", "natural_language"]
    decision: Literal["plan", "needs_input", "unsupported", "unavailable"]
    code: str | None
    capabilities: list[str]
    step_kinds: list[Literal["read", "evaluate", "write"]]
    notices: list[str]
    citations: list[str]
    planner_id: str
    planner_version: str
    evidence_class: EvidenceClass
    model_calls: int
    known_cost_micros: int | None
    latency_ms: float
    created_at: str


class DecisionList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[DecisionView]


def build_router(intake: IntakeService, viewer: Callable) -> APIRouter:
    router = APIRouter(prefix="/v1/intake", tags=["intake"])

    @router.get("/planner", response_model=PlannerStatusView)
    def planner_status(actor: Annotated[Principal, Depends(viewer)]):
        """Which planner is selected and whether it can run. Names missing settings, never their values."""
        status, ref = intake.status, intake.planner.ref
        return PlannerStatusView(mode=status.mode, state=status.state, evidence_class=status.evidence_class,
                                 missing_settings=list(status.missing), model=status.model, planner_id=ref.id,
                                 planner_version=ref.version, planner_contract=CONTRACT_VERSION,
                                 knowledge_contract=KNOWLEDGE_SCHEMA_VERSION, record_contract=PROPOSAL_CONTRACT)

    @router.get("/decisions", response_model=DecisionList)
    def decisions(actor: Annotated[Principal, Depends(viewer)],
                  limit: Annotated[int, Query(ge=1, le=LIST_LIMIT)] = 50):
        """This tenant's recent planner decisions: codes, capabilities and usage. Never outcome text or prose."""
        return DecisionList(decisions=[DecisionView(**row) for row in intake.decisions(actor, limit)])

    return router
