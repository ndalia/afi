"""Provider-neutral access-token claim validation.

Signature and algorithm checks belong to the selected identity provider's supported
library, plugged in as a ``SignatureVerifier``. This module validates what remains the
gateway's responsibility: issuer, audience, lifetime, subject, tenant, client, and scopes.
"""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .errors import IdentityError, invalid_token

SignatureVerifier = Callable[[str], Mapping[str, Any]]
"""Verify a compact token's signature and allowed algorithm; return its payload or raise."""


@dataclass(frozen=True)
class TokenPolicy:
    issuer: str
    audience: str
    tenant_claim: str
    client_claim: str = "azp"
    scope_claim: str = "scope"
    leeway_seconds: int = 30
    max_lifetime_seconds: int = 3600

    def __post_init__(self):
        if not self.issuer or not self.audience or not self.tenant_claim or not self.client_claim:
            raise ValueError("Issuer, audience, tenant claim, and client claim are required")
        if not 0 <= self.leeway_seconds <= 300:
            raise ValueError("Clock leeway must be between 0 and 300 seconds")
        if self.max_lifetime_seconds < 1:
            raise ValueError("Maximum token lifetime must be positive")


@dataclass(frozen=True)
class VerifiedToken:
    issuer: str
    subject: str
    tenant_id: str
    client_id: str
    scopes: frozenset[str]
    expires_at: datetime
    token_id: str | None
    claims: Mapping[str, Any]


def _text(claims: Mapping[str, Any], name: str) -> str:
    value = claims.get(name)
    if not isinstance(value, str) or not value.strip():
        raise invalid_token(f"missing_{name}")
    return value


def _timestamp(claims: Mapping[str, Any], name: str, *, required: bool) -> int | None:
    value = claims.get(name)
    if value is None and not required:
        return None
    if type(value) is not int:
        raise invalid_token(f"invalid_{name}")
    return value


def _scopes(value: Any) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return frozenset(value)
    raise invalid_token("invalid_scope")


def validate_claims(claims: Mapping[str, Any], policy: TokenPolicy, *, now: datetime) -> VerifiedToken:
    if not isinstance(claims, Mapping):
        raise invalid_token("invalid_payload")
    if claims.get("iss") != policy.issuer:
        raise invalid_token("issuer")
    audience = claims.get("aud")
    audiences = [audience] if isinstance(audience, str) else audience
    if not isinstance(audiences, list) or policy.audience not in audiences:
        raise invalid_token("audience")
    instant = int(now.timestamp())
    expires = _timestamp(claims, "exp", required=True)
    if instant >= expires + policy.leeway_seconds:
        raise invalid_token("expired")
    not_before = _timestamp(claims, "nbf", required=False)
    if not_before is not None and instant < not_before - policy.leeway_seconds:
        raise invalid_token("not_yet_valid")
    issued = _timestamp(claims, "iat", required=True)
    if issued > instant + policy.leeway_seconds:
        raise invalid_token("issued_in_future")
    if expires - issued > policy.max_lifetime_seconds:
        raise invalid_token("lifetime_too_long")
    token_id = claims.get("jti")
    if token_id is not None and not isinstance(token_id, str):
        raise invalid_token("invalid_jti")
    return VerifiedToken(
        issuer=policy.issuer, subject=_text(claims, "sub"),
        tenant_id=_text(claims, policy.tenant_claim), client_id=_text(claims, policy.client_claim),
        scopes=_scopes(claims.get(policy.scope_claim)),
        expires_at=datetime.fromtimestamp(expires, timezone.utc), token_id=token_id, claims=dict(claims))


def verify_bearer(token: str, verifier: SignatureVerifier, policy: TokenPolicy, *, now: datetime) -> VerifiedToken:
    if not isinstance(token, str) or not token:
        raise invalid_token("missing_token")
    try:
        claims = verifier(token)
    except IdentityError:
        raise
    except Exception:
        # Never echo the token or the library's message, which may include token content.
        raise invalid_token("signature") from None
    return validate_claims(claims, policy, now=now)
