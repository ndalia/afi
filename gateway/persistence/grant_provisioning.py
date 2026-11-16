"""Explicit demo-grant provisioning for PostgreSQL (owner decision D-2).

A sandbox demo company gets its demo customers' delegation grants only when an operator runs
`scripts/provision_demo_grants.py`. Nothing is seeded for it at startup (startup seeds mock tenants
only, see `engine_store.demo_grants`). Runs with the migration/owner role, like `admin.py`.
"""
from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb

from gateway.identity.demo import DEMO_GRANTS

PROVISIONABLE_ENVIRONMENTS = frozenset({"mock", "sandbox"})
DEMO_LABEL = "demo"
EVENT_TYPE = "demo_grants.provisioned"


class ProvisioningRefused(ValueError):
    """The tenant may not receive demo grants, or is not ready for them. The message is safe to print."""


@dataclass(frozen=True)
class ProvisioningResult:
    tenant_id: str
    environment: str
    created: tuple[str, ...]
    already_present: tuple[str, ...]
    audit_event_id: int
    ran_at: str
    actor: str

    def summary(self) -> dict:
        return {"tenant_id": self.tenant_id, "environment": self.environment, "label": DEMO_LABEL,
                "created": list(self.created), "already_present": list(self.already_present),
                "audit_event_id": self.audit_event_id, "actor": self.actor, "ran_at": self.ran_at}


def demo_grants_for(tenant_id: str):
    return [grant for grant in DEMO_GRANTS if grant.tenant_id == tenant_id]


def provision_demo_grants(owner_dsn: str, profile, *, actor: str) -> ProvisioningResult:
    """Create the labelled demo grants for ``profile``'s demo customers and record one audit event.

    Idempotent: an active demo grant that already exists is left alone and reported under
    ``already_present``. A revoked demo grant, or another active grant for the same agent and customer,
    refuses the whole run, since the demo agent key would still be denied. Concurrent runs serialize on
    the tenant row.
    """
    if profile.environment not in PROVISIONABLE_ENVIRONMENTS:
        raise ProvisioningRefused(f"tenant {profile.tenant_id!r} is a {profile.environment} company; demo grants "
                                  "are only provisioned for mock or sandbox companies")
    grants = demo_grants_for(profile.tenant_id)
    if not grants:
        raise ProvisioningRefused(f"no demo customers are defined for tenant {profile.tenant_id!r}")
    if not actor.strip():
        raise ProvisioningRefused("an actor is required for the audit event")
    with psycopg.connect(owner_dsn) as conn:
        if conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (profile.tenant_id,)).fetchone() is None:
            raise ProvisioningRefused(f"tenant {profile.tenant_id!r} is not in the ledger; start the gateway once "
                                      "with GATEWAY_MIGRATION_DATABASE_URL to provision it")
        created = []
        for grant in grants:
            row = conn.execute(
                "INSERT INTO grants (tenant_id, id, client_id, customer_id, scopes, allowed_resources, consented_at, "
                "expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                (grant.tenant_id, grant.id, grant.client_id, grant.customer_id, sorted(grant.scopes),
                 None if grant.allowed_resources is None else sorted(grant.allowed_resources),
                 grant.consented_at, grant.expires_at)).fetchone()
            if row:
                created.append(row[0])
            elif conn.execute("SELECT 1 FROM grants WHERE tenant_id = %s AND id = %s AND client_id = %s "
                              "AND customer_id = %s AND revoked_at IS NULL",
                              (grant.tenant_id, grant.id, grant.client_id, grant.customer_id)).fetchone() is None:
                raise ProvisioningRefused(
                    f"demo grant {grant.id!r} could not be provisioned: it was revoked, or another active grant "
                    f"covers {grant.client_id!r} and {grant.customer_id!r}; nothing was written")
        present = tuple(g.id for g in grants if g.id not in created)
        audit_id, ran_at = conn.execute(
            "INSERT INTO provisioning_events (tenant_id, type, actor, data) VALUES (%s, %s, %s, %s) "
            "RETURNING id, created_at",
            (profile.tenant_id, EVENT_TYPE, actor,
             Jsonb({"environment": profile.environment, "label": DEMO_LABEL, "created": created,
                    "already_present": list(present),
                    "customers": [{"grant_id": g.id, "client_id": g.client_id, "customer_id": g.customer_id}
                                  for g in grants]}))).fetchone()
    return ProvisioningResult(profile.tenant_id, profile.environment, tuple(created), present, audit_id,
                              ran_at.isoformat(), actor)
