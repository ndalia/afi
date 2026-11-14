#!/usr/bin/env python3
"""Provision trusted identity/account mappings using the database owner connection.

Never accept these values from an unauthenticated HTTP request. This command
stores mappings only; it does not create a provider account or prove ownership.
"""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    account = commands.add_parser("account")
    account.add_argument("--issuer", required=True)
    account.add_argument("--subject", required=True)
    account.add_argument("--role", required=True, choices=("operator", "customer"))
    account.add_argument("--tenant", required=True)
    account.add_argument("--customer")
    account.add_argument("--permission", action="append", default=[])
    client = commands.add_parser("client")
    client.add_argument("--tenant", required=True)
    client.add_argument("--client", required=True)
    client.add_argument("--name", required=True)
    client.add_argument("--scope", action="append", required=True,
                        choices=("products.search", "orders.track", "returns.create"))
    disable = commands.add_parser("disable-account")
    disable.add_argument("--issuer", required=True)
    disable.add_argument("--subject", required=True)
    disable.add_argument("--role", required=True, choices=("operator", "customer"))
    args = parser.parse_args()
    dsn = os.environ.get("GATEWAY_MIGRATION_DATABASE_URL")
    if not dsn:
        parser.error("Set GATEWAY_MIGRATION_DATABASE_URL to the owner connection; no application-role fallback")
    from gateway.identity.context import OperatorPermission
    from gateway.identity.store import SQLIdentityStore
    from psycopg_pool import ConnectionPool
    if args.command == "account":
        if (args.role == "customer") != bool(args.customer):
            parser.error("Only customer mappings require --customer with the verified commerce account ID")
        if args.role == "customer" and args.permission:
            parser.error("Customer accounts cannot receive operator permissions")
        try:
            permissions = [OperatorPermission(p).value for p in args.permission]
        except ValueError:
            parser.error("Unknown operator permission")
    try:
        with ConnectionPool(dsn, min_size=1, max_size=1) as pool:
            store = SQLIdentityStore(pool)
            if args.command == "account":
                store.put_account(args.issuer, args.subject, args.role, args.tenant,
                                  customer_id=args.customer, permissions=permissions)
            elif args.command == "client":
                store.put_client(args.tenant, args.client, args.name, args.scope)
            else:
                store.disable_account(args.issuer, args.subject, args.role)
    except Exception as exc:
        parser.exit(1, f"Provisioning failed ({type(exc).__name__}); check schema and owner access.\n")
    print("Identity configuration updated. Existing sessions must sign in again after account changes.")


if __name__ == "__main__":
    main()
