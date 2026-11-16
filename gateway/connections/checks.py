"""Non-mutating connection checks and capability readiness.

Every provider call goes through ``GetOnlyTransport``: a check can never write. A
successful HTTP response proves reachability only; write readiness needs declared
guarantees, a write scope, a working verifier and reviewed publication.

Refusal rules carried from the #46 onboarding check: spec-derived settings never
enable writes, fixture connections must use loopback base URLs, and
``idempotent_writes``/``lookup_by_operation`` default to false until an operator
declares them.
"""
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..commerce.contract import CommerceContext, ConnectorError, InvalidEvidence, ProductQuery
from ..commerce.http_connector import LOOPBACK_HOSTS, HttpCommerceConnector
from ..company import ConnectorConfig
from .adapters import AdapterDefinition

CHECKS = ("configuration", "reachability", "authentication", "schema", "account_match", "scopes",
          "sample_read", "verifier")
REQUIRED_FOR_CONNECTED = ("configuration", "reachability", "authentication", "schema", "account_match")


class MutationRefused(RuntimeError):
    pass


class GetOnlyTransport(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport):
        self.inner, self.calls, self.methods = inner, 0, []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.methods.append(request.method)
        if request.method != "GET":
            raise MutationRefused(f"connection checks are read-only; refused {request.method}")
        self.calls += 1
        return self.inner.handle_request(request)

    def close(self):
        self.inner.close()


def result(name: str, status: str, code: str, detail: str = "", **extra) -> dict:
    return {"name": name, "status": status, "code": code, "detail": detail, **extra}


def connector_config(doc: dict, credential_ref: str = "connection-check") -> ConnectorConfig:
    contract_roles = ("read", "write", "verify")
    return ConnectorConfig(id=doc["id"], kind="http", provider=doc["provider"], roles=contract_roles,
                           settings=dict(doc["settings"]), credential_ref=credential_ref)


def configuration(doc: dict, adapter: AdapterDefinition | None) -> dict:
    if adapter is None or not adapter.available:
        return result("configuration", "failed", "adapter_unavailable", "The adapter/version is not implemented")
    if doc["environment"] not in adapter.environments:
        return result("configuration", "failed", "environment_unsupported",
                      f"{doc['environment']} connections are not enabled for {adapter.id}@{adapter.version}")
    try:
        url = urlsplit(str(doc["settings"].get("base_url", "")))
        url.port  # noqa: B018 - raises ValueError for an out-of-range or non-numeric port
    except ValueError:
        return result("configuration", "failed", "invalid_base_url", "base_url is not a valid URL")
    if url.scheme not in ("http", "https") or not url.hostname:
        return result("configuration", "failed", "invalid_base_url", "base_url must be an absolute http(s) URL")
    if doc["environment"] == "fixture" and url.hostname not in LOOPBACK_HOSTS:
        return result("configuration", "failed", "fixture_requires_loopback",
                      "Fixture connections may only reach a loopback provider")
    if url.scheme != "https" and url.hostname not in LOOPBACK_HOSTS:
        return result("configuration", "failed", "https_required", "Plain http is allowed only for loopback")
    if url.username or url.password or url.query or url.fragment:
        return result("configuration", "failed", "invalid_base_url", "base_url may not carry credentials or a query")
    return result("configuration", "passed", "ok", "Adapter, environment and base URL accepted")


def run_checks(doc: dict, adapter: AdapterDefinition | None, credential: str | None,
               transport: httpx.BaseTransport) -> tuple[list[dict], dict]:
    """Return (results, observed) where observed holds the provider account and scopes seen."""
    results, observed = [configuration(doc, adapter)], {"account_id": None, "scopes": None}
    guard = GetOnlyTransport(transport)

    def skip_rest(reason: str):
        done = {r["name"] for r in results}
        results.extend(result(n, "skipped", reason) for n in CHECKS if n not in done)
        return results, {**observed, "provider_calls": guard.calls, "methods": sorted(set(guard.methods))}

    if results[0]["status"] != "passed":
        return skip_rest("configuration_failed")
    if not credential:
        results.append(result("reachability", "skipped", "credential_missing"))
        results.append(result("authentication", "failed", "credential_missing",
                              "No server-provisioned credential is attached to this connection"))
        return skip_rest("credential_missing")
    base = doc["settings"]["base_url"].rstrip("/")
    timeout = doc["settings"].get("timeout_ms", 5000) / 1000
    with httpx.Client(base_url=base, transport=guard, timeout=timeout, follow_redirects=False,
                      headers={"Authorization": f"Bearer {credential}"}) as client:
        try:
            response = client.get("/v1/account")
        except httpx.HTTPError as exc:
            results.append(result("reachability", "failed", "unreachable", type(exc).__name__))
            return skip_rest("unreachable")
    results.append(result("reachability", "passed", "ok", f"HTTP {response.status_code}"))
    if response.status_code in (401, 403):
        results.append(result("authentication", "failed", "credential_rejected",
                              f"Provider refused the credential (HTTP {response.status_code})"))
        return skip_rest("authentication_failed")
    if response.status_code != 200:
        results.append(result("authentication", "failed", "unexpected_status",
                              f"Account endpoint returned HTTP {response.status_code}"))
        return skip_rest("authentication_failed")
    results.append(result("authentication", "passed", "ok", "Provider accepted the credential"))
    try:
        account = response.json()
    except ValueError:
        account = None
    if not (isinstance(account, dict) and isinstance(account.get("account_id"), str) and account["account_id"]
            and isinstance(account.get("scopes"), list) and all(isinstance(s, str) for s in account["scopes"])):
        results.append(result("schema", "failed", "invalid_account_document", "Account response has the wrong shape"))
        return skip_rest("schema_failed")
    if account.get("protocol") != adapter.protocol:
        results.append(result("schema", "failed", "protocol_mismatch",
                              f"Provider speaks {str(account.get('protocol'))[:40]!r}, adapter needs {adapter.protocol}"))
        return skip_rest("schema_failed")
    results.append(result("schema", "passed", "ok", f"Provider speaks {adapter.protocol}"))
    seen, scopes = account["account_id"][:128], frozenset(account["scopes"])
    observed.update(account_id=seen, scopes=sorted(scopes))
    expected = doc.get("expected_account_id") or (doc.get("account") or {}).get("id")
    if expected and expected != seen:
        results.append(result("account_match", "failed", "account_mismatch",
                              "The credential belongs to a different provider account than this connection",
                              expected=expected, observed=seen))
        return skip_rest("account_mismatch")
    results.append(result("account_match", "passed", "ok",
                          "Account matches" if expected else "First verified account recorded", observed=seen))
    missing = {c.capability: sorted(c.required_scopes - scopes) for c in adapter.capabilities
               if c.required_scopes - scopes}
    satisfied = [c.capability for c in adapter.capabilities if c.capability not in missing]
    results.append(result("scopes", "passed" if not missing else ("warning" if satisfied else "failed"),
                          "ok" if not missing else "scopes_missing",
                          "All adapter scopes granted" if not missing else "Some capabilities lack scopes",
                          granted=sorted(scopes), missing=missing))
    connector = HttpCommerceConnector(connector_config(doc), credential, transport=guard)
    try:
        results.append(sample_read(doc, connector, scopes))
        results.append(verifier(doc, connector, scopes))
    finally:
        connector._client.close()
    return results, {**observed, "provider_calls": guard.calls, "methods": sorted(set(guard.methods))}


def sample_read(doc: dict, connector: HttpCommerceConnector, scopes: frozenset[str]) -> dict:
    if not scopes & {"orders:read", "products:read"}:
        return result("sample_read", "skipped", "scope_missing", "Neither orders:read nor products:read is granted")
    done, extra = [], {}
    if "orders:read" in scopes:
        failure = _sample_order(doc, connector)
        if isinstance(failure, dict):
            return failure
        done.append("own order read; other customer denied")
        extra["order_status"] = failure
    if "products:read" in scopes:
        try:
            connector.search_products(CommerceContext(doc["tenant_id"], None), ProductQuery(""))
        except InvalidEvidence:
            return result("sample_read", "failed", "invalid_product_schema", "Product list failed typed validation")
        except ConnectorError as exc:
            return result("sample_read", "failed", "sample_read_unavailable", type(exc).__name__)
        done.append("products listed")
    return result("sample_read", "passed", "ok", "; ".join(done).capitalize(), **extra)


def _sample_order(doc: dict, connector: HttpCommerceConnector) -> dict | str:
    """The failed result, or the test order's status when the owner can read it and another customer cannot."""
    resources = doc["test_resources"]
    try:
        own = connector.get_order(CommerceContext(doc["tenant_id"], resources["customer_id"]), resources["order_id"])
    except InvalidEvidence:
        return result("sample_read", "failed", "invalid_order_schema", "Order evidence failed typed validation")
    except ConnectorError as exc:
        return result("sample_read", "failed", "sample_read_unavailable", type(exc).__name__)
    if own is None:
        return result("sample_read", "failed", "sample_order_not_found", "The test customer's order was not found")
    try:
        foreign = connector.get_order(CommerceContext(doc["tenant_id"], resources["denied_customer_id"]),
                                      resources["order_id"])
    except InvalidEvidence:
        return result("sample_read", "failed", "cross_customer_not_denied",
                      "Provider returned the order to a different customer")
    except ConnectorError as exc:
        return result("sample_read", "failed", "sample_read_unavailable", type(exc).__name__)
    if foreign is not None:
        return result("sample_read", "failed", "cross_customer_not_denied",
                      "Provider returned the order to a different customer")
    return own.status


def verifier(doc: dict, connector: HttpCommerceConnector, scopes: frozenset[str]) -> dict:
    if not doc["settings"].get("lookup_by_operation"):
        return result("verifier", "skipped", "verification_not_declared",
                      "lookup_by_operation is not declared; writes stay disabled")
    if "orders:read" not in scopes:
        return result("verifier", "skipped", "scope_missing", "orders:read is not granted")
    probe = "op_conncheck_" + uuid4().hex
    try:
        found = connector.find_return(CommerceContext(doc["tenant_id"], doc["test_resources"]["customer_id"]), probe)
    except ConnectorError as exc:
        return result("verifier", "failed", "verifier_unavailable", type(exc).__name__)
    if found is not None:
        return result("verifier", "failed", "verifier_untrustworthy", "Lookup of an unused key returned a record")
    return result("verifier", "passed", "ok", "Lookup by operation key returns authoritative absence")


def by_name(run: dict | None) -> dict[str, dict]:
    return {r["name"]: r for r in (run or {}).get("results", [])}


def readiness(doc: dict, adapter: AdapterDefinition | None, run: dict | None) -> list[dict]:
    """Per-capability state: unavailable | needs_scope | write_disabled | needs_mapping | enabled."""
    checks = by_name(run)
    out = []
    for contract in (adapter.capabilities if adapter else ()):
        cap = contract.capability
        binding = doc["bindings"].get(cap, {})
        published = binding.get("status") == "published"

        def state(value, reason):
            out.append({"capability": cap, "read_only": contract.read_only, "state": value, "reason": reason,
                        "published": published, "published_revision": binding.get("revision"),
                        "test_only": doc["environment"] != "live"})

        missing = (checks.get("scopes") or {}).get("missing", {}).get(cap)
        if doc["state"] == "disconnected":
            state("unavailable", "connection_disconnected")
        elif run is None or run.get("connection_revision") != doc["revision"]:
            state("unavailable", "checks_not_run_for_revision")
        elif doc["state"] != "connected":
            state("unavailable", doc.get("state_reason") or doc["state"])
        elif missing:
            state("needs_scope", "missing:" + ",".join(missing))
        elif checks["sample_read"]["status"] != "passed":
            state("unavailable", "sample_read_" + checks["sample_read"]["code"])
        elif not contract.read_only and doc["source"] != "operator_declared":
            state("write_disabled", "spec_derived_writes_refused")
        elif not contract.read_only and not doc["settings"].get("idempotent_writes"):
            state("write_disabled", "idempotent_writes_not_declared")
        elif not contract.read_only and checks["verifier"]["status"] != "passed":
            state("write_disabled", "verification_unsupported")
        elif not published:
            state("needs_mapping", "awaiting_reviewed_publication")
        elif binding.get("revision") != doc["revision"]:
            state("needs_mapping", "publication_stale_revision")
        else:
            state("enabled", "published")
    return out
