from dataclasses import dataclass
import os


def _writes_enabled(value: str | None) -> bool:
    # Unset keeps the local demo writing; anything but true/false is a typo, never a valid setting.
    if value is None or value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    raise ValueError("GATEWAY_WRITES_ENABLED must be 'true' or 'false'")


@dataclass(frozen=True)
class Settings:
    db_path: str = "./data/gateway.db"
    demo: bool = True
    rate_limit_per_minute: int = 120
    cache_ttl_seconds: int = 30
    approval_ttl_seconds: int = 900
    limit_tenant_per_minute: int = 600
    limit_max_inflight_writes: int = 8
    log_level: str = "INFO"
    log_access: bool = True
    company_config: str | None = None
    # Set to keep the engine on the PostgreSQL ledger (application role); unset keeps the SQLite demo.
    database_url: str | None = None
    # Owner role used only to provision tenants and pinned versions at startup.
    migration_database_url: str | None = None
    worker_poll_seconds: float = 0.5
    # Writes the outbox worker may send per tenant through one connector each minute; 0 disables.
    limit_provider_writes_per_minute: int = 60
    # The global write kill switch, read at startup; each tenant also has its own (/v1/controls/writes).
    writes_enabled: bool = True
    # Local fixture file mapping tenant -> {credential reference: value} for the connection lab.
    connection_fixture_secrets: str | None = None
    # Named website-inspection egress configuration (gateway/websites/egress.py): "public" or
    # the local "slice_a_fixture", which also allows the listed loopback fixture origins.
    website_egress: str = "public"
    website_fixture_origins: tuple[str, ...] = ()
    # Optional local MCP transport; real production authentication is still a release gate.
    mcp_enabled: bool = False
    # Explicit opt-in: local Codex-backed, read-only operator console chat.
    console_chat_enabled: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=os.getenv("GATEWAY_DB_PATH", "./data/gateway.db"),
            demo=os.getenv("GATEWAY_DEMO", "true").lower() == "true",
            rate_limit_per_minute=int(os.getenv("GATEWAY_LIMIT_PRINCIPAL_PER_MINUTE",
                                                os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120"))),
            cache_ttl_seconds=int(os.getenv("GATEWAY_CACHE_TTL_SECONDS", "30")),
            approval_ttl_seconds=int(os.getenv("GATEWAY_APPROVAL_TTL_SECONDS", "900")),
            limit_tenant_per_minute=int(os.getenv("GATEWAY_LIMIT_TENANT_PER_MINUTE", "600")),
            limit_max_inflight_writes=int(os.getenv("GATEWAY_LIMIT_MAX_INFLIGHT_WRITES", "8")),
            log_level=os.getenv("GATEWAY_LOG_LEVEL", "INFO"),
            log_access=os.getenv("GATEWAY_LOG_ACCESS", "true").lower() == "true",
            company_config=os.getenv("GATEWAY_COMPANY_CONFIG") or None,
            database_url=os.getenv("GATEWAY_DATABASE_URL") or None,
            migration_database_url=os.getenv("GATEWAY_MIGRATION_DATABASE_URL") or None,
            worker_poll_seconds=float(os.getenv("GATEWAY_WORKER_POLL_SECONDS", "0.5")),
            limit_provider_writes_per_minute=int(os.getenv("GATEWAY_LIMIT_PROVIDER_WRITES_PER_MINUTE", "60")),
            writes_enabled=_writes_enabled(os.getenv("GATEWAY_WRITES_ENABLED")),
            connection_fixture_secrets=os.getenv("GATEWAY_CONNECTION_FIXTURE_SECRETS") or None,
            website_egress=os.getenv("GATEWAY_WEBSITE_EGRESS", "public"),
            website_fixture_origins=tuple(o.strip() for o in os.getenv("GATEWAY_WEBSITE_FIXTURE_ORIGINS", "").split(",")
                                          if o.strip()),
            mcp_enabled=os.getenv("GATEWAY_MCP_ENABLED", "false").lower() == "true",
            console_chat_enabled=os.getenv("GATEWAY_CONSOLE_CHAT_ENABLED", "false").lower() == "true",
        )
