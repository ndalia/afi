"""Request models for connections and the lab. Tenant and actor always come from the credential."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RESOURCE_ID = r"^[A-Za-z0-9_.-]{1,64}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TestResources(_Strict):
    customer_id: str = Field(pattern=RESOURCE_ID, description="Fixture customer the lab acts for")
    order_id: str = Field(pattern=RESOURCE_ID, description="An order owned by customer_id (sample read)")
    denied_customer_id: str = Field(pattern=RESOURCE_ID, description="A different customer who must be denied")

    @field_validator("denied_customer_id")
    @classmethod
    def distinct(cls, value, info):
        if value == info.data.get("customer_id"):
            raise ValueError("denied_customer_id must differ from customer_id")
        return value


class ConnectionCreate(_Strict):
    website_id: str = Field(min_length=1, max_length=80)
    adapter: str = Field(default="http", max_length=40)
    adapter_version: str = Field(default="1", max_length=20)
    environment: Literal["fixture", "sandbox", "live"]
    provider: str = Field(min_length=1, max_length=80, description="Human label for the provider")
    base_url: str = Field(min_length=1, max_length=300)
    timeout_ms: int = Field(default=5000, ge=100, le=30_000)
    expected_account_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,128}$")
    source: Literal["operator_declared", "discovery_proposal"] = "operator_declared"
    test_resources: TestResources


class Revisioned(_Strict):
    expected_revision: int = Field(ge=1)


class ConnectionAuthorize(Revisioned):
    secret_ref: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$",
                            description="Name of a credential the server provisioned for this tenant")


class ConnectionUpdate(Revisioned):
    base_url: str | None = Field(default=None, min_length=1, max_length=300)
    timeout_ms: int | None = Field(default=None, ge=100, le=30_000)
    idempotent_writes: bool | None = Field(default=None, description="Operator-declared provider guarantee")
    lookup_by_operation: bool | None = Field(default=None, description="Operator-declared provider guarantee")


class CapabilityPublication(Revisioned):
    capability: str = Field(min_length=1, max_length=80)
    action: Literal["publish", "unpublish"]


class LabRunCreate(_Strict):
    connection_id: str = Field(min_length=1, max_length=80)
    mode: Literal["inspect", "read", "preview", "execute"]
    capability: str | None = Field(default=None, max_length=80)
    preset: str | None = Field(default=None, max_length=40)
    input: dict[str, Any] = Field(default_factory=dict)
    preview_run_id: str | None = Field(default=None, max_length=80)
    plan_hash: str | None = Field(default=None, min_length=64, max_length=64, pattern=r"^[a-f0-9]+$")
