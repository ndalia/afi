"""Lab fixture provider: the #19 fake provider plus account identity and token scopes.

Runs as its own process with its own database, like ``gateway.commerce.fake_provider``.
It adds ``GET /v1/account`` (a proposed addition to connector protocol v1) and refuses
requests whose token lacks the scope for that endpoint, so the lab can exercise
wrong-account and read-only credentials. Local test double only.

    python -m gateway.connlab.fixture_provider --port 8100 --db data/lab-provider.db \\
        --tenant-token maison_demo=fake-maison-token --admin-token fake-admin-token \\
        [--alias-token read-only-token=maison_demo] \\
        [--token-scopes read-only-token=orders:read,products:read] [--token-account TOKEN=acct_id]

An alias token reaches the same tenant data as the tenant's primary token, but with its
own scopes and account id, so one provider can stand in for several merchant accounts.
"""
import argparse

from fastapi import Header, HTTPException, Request
from fastapi.responses import JSONResponse

from ..commerce.fake_provider import create_provider_app

PROTOCOL = "gateway-connector-http/1"
ALL_SCOPES = ("products:read", "orders:read", "returns:write")


def required_scope(method: str, path: str) -> str | None:
    if path.startswith("/_admin") or path == "/v1/account":
        return None
    if method == "GET" and path == "/v1/products":
        return "products:read"
    if method == "GET" and (path.startswith("/v1/customers/") or path.startswith("/v1/returns/")):
        return "orders:read"
    if method == "POST" and path == "/v1/returns":
        return "returns:write"
    return None


def create_lab_provider_app(db_path: str, tenant_tokens: dict[str, str], admin_token: str, *,
                            token_scopes: dict[str, tuple[str, ...]] | None = None,
                            token_accounts: dict[str, str] | None = None,
                            alias_tokens: dict[str, str] | None = None):
    app = create_provider_app(db_path, tenant_tokens, admin_token)
    tenants_by_token = {token: tenant for tenant, token in tenant_tokens.items()}
    primary = {token: token for token in tenants_by_token}
    for alias, tenant in (alias_tokens or {}).items():
        if tenant not in tenant_tokens or alias in tenants_by_token:
            raise ValueError(f"alias token for unknown tenant or duplicate token: {tenant}")
        tenants_by_token[alias], primary[alias] = tenant, tenant_tokens[tenant]
    scopes = {token: tuple((token_scopes or {}).get(token, ALL_SCOPES)) for token in tenants_by_token}
    accounts = {token: (token_accounts or {}).get(token, f"acct_{tenant}") for token, tenant in tenants_by_token.items()}

    @app.middleware("http")
    async def enforce_scopes(request: Request, call_next):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        needed = required_scope(request.method, request.url.path)
        if needed and token in scopes and needed not in scopes[token]:
            return JSONResponse({"code": "insufficient_scope", "required": needed}, status_code=403)
        request.scope["lab_token"] = token
        if token in primary and primary[token] != token:
            request.scope["headers"] = [(k, v) for k, v in request.scope["headers"] if k != b"authorization"] + [
                (b"authorization", f"Bearer {primary[token]}".encode())]
        return await call_next(request)

    @app.get("/v1/account")
    def account(request: Request):
        token = request.scope.get("lab_token", "")
        if token not in tenants_by_token:
            raise HTTPException(401, "unknown provider token")
        return {"account_id": accounts[token], "protocol": PROTOCOL, "scopes": list(scopes[token])}

    return app


def _pairs(values: list[str], flag: str) -> dict[str, str]:
    pairs = [value.split("=", 1) for value in values]
    if any(len(pair) != 2 or not all(pair) for pair in pairs):
        raise SystemExit(f"{flag} must be given as key=value")
    return dict(pairs)


def main(argv=None):
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--db", default="data/lab-provider.db")
    parser.add_argument("--tenant-token", action="append", default=[], help="tenant_id=token (repeatable)")
    parser.add_argument("--admin-token", required=True)
    parser.add_argument("--alias-token", action="append", default=[], help="token=tenant_id (repeatable)")
    parser.add_argument("--token-scopes", action="append", default=[], help="token=scope,scope (repeatable)")
    parser.add_argument("--token-account", action="append", default=[], help="token=account_id (repeatable)")
    args = parser.parse_args(argv)
    tokens = _pairs(args.tenant_token, "--tenant-token")
    if not tokens:
        raise SystemExit("--tenant-token is required")
    scopes = {k: tuple(s for s in v.split(",") if s) for k, v in _pairs(args.token_scopes, "--token-scopes").items()}
    app = create_lab_provider_app(args.db, tokens, args.admin_token, token_scopes=scopes,
                                  token_accounts=_pairs(args.token_account, "--token-account"),
                                  alias_tokens=_pairs(args.alias_token, "--alias-token"))
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
