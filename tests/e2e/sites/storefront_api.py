"""The storefront fixture's commerce API: bot 01's fake provider behind provider accounts, scopes and throttling.

Runs as its own process with its own SQLite file. Every effect stays in bot 01's provider
(``gateway.commerce.fake_provider``); this wrapper only adds what a real provider account has and
the fake provider does not: per-token accounts, scopes, expired tokens, an identity endpoint,
throttling and a count of every request that reached the API. ``GET /v1/account`` answers in the
shape bot 12's connection checks read (#54's proposed protocol addition).

    python tests/e2e/sites/storefront_api.py --port 8100 --db data/storefront-api.db --admin-token A \
        --account tok-maison=maison_demo/acct_maison/products:read,orders:read,returns:write

``--account TOKEN=TENANT/ACCOUNT_ID/SCOPES[/expired]`` is repeatable. Admin routes (bearer admin token):
``GET /_admin/returns`` and ``POST|DELETE /_admin/faults`` (bot 01's), ``POST /_admin/throttle``
``{"operation": ..., "times": n, "retry_after": s}`` and ``GET /_admin/attempts``.
Local test double only; its account and scope model is this file's, not any real provider's.
"""
import argparse
import json
import re
import threading

from gateway.commerce.fake_provider import create_provider_app

PROTOCOL = "gateway-connector-http/1"
# Scope names follow the lab fixture provider's (#54): products:read, orders:read (orders and return
# lookup), returns:write.
OPERATIONS = (  # (operation, method, path pattern, required scope)
    ("search_products", "GET", re.compile(r"^/v1/products$"), "products:read"),
    ("order_evidence", "GET", re.compile(r"^/v1/customers/[^/]+/orders/[^/]+/evidence$"), "orders:read"),
    ("get_order", "GET", re.compile(r"^/v1/customers/[^/]+/orders/[^/]+$"), "orders:read"),
    ("create_return", "POST", re.compile(r"^/v1/returns$"), "returns:write"),
    ("find_return", "GET", re.compile(r"^/v1/returns/[^/]+$"), "orders:read"),
)


def parse_account(value: str) -> tuple[str, dict]:
    token, _, rest = value.partition("=")
    parts = rest.split("/")
    if not token or len(parts) not in (3, 4) or not all(parts[:2]) or (len(parts) == 4 and parts[3] != "expired"):
        raise SystemExit("--account must be TOKEN=TENANT/ACCOUNT_ID/SCOPES[/expired]")
    return token, {"tenant": parts[0], "account_id": parts[1],
                   "scopes": frozenset(s for s in parts[2].split(",") if s), "expired": len(parts) == 4}


class StorefrontAPI:
    """ASGI wrapper. Authenticates the outer token, then calls the provider with that tenant's inner token."""

    def __init__(self, db_path: str, accounts: dict[str, dict], admin_token: str):
        tenants = sorted({a["tenant"] for a in accounts.values()})
        self.inner_tokens = {tenant: f"inner-{i}-{tenant}" for i, tenant in enumerate(tenants)}
        self.provider = create_provider_app(db_path, self.inner_tokens, admin_token)
        self.accounts, self.admin_token = accounts, admin_token
        self.attempts: dict[str, int] = {}
        self.throttles: dict[str, list] = {}
        self.lock = threading.Lock()

    @staticmethod
    async def _json(send, status: int, body: dict, headers=()):
        payload = json.dumps(body).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode()),
                                *headers]})
        await send({"type": "http.response.body", "body": payload})

    @staticmethod
    async def _body(receive) -> bytes:
        chunks, more = [], True
        while more:
            message = await receive()
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        return b"".join(chunks)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.provider(scope, receive, send)
        path, method = scope["path"], scope["method"]
        headers = dict(scope.get("headers", []))
        authorization = headers.get(b"authorization", b"").decode()
        if path.startswith("/_admin/"):
            if authorization != f"Bearer {self.admin_token}":
                return await self._json(send, 401, {"code": "admin_token_required"})
            if path == "/_admin/attempts" and method == "GET":
                with self.lock:
                    return await self._json(send, 200, dict(self.attempts))
            if path == "/_admin/throttle" and method == "POST":
                body = json.loads(await self._body(receive) or b"{}")
                with self.lock:
                    self.throttles[body["operation"]] = [int(body.get("times", 1)), int(body.get("retry_after", 30))]
                return await self._json(send, 200, {"throttled": body["operation"]})
            return await self.provider(scope, receive, send)
        if path == "/docs" or path == "/openapi.json":
            return await self.provider(scope, receive, send)
        operation = next((name for name, m, pattern, _ in OPERATIONS if m == method and pattern.match(path)), None)
        scope_needed = next((s for name, _, _, s in OPERATIONS if name == operation), None)
        with self.lock:
            key = operation or ("account" if path == "/v1/account" else f"other {method} {path}")
            self.attempts[key] = self.attempts.get(key, 0) + 1
        account = self.accounts.get(authorization.removeprefix("Bearer ")) if authorization.startswith("Bearer ") else None
        if account is None:
            return await self._json(send, 401, {"code": "invalid_credentials"})
        if account["expired"]:
            return await self._json(send, 401, {"code": "token_expired"})
        if path == "/v1/account" and method == "GET":
            return await self._json(send, 200, {"account_id": account["account_id"], "protocol": PROTOCOL,
                                                "scopes": sorted(account["scopes"])})
        if operation is None:
            return await self._json(send, 404, {"code": "not_found"})
        if scope_needed not in account["scopes"]:
            return await self._json(send, 403, {"code": "insufficient_scope", "required_scope": scope_needed})
        with self.lock:
            throttle = self.throttles.get(operation)
            if throttle and throttle[0] > 0:
                throttle[0] -= 1
                retry_after = throttle[1]
            else:
                retry_after = None
        if retry_after is not None:
            return await self._json(send, 429, {"code": "provider_throttled"},
                                    [(b"retry-after", str(retry_after).encode())])
        inner = f"Bearer {self.inner_tokens[account['tenant']]}".encode()
        scope = {**scope, "headers": [(k, inner if k == b"authorization" else v) for k, v in scope["headers"]]}
        return await self.provider(scope, receive, send)


def main(argv=None):
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--admin-token", required=True)
    parser.add_argument("--account", action="append", default=[])
    args = parser.parse_args(argv)
    accounts = dict(parse_account(value) for value in args.account)
    if not accounts:
        raise SystemExit("at least one --account is required")
    uvicorn.run(StorefrontAPI(args.db, accounts, args.admin_token), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
