"""Provision the labelled demo customer grants for one mock or sandbox company on PostgreSQL (D-2).

    GATEWAY_MIGRATION_DATABASE_URL=postgresql://owner@host/afi \
    python scripts/provision_demo_grants.py --tenant maison_demo [--actor alice] [--company-config DIR]

Prints a JSON summary of the grants created and the audit event id. Never prints the database URL
or any credential.
"""
import argparse
import getpass
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gateway.company import load_profiles  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", required=True, help="tenant id of a mock or sandbox company profile")
    parser.add_argument("--actor", default=None, help="who is running this, for the audit event (default: OS user)")
    parser.add_argument("--company-config", default=os.getenv("GATEWAY_COMPANY_CONFIG") or None,
                        help="company profile file or directory (default: GATEWAY_COMPANY_CONFIG, else the demo)")
    args = parser.parse_args(argv)

    owner_dsn = os.getenv("GATEWAY_MIGRATION_DATABASE_URL")
    if not owner_dsn:
        print("error: set GATEWAY_MIGRATION_DATABASE_URL to the migration/owner role URL. Demo grants are "
              "PostgreSQL-only; the SQLite demo uses its built-in demo grants.", file=sys.stderr)
        return 2
    try:
        from gateway.persistence.grant_provisioning import ProvisioningRefused, provision_demo_grants
    except ImportError:
        print("error: install the postgres extra: python -m pip install -e '.[postgres]'", file=sys.stderr)
        return 2
    import psycopg

    profile = load_profiles(args.company_config).get(args.tenant)
    if profile is None:
        print(f"error: no company profile for tenant {args.tenant!r}", file=sys.stderr)
        return 2
    try:
        result = provision_demo_grants(owner_dsn, profile, actor=args.actor or getpass.getuser())
    except ProvisioningRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    except psycopg.Error as exc:
        print(f"error: the ledger database refused the command ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result.summary(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
