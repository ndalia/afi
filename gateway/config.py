from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    db_path: str = "./data/gateway.db"
    demo: bool = True
    rate_limit_per_minute: int = 120
    cache_ttl_seconds: int = 30
    approval_ttl_seconds: int = 900

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=os.getenv("GATEWAY_DB_PATH", "./data/gateway.db"),
            demo=os.getenv("GATEWAY_DEMO", "true").lower() == "true",
            rate_limit_per_minute=int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120")),
            cache_ttl_seconds=int(os.getenv("GATEWAY_CACHE_TTL_SECONDS", "30")),
            approval_ttl_seconds=int(os.getenv("GATEWAY_APPROVAL_TTL_SECONDS", "900")),
        )
