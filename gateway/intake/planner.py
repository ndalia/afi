"""Planner selection and the runtime-facing service.

The runtime (bot 14) uses ``app.state.intake.planner_for(actor)``, which implements bot 14's ``Planner``
protocol (``gateway/intake/company_agent.py``). Internally a ``CorePlanner`` returns an ``intake-proposal/v1``
record that never raises; the adapter maps its failures to ``PlannerUnavailable(code)``. The default is the
deterministic planner. ``GATEWAY_PLANNER=model`` selects the optional model adapter; if its settings are
incomplete the status is ``missing_config`` and every call raises ``PlannerUnavailable("planner_not_configured")``.
"""
import os
import time
from dataclasses import dataclass
from typing import Protocol

from gateway.intake.company_agent import CompanyAgentPlanner
from gateway.intake.contracts import (PermittedCapability, PlannerInput, PlannerProposal, Provenance, Usage)
from gateway.intake.deterministic import DeterministicPlanner
from gateway.intake.model import ModelPlanner, ModelSettings, OpenAICompatibleProvider
from gateway.intake.validation import failure
from gateway.models import INPUT_MODELS, REQUIRED_FIELDS

MODES = ("deterministic", "model", "disabled")


class CorePlanner(Protocol):
    planner_id: str

    def plan(self, planner_input: PlannerInput) -> PlannerProposal: ...


@dataclass
class UnavailablePlanner:
    """A configured-but-unusable planner. It states why and never substitutes a different planner."""

    code: str
    message: str
    missing: tuple[str, ...] = ()
    planner_id: str = "model"
    provenance: Provenance = Provenance(planner_id="model", planner_version="unavailable", evidence_class="model")

    def plan(self, planner_input: PlannerInput) -> PlannerProposal:
        return failure(planner_input, self.provenance, Usage(), "planner_unavailable", self.code, self.message,
                       [f"missing: {m}" for m in self.missing])


@dataclass(frozen=True)
class PlannerStatus:
    mode: str
    state: str  # ready | missing_config | disabled | invalid_mode
    evidence_class: str | None
    missing: tuple[str, ...] = ()
    model: str | None = None


def resolve(env: dict | None = None) -> tuple[CorePlanner, PlannerStatus]:
    env = os.environ if env is None else env
    mode = (env.get("GATEWAY_PLANNER") or "deterministic").strip().lower()
    if mode == "deterministic":
        return DeterministicPlanner(), PlannerStatus(mode, "ready", "deterministic_fixture")
    if mode == "disabled":
        return (UnavailablePlanner("planner_disabled", "Natural-language planning is disabled; submit a structured request"),
                PlannerStatus(mode, "disabled", None))
    if mode == "model":
        settings = ModelSettings.from_env(env)
        missing = tuple(settings.missing())
        if missing:
            return (UnavailablePlanner("planner_not_configured", "The model planner is selected but not configured", missing),
                    PlannerStatus(mode, "missing_config", "model", missing))
        return ModelPlanner(OpenAICompatibleProvider(settings)), PlannerStatus(mode, "ready", "model", (), settings.model)
    return (UnavailablePlanner("planner_not_configured", "GATEWAY_PLANNER has an unknown value", ("GATEWAY_PLANNER",)),
            PlannerStatus(mode, "invalid_mode", None, ("GATEWAY_PLANNER",)))


def permitted_capabilities(discovery: dict | list[dict], enabled: set[str] | None = None) -> list[PermittedCapability]:
    """``PlannerInput.permitted`` from ``engine.capabilities(actor)``, which already applies the caller's scopes.

    ``enabled`` optionally narrows it further (for example to a company's enabled set). The runtime still owns
    authorization; this only limits what the planner may consider.
    """
    entries = discovery["capabilities"] if isinstance(discovery, dict) else discovery
    result = []
    for cap in entries:
        if enabled is not None and cap["id"] not in enabled:
            continue
        model = INPUT_MODELS.get(cap["id"])
        schema = cap.get("input_schema") or (model.model_json_schema() if model else {"type": "object", "properties": {}})
        required = cap.get("required_fields") or schema.get("required") or REQUIRED_FIELDS.get(cap["id"], [])
        result.append(PermittedCapability(
            id=cap["id"], version=str(cap.get("version", "1")), title=str(cap.get("title", cap["id"]))[:120],
            description=str(cap.get("description", ""))[:500], input_schema=schema, required_fields=list(required),
            read_only=bool(cap.get("read_only", False)), requires_approval=bool(cap.get("requires_approval", False))))
    return result


def safe_plan(planner: CorePlanner, planner_input: PlannerInput) -> PlannerProposal:
    """Run a planner and convert any unexpected exception into ``planner_invalid``, never into a plan."""
    started = time.perf_counter()
    try:
        return planner.plan(planner_input)
    except Exception:  # noqa: BLE001 - the planner boundary must not raise into the runtime
        provenance = Provenance(planner_id="model" if planner.planner_id == "model" else "deterministic",
                                planner_version="error", evidence_class="model" if planner.planner_id == "model"
                                else "deterministic_fixture")
        usage = Usage(latency_ms=round((time.perf_counter() - started) * 1000, 3), known_cost_micros=None)
        return failure(planner_input, provenance, usage, "planner_invalid", "validation_failed",
                       "The planner failed and produced no plan")


class IntakeService:
    """``app.state.intake``: the selected planner, its status, and tenant-scoped decision records."""

    def __init__(self, core: CorePlanner, status: PlannerStatus, log=None):
        self.core, self.status, self.log = core, status, log
        self.planner = CompanyAgentPlanner(core)

    def planner_for(self, actor) -> CompanyAgentPlanner:
        """Bot 14's ``Planner`` bound to the authenticated caller, so its decisions are recorded for that tenant."""
        return self.planner.bind(self.log, actor)

    def runtime_planner(self) -> CompanyAgentPlanner:
        """Bot 14's runtime default. Decisions are recorded for the request's server-derived authority."""
        return CompanyAgentPlanner(self.core, log=self.log, ref=self.planner.ref)

    def decisions(self, actor, limit: int = 50) -> list[dict]:
        return self.log.list(actor, limit) if self.log is not None else []
