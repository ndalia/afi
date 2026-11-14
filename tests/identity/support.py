"""Locally signed test tokens. These are mocked credentials, not provider sandbox evidence."""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json

from gateway.identity import TokenPolicy

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
ISSUER = "https://idp.example.test/"
AGENT_AUDIENCE = "https://gateway.example.test/agents"
OPERATOR_AUDIENCE = "https://gateway.example.test/console"
AGENT_POLICY = TokenPolicy(issuer=ISSUER, audience=AGENT_AUDIENCE, tenant_claim="tenant_id")
OPERATOR_POLICY = TokenPolicy(issuer=ISSUER, audience=OPERATOR_AUDIENCE, tenant_claim="tenant_id",
                              client_claim="client_id")
_KEY = b"test-only-signing-key"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(claims: dict, *, key: bytes = _KEY, alg: str = "HS256") -> str:
    header = _b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    payload = _b64(json.dumps(claims).encode())
    signature = hmac.new(key, f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(signature)}"


def verifier(token: str) -> dict:
    """Stands in for the selected provider's library: fixed algorithm, constant-time comparison."""
    header, payload, signature = token.split(".")
    if json.loads(_unb64(header)).get("alg") != "HS256":
        raise ValueError("algorithm not allowed")
    expected = hmac.new(_KEY, f"{header}.{payload}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _unb64(signature)):
        raise ValueError("bad signature")
    return json.loads(_unb64(payload))


def claims(*, audience: str = AGENT_AUDIENCE, **overrides) -> dict:
    instant = int(NOW.timestamp())
    base = {"iss": ISSUER, "aud": audience, "sub": "cus_alice", "tenant_id": "maison_demo",
            "azp": "agent_alice", "scope": "orders.track returns.create", "iat": instant - 60,
            "exp": instant + 600, "jti": "tok_1"}
    base.update(overrides)
    return {key: value for key, value in base.items() if value is not None}
