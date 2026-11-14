"""OIDC browser sessions and explicit, revocable customer-to-agent delegation.

OIDC authenticates the person. Server-provisioned account mappings choose the
business role/customer. Agent keys are opaque scoped API credentials, not a new
OAuth authorization server and not a claim of MCP OAuth conformance.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request

from .context import AgentContext, OperatorContext, OperatorPermission
from .errors import IdentityError
from .grants import Grant, check_grant

OPERATOR_COOKIE = "__Host-afi_operator"
CUSTOMER_COOKIE = "__Host-afi_customer"
LOGIN_COOKIE = "__Host-afi_login"
CONSENT_VERSION = "afi-v1"


def secret_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class IdentitySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    issuer: str
    client_id: str
    public_origin: str
    client_secret_ref: str | None = None
    discovery_url: str | None = None
    session_seconds: int = Field(default=28800, ge=300, le=28800)
    idle_seconds: int = Field(default=900, ge=60, le=1800)

    @classmethod
    def load(cls, path):
        from pathlib import Path
        config = cls.model_validate(json.loads(Path(path).read_text()))
        parsed = urlsplit(config.public_origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("Identity public_origin must be one HTTPS origin")
        return config

    def oidc_config(self):
        from .oidc import OIDCConfig
        secret = os.environ.get(self.client_secret_ref) if self.client_secret_ref else None
        if self.client_secret_ref and not secret:
            raise ValueError("The configured OIDC client secret reference is not available")
        return OIDCConfig(issuer=self.issuer, client_id=self.client_id, client_secret=secret,
                          discovery_url=self.discovery_url,
                          redirect_uri=self.public_origin.rstrip("/") + "/auth/callback")


@dataclass(frozen=True)
class CustomerContext:
    tenant_id: str
    customer_id: str
    issuer: str
    subject: str


class DelegationAuthority:
    """Current registered-client/account limits also apply to accepted worker operations."""
    def __init__(self, grants, store):
        self.grants, self.store = grants, store

    def _current(self, grant):
        if grant is None:
            return None
        client = self.store.client(grant.tenant_id, grant.client_id)
        if client is None or not self.store.customer_active(grant.tenant_id, grant.customer_id):
            return None
        return replace(grant, scopes=grant.scopes & frozenset(client["scopes"]))

    def get(self, tenant_id, grant_id):
        return self._current(self.grants.get(tenant_id, grant_id))

    def get_record(self, tenant_id, grant_id):
        """Owned consent can still be revoked when its client has been disabled."""
        return self.grants.get(tenant_id, grant_id)

    def find(self, tenant_id, client_id, customer_id):
        return self._current(self.grants.find(tenant_id, client_id, customer_id))

    def put(self, grant):
        return self.grants.put(grant)

    def revoke(self, tenant_id, grant_id, at):
        return self.grants.revoke(tenant_id, grant_id, at)

    def list_for_customer(self, tenant_id, customer_id):
        return self.grants.list_for_customer(tenant_id, customer_id)


class IdentityRuntime:
    def __init__(self, settings: IdentitySettings, oidc, store, grants, *, clock=time.time):
        self.settings, self.oidc, self.store, self.clock = settings, oidc, store, clock
        self.grants = DelegationAuthority(grants, store)

    def csrf(self, request: Request, session):
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return
        if (request.headers.get("origin") != self.settings.public_origin.rstrip("/")
                or not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session["csrf"])):
            raise IdentityError(403, "csrf_required", "Refresh the session and submit from the AFI console")

    def browser_session(self, request: Request, role: str):
        name = OPERATOR_COOKIE if role == "operator" else CUSTOMER_COOKIE
        value = request.cookies.get(name, "")
        session = self.store.session(secret_hash(value), int(self.clock()), self.settings.idle_seconds) if value else None
        if session is None or session["role"] != role:
            raise IdentityError(401, "login_required", "Sign in with the configured identity provider")
        self.csrf(request, session)
        request.state.identity_session = session
        return session

    def operator(self, request):
        session = self.browser_session(request, "operator")
        return OperatorContext(session["tenant_id"], session["subject"],
                               frozenset(OperatorPermission(p) for p in session["permissions"]),
                               datetime.fromtimestamp(session["expires_at"], timezone.utc))

    def customer(self, request):
        session = self.browser_session(request, "customer")
        return CustomerContext(session["tenant_id"], session["customer_id"], session["issuer"], session["subject"])

    def agent(self, headers):
        values = headers.getlist("authorization")
        scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
        if scheme.lower() != "bearer" or not token.startswith("afi_agent_") or len(token) > 256:
            raise IdentityError(401, "invalid_agent_credential", "A customer-delegated agent credential is required")
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        record = self.store.delegation_token(secret_hash(token), int(now.timestamp()))
        if record is None:
            raise IdentityError(401, "invalid_agent_credential", "The agent credential is invalid or expired")
        grant = self.grants.get(record["tenant_id"], record["grant_id"])
        if grant is None:
            raise IdentityError(403, "delegation_not_found", "The customer delegation is unavailable")
        client = self.store.client(grant.tenant_id, grant.client_id)
        current = self.grants.find(grant.tenant_id, grant.client_id, grant.customer_id)
        if client is None or current is None or current.id != grant.id:
            raise IdentityError(403, "delegation_revoked", "The customer delegation or registered client is no longer active")
        check_grant(grant, tenant_id=grant.tenant_id, client_id=grant.client_id,
                    customer_id=grant.customer_id, now=now)
        return AgentContext(grant.tenant_id, grant.client_id, grant.customer_id, grant.id,
                            grant.scopes & frozenset(client["scopes"]), grant.expires_at)

    def authenticate(self, request):
        # A malformed bearer never falls back to a privileged browser cookie.
        return self.agent(request.headers) if request.headers.getlist("authorization") else self.operator(request)

    async def begin(self, role):
        if role not in {"operator", "customer"}:
            raise IdentityError(422, "invalid_login_role", "Choose operator or customer sign-in")
        self.store.purge_expired_browser_state(int(self.clock()))
        state, nonce, verifier, binding = (secrets.token_urlsafe(48) for _ in range(4))
        location = await self.oidc.begin(state, nonce, verifier)
        self.store.create_login(secret_hash(state), role, verifier, nonce, secret_hash(binding), int(self.clock()) + 600)
        return location, binding

    async def complete(self, state, code, binding):
        if not state or len(state) > 256 or not code or len(code) > 4096 or not binding:
            raise IdentityError(401, "invalid_login_state", "Restart sign-in; the callback cannot be verified")
        record = self.store.consume_login(secret_hash(state), secret_hash(binding), int(self.clock()))
        if record is None:
            raise IdentityError(401, "invalid_login_state", "Restart sign-in; this callback expired or was already used")
        identity = await self.oidc.complete(code, record["verifier"], record["nonce"])
        account = self.store.account(identity.issuer, identity.subject, record["role"])
        if account is None:
            raise IdentityError(403, "account_not_provisioned", "This identity is not assigned an AFI workspace or customer account")
        sid, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        now = int(self.clock())
        self.store.create_session(secret_hash(sid), identity.issuer, identity.subject, record["role"], csrf,
                                  now, now + self.settings.session_seconds)
        return record["role"], sid

    def delegate(self, customer, body, key, enabled):
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key or ""):
            raise IdentityError(422, "invalid_idempotency_key", "Supply a stable Idempotency-Key for this consent")
        client = self.store.client(customer.tenant_id, body.client_id)
        scopes = frozenset(body.scopes)
        if client is None or not scopes or not scopes <= frozenset(client["scopes"]) & enabled:
            raise IdentityError(403, "scope_not_available", "The requested registered client scopes are not available")
        if not body.confirmed or body.consent_version != CONSENT_VERSION:
            raise IdentityError(422, "consent_required", "Review and confirm the current consent statement")
        resources = None if body.allowed_resources is None else frozenset(body.allowed_resources)
        grant_id = "grant_" + secret_hash(json.dumps([customer.tenant_id, customer.customer_id, key]))[:40]
        existing = self.grants.get_record(customer.tenant_id, grant_id)
        if existing:
            if ((existing.client_id, existing.customer_id, existing.scopes, existing.allowed_resources,
                 int((existing.expires_at - existing.consented_at).total_seconds())) !=
                    (body.client_id, customer.customer_id, scopes, resources, body.expires_in_seconds)):
                raise IdentityError(409, "idempotency_conflict", "This consent key was already used with different input")
            return existing, None
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        prior = self.grants.find(customer.tenant_id, body.client_id, customer.customer_id)
        if prior is not None:
            if prior.expires_at > now:
                raise IdentityError(409, "active_delegation_exists", "Revoke the existing client delegation before replacing it")
            # A newly confirmed consent can supersede an expired immutable grant.
            self.grants.revoke(customer.tenant_id, prior.id, now)
        grant = Grant(grant_id, customer.tenant_id, body.client_id, customer.customer_id,
                      scopes, now, now + timedelta(seconds=body.expires_in_seconds), allowed_resources=resources)
        token = "afi_agent_" + secrets.token_urlsafe(48)
        try:
            self.grants.put(grant)
        except Exception:
            # A concurrent consent cannot create a second active grant or overwrite the first.
            winner = self.grants.get_record(customer.tenant_id, grant_id)
            if winner is None:
                raise IdentityError(409, "delegation_conflict", "A delegation was created concurrently; refresh consent") from None
            if (winner.scopes != scopes or winner.allowed_resources != resources
                    or winner.client_id != body.client_id or winner.customer_id != customer.customer_id
                    or int((winner.expires_at - winner.consented_at).total_seconds()) != body.expires_in_seconds):
                raise IdentityError(409, "idempotency_conflict", "This consent key has different input") from None
            return winner, None
        self.store.put_delegation_token(secret_hash(token), customer.tenant_id, grant.id, int(grant.expires_at.timestamp()))
        return grant, token


def grant_view(grant):
    return {"id": grant.id, "client_id": grant.client_id, "scopes": sorted(grant.scopes),
            "allowed_resources": None if grant.allowed_resources is None else sorted(grant.allowed_resources),
            "consented_at": grant.consented_at.isoformat(), "expires_at": grant.expires_at.isoformat(),
            "revoked_at": grant.revoked_at.isoformat() if grant.revoked_at else None,
            "consent_version": CONSENT_VERSION}
