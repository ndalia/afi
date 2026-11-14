"""Ordered, checksummed SQL migrations. Usage: python -m gateway.persistence.migrate [status|up|down] [--target N]."""
from dataclasses import dataclass
from pathlib import Path
import argparse
import hashlib
import os
import re

import psycopg

MIGRATIONS_DIR = Path(os.environ.get("GATEWAY_MIGRATIONS_DIR") or Path(__file__).resolve().parents[2] / "migrations")
LOCK_KEY = 0x0AF1_1ED6
_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.up\.sql$")


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up_sql: str
    down_sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.up_sql.encode()).hexdigest()


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.up.sql")):
        match = _NAME.match(path.name)
        if not match:
            raise MigrationError(f"unexpected migration file name {path.name}")
        down = path.with_name(path.name.replace(".up.sql", ".down.sql"))
        if not down.exists():
            raise MigrationError(f"{path.name} has no rollback file")
        migrations.append(Migration(int(match[1]), match[2], path.read_text(), down.read_text()))
    if not migrations:
        raise MigrationError(f"no migrations found in {directory}; set GATEWAY_MIGRATIONS_DIR to the migrations directory")
    versions = [m.version for m in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migration versions must be contiguous from 1, found {versions}")
    return migrations


def _applied(conn) -> dict[int, str]:
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version integer PRIMARY KEY, name text NOT NULL, checksum text NOT NULL,
        applied_at timestamptz NOT NULL DEFAULT now())""")
    return dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())


def _verify(migrations: list[Migration], applied: dict[int, str]) -> None:
    known = {m.version: m for m in migrations}
    for version, checksum in applied.items():
        if version not in known:
            raise MigrationError(f"database has migration {version}, which this code does not know; refusing to run")
        if known[version].checksum != checksum:
            raise MigrationError(f"migration {version} was edited after it was applied; add a new migration instead")


def status(dsn: str, directory: Path = MIGRATIONS_DIR) -> list[tuple[int, str, bool]]:
    migrations = discover(directory)
    with psycopg.connect(dsn, autocommit=True) as conn:
        applied = _applied(conn)
    _verify(migrations, applied)
    return [(m.version, m.name, m.version in applied) for m in migrations]


def migrate(dsn: str, target: int | None = None, directory: Path = MIGRATIONS_DIR) -> int:
    """Apply (or roll back to) `target`, one transaction per migration, under an advisory lock."""
    migrations = discover(directory)
    target = len(migrations) if target is None else target
    if not 0 <= target <= len(migrations):
        raise MigrationError(f"target {target} is outside 0..{len(migrations)}")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        try:
            applied = _applied(conn)
            _verify(migrations, applied)
            current = max(applied, default=0)
            for m in migrations:
                if current < m.version <= target:
                    with conn.transaction():
                        conn.execute(m.up_sql)
                        conn.execute("INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                                     (m.version, m.name, m.checksum))
            for m in reversed(migrations):
                if target < m.version <= current:
                    with conn.transaction():
                        conn.execute(m.down_sql)
                        conn.execute("DELETE FROM schema_migrations WHERE version = %s", (m.version,))
            return target
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "up", "down"])
    parser.add_argument("--target", type=int)
    parser.add_argument("--dsn", default=os.getenv("GATEWAY_MIGRATION_DATABASE_URL"))
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("pass --dsn or set GATEWAY_MIGRATION_DATABASE_URL")
    if args.command == "status":
        for version, name, done in status(args.dsn):
            print(f"{version:04d} {name}: {'applied' if done else 'pending'}")
        return
    if args.command == "down" and args.target is None:
        parser.error("down requires an explicit --target")
    print(f"schema at version {migrate(args.dsn, args.target)}")


if __name__ == "__main__":
    main()
