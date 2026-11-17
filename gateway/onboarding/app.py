"""A standalone operator page for the onboarding prototype. It is not mounted in the gateway app."""
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from ..company import IDENTIFIER
from .check import CheckRefused, check_input, run_check
from .spec import SpecError, propose

PAGE = Path(__file__).with_name("page.html")
EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "examples" / "openapi"
EXAMPLES = {"fake-provider": "Fake provider (local)", "acme-outfitters": "Acme Outfitters (sample)"}


class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: str | dict[str, Any] = Field(description="The OpenAPI document, as text or JSON")
    tenant_id: str | None = Field(default=None, pattern=IDENTIFIER)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: dict[str, Any]
    customer_id: str = Field(default="cus_alice", min_length=1, max_length=120)
    other_customer_id: str = Field(default="cus_bob", min_length=1, max_length=120)
    order_id: str = Field(default="ord_1001", min_length=1, max_length=120)
    operation_key: str | None = Field(default=None, max_length=200)
    confirm_bindings: bool = False
    confirm_lookup_by_operation: bool = False


def create_onboarding_app(*, demo: dict[str, str] | None = None) -> FastAPI:
    """``demo`` carries the local fake provider's credential_ref and seeded operation key, for prefills."""
    app = FastAPI(title="Company onboarding prototype", docs_url="/docs")
    demo = dict(demo or {})

    @app.get("/", include_in_schema=False)
    def page():
        return HTMLResponse(PAGE.read_text())

    @app.get("/api/config")
    def config():
        return {"demo": demo, "examples": [{"id": k, "title": v} for k, v in EXAMPLES.items()]}

    @app.get("/api/examples/{example_id}")
    def example(example_id: str):
        if example_id not in EXAMPLES:
            raise HTTPException(404, "Unknown example")
        return json.loads((EXAMPLES_DIR / f"{example_id}.json").read_text())

    @app.post("/api/proposals")
    def proposal(body: ProposalRequest):
        try:
            return propose(body.spec, tenant_id=body.tenant_id, display_name=body.display_name).as_dict()
        except SpecError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/checks")
    def check(body: CheckRequest):
        try:
            return run_check(check_input(body.model_dump())).as_dict()
        except CheckRefused as exc:
            raise HTTPException(409, str(exc)) from exc

    return app
