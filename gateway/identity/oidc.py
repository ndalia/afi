"""Configured OIDC authorization-code login with PKCE and signed ID-token validation.

The caller owns one-use state, nonce, verifier storage, sessions, and local account
authorization. Provider claims never select a gateway tenant or grant permissions.
"""
from dataclasses import dataclass, field
import hmac
import re
from urllib.parse import urlsplit

from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.integrations.base_client.errors import OAuthError
from authlib.oauth2 import OAuth2Error
import httpx2 as httpx
import jwt

from .errors import IdentityError


def _url(value: str, *, local_test_mode: bool) -> str:
    if not isinstance(value, str):
        raise ValueError("OIDC URLs must be strings")
    parsed = urlsplit(value)
    local = (local_test_mode and parsed.scheme == "http"
             and parsed.hostname in {"localhost", "127.0.0.1", "::1"})
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.fragment or (parsed.scheme != "https" and not local)):
        raise ValueError("OIDC URLs must use HTTPS without credentials or fragments")
    # Force validation of malformed or out-of-range ports.
    parsed.port
    return value


@dataclass(frozen=True)
class OIDCConfig:
    issuer: str
    client_id: str
    redirect_uri: str
    client_secret: str | None = field(default=None, repr=False)
    discovery_url: str | None = None
    local_test_mode: bool = False
    leeway_seconds: int = 30
    max_lifetime_seconds: int = 3600
    required_role: str | None = None
    role_claim: str = "roles"

    def __post_init__(self):
        _url(self.issuer, local_test_mode=self.local_test_mode)
        _url(self.redirect_uri, local_test_mode=self.local_test_mode)
        if urlsplit(self.issuer).query:
            raise ValueError("OIDC issuer cannot contain a query")
        if self.discovery_url is not None:
            _url(self.discovery_url, local_test_mode=self.local_test_mode)
        if not self.client_id or not self.role_claim:
            raise ValueError("OIDC client ID and role claim are required")
        if not 0 <= self.leeway_seconds <= 300 or self.max_lifetime_seconds < 1:
            raise ValueError("OIDC token lifetime settings are invalid")


@dataclass(frozen=True)
class OIDCIdentity:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool


@dataclass(frozen=True)
class OIDCMetadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


def _invalid(reason: str) -> IdentityError:
    return IdentityError(401, "invalid_identity", "The identity provider login could not be verified", reason=reason)


def _verifier(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", value) is None:
        raise ValueError("PKCE verifier must contain 43–128 unreserved characters")


class OIDCClient:
    def __init__(self, config: OIDCConfig, *, transport: httpx.AsyncBaseTransport | None = None):
        self.config, self.transport = config, transport

    async def _json(self, url: str) -> dict:
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=10, follow_redirects=False) as client:
                response = await client.get(url)
                response.raise_for_status()
                result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Expected an object")
            return result
        except (httpx.HTTPError, ValueError):
            raise IdentityError(502, "identity_provider_unavailable", "The identity provider is unavailable") from None

    async def discover(self) -> OIDCMetadata:
        config = self.config
        document = await self._json(config.discovery_url or config.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if document.get("issuer") != config.issuer:
            raise _invalid("discovery_issuer")
        try:
            metadata = OIDCMetadata(**{name: _url(document[name], local_test_mode=config.local_test_mode)
                                      for name in ("authorization_endpoint", "token_endpoint", "jwks_uri")})
        except (KeyError, TypeError, ValueError):
            raise _invalid("discovery_endpoints") from None
        algorithms = document.get("id_token_signing_alg_values_supported")
        if not isinstance(algorithms, list) or "RS256" not in algorithms:
            raise _invalid("discovery_signing_algorithm")
        return metadata

    def _oauth(self) -> AsyncOAuth2Client:
        config = self.config
        return AsyncOAuth2Client(
            client_id=config.client_id, client_secret=config.client_secret,
            token_endpoint_auth_method="client_secret_basic" if config.client_secret else "none",
            redirect_uri=config.redirect_uri, scope="openid email profile", code_challenge_method="S256",
            transport=self.transport, timeout=10, follow_redirects=False)

    async def begin(self, state: str, nonce: str, verifier: str) -> str:
        _verifier(verifier)
        if not state or not nonce:
            raise ValueError("Login state and nonce are required")
        metadata = await self.discover()
        async with self._oauth() as client:
            url, _ = client.create_authorization_url(metadata.authorization_endpoint, state=state,
                                                       nonce=nonce, code_verifier=verifier)
        return url

    async def complete(self, code: str, verifier: str, nonce: str) -> OIDCIdentity:
        _verifier(verifier)
        if not code or not nonce:
            raise _invalid("missing_code_or_nonce")
        metadata = await self.discover()
        try:
            async with self._oauth() as client:
                tokens = await client.fetch_token(metadata.token_endpoint, code=code,
                                                  code_verifier=verifier, grant_type="authorization_code")
        except (OAuthError, OAuth2Error, httpx.HTTPError, ValueError):
            raise _invalid("token_exchange") from None
        token = tokens.get("id_token")
        if not isinstance(token, str):
            raise _invalid("missing_id_token")
        return await self._identity(token, nonce, metadata)

    async def _identity(self, token: str, nonce: str, metadata: OIDCMetadata) -> OIDCIdentity:
        config = self.config
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise _invalid("signing_algorithm")
            keys = (await self._json(metadata.jwks_uri)).get("keys", [])
            matching = [key for key in keys if isinstance(key, dict) and key.get("kid") == header["kid"]
                        and key.get("kty") == "RSA" and key.get("use", "sig") == "sig"
                        and key.get("alg", "RS256") == "RS256"
                        and "verify" in key.get("key_ops", ["verify"])]
            if len(matching) != 1:
                raise _invalid("signing_key")
            key = jwt.PyJWK.from_dict(matching[0], algorithm="RS256").key
            claims = jwt.decode(token, key, algorithms=["RS256"], issuer=config.issuer,
                                audience=config.client_id, leeway=config.leeway_seconds,
                                options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce"]})
            if any(type(claims[name]) is not int for name in ("exp", "iat")):
                raise _invalid("invalid_timestamps")
            if not 0 < claims["exp"] - claims["iat"] <= config.max_lifetime_seconds:
                raise _invalid("token_lifetime")
            if not isinstance(claims["nonce"], str) or not hmac.compare_digest(claims["nonce"], nonce):
                raise _invalid("nonce")
            if not isinstance(claims["sub"], str) or not claims["sub"].strip():
                raise _invalid("subject")
            audiences = claims["aud"]
            if (isinstance(audiences, list) and len(audiences) > 1
                    or "azp" in claims) and claims.get("azp") != config.client_id:
                raise _invalid("authorized_party")
            if config.required_role is not None:
                roles = claims.get(config.role_claim, [])
                if isinstance(roles, str):
                    roles = roles.split()
                if not isinstance(roles, list) or config.required_role not in roles:
                    raise _invalid("role")
            email = claims.get("email")
            return OIDCIdentity(config.issuer, claims["sub"], email if isinstance(email, str) else None,
                                claims.get("email_verified") is True)
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise _invalid("id_token") from None
