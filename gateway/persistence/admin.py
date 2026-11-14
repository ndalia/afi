"""Privileged provisioning, run with the migration/owner role, never the application role."""
import psycopg
from psycopg.types.json import Jsonb


def provision_tenant(dsn: str, tenant_id: str, name: str, *, policy: dict, published_by: str) -> None:
    with psycopg.connect(dsn) as conn:
        conn.execute("INSERT INTO tenants (id, name, policy_version) VALUES (%s, %s, 1)", (tenant_id, name))
        conn.execute("INSERT INTO policy_versions (tenant_id, version, document, published_by) VALUES (%s, 1, %s, %s)",
                     (tenant_id, Jsonb(policy), published_by))


def register_version(dsn: str, kind: str, ref: str, digest: str) -> None:
    """Register an immutable workflow or connector version that plans and operations may pin."""
    table = {"workflow": "workflow_versions", "connector": "connector_versions"}[kind]
    with psycopg.connect(dsn) as conn:
        conn.execute(f"INSERT INTO {table} (ref, digest) VALUES (%s, %s) ON CONFLICT DO NOTHING", (ref, digest))
