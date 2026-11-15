"""Isolated local acceptance scenarios; fixture sessions are not a browser OIDC test."""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4


def _now():
    return datetime.now(timezone.utc).isoformat()


def _check(condition, message):
    if not condition:
        raise AssertionError(message)


def _case(cases, emit, case_id, label, action):
    result = {"id": case_id, "label": label, "status": "running", "duration_ms": 0,
              "summary": "Checking actual gateway and merchant state", "evidence": {}}
    emit(dict(result))
    start = time.monotonic()
    try:
        evidence = action()
        result.update(status="passed", summary="Verified against actual service state", evidence=evidence or {})
    except Exception as exc:
        result.update(status="failed", summary=str(exc) if isinstance(exc, AssertionError) else
                      f"Scenario could not complete ({type(exc).__name__})", evidence={"error_type": type(exc).__name__})
    result["duration_ms"] = round((time.monotonic() - start) * 1000)
    cases.append(result)
    emit(dict(result))


def run_scenarios(owner_dsn, app_dsn, emit):
    """Run fresh PostgreSQL/HTTP merchant cases and return only non-secret fixture evidence.

    The caller must be a local authenticated operator. The owner DSN is used only
    to create/drop this function's unique database, migrate it and seed fixture
    accounts. No existing database or merchant fixture is reset.
    """
    import httpx
    import psycopg
    from psycopg import conninfo, sql
    from psycopg_pool import ConnectionPool
    from fastapi.testclient import TestClient
    from gateway.app import create_app
    from gateway.config import Settings
    from gateway.identity.runtime import CUSTOMER_COOKIE, OPERATOR_COOKIE, IdentityRuntime, IdentitySettings, secret_hash
    from gateway.identity.store import SQLIdentityStore
    from gateway.persistence.grants import PostgresGrantStore
    from gateway.persistence.migrate import migrate

    report = {"started_at": _now(), "finished_at": None, "auth_mode": "fixture_sessions_not_browser_oidc",
              "cases": [], "metrics": {}, "business": {"products": [], "orders": [], "returns": []},
              "summary": {"passed": 0, "failed": 0, "total": 0}}
    name = "afi_scenario_" + uuid4().hex[:16]
    report["isolation_id"] = name
    created = False
    try:
        with ExitStack() as stack:
            with psycopg.connect(owner_dsn, autocommit=True) as connection:
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                created = True
            owner = conninfo.make_conninfo(owner_dsn, dbname=name)
            application = conninfo.make_conninfo(app_dsn, dbname=name)
            migrate(owner)
            app_role = conninfo.conninfo_to_dict(application)["user"]
            with psycopg.connect(owner, autocommit=True) as connection:
                connection.execute(sql.SQL("GRANT afi_app TO {}").format(sql.Identifier(app_role)))
            directory = Path(stack.enter_context(TemporaryDirectory(prefix="afi-scenarios-")))
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            token, admin_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            process = subprocess.Popen([sys.executable, "-m", "gateway.commerce.fake_provider", "--port", str(port),
                                        "--db", str(directory / "merchant.db"), "--tenant-token", "maison_demo=" + token,
                                        "--tenant-token", "other_demo=" + token + "other", "--admin-token", admin_token],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def stop_provider():
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            stack.callback(stop_provider)
            admin = stack.enter_context(httpx.Client(base_url=base, headers={"Authorization": "Bearer " + admin_token},
                                                     timeout=5, trust_env=False))
            deadline = time.monotonic() + 15
            while True:
                try:
                    if admin.get("/_admin/stats").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Independent fixture merchant did not start")
                time.sleep(.05)
            variable = "AFI_SCENARIO_" + uuid4().hex.upper()
            profiles = directory / "companies"
            profiles.mkdir()
            for tenant in ("maison_demo", "other_demo"):
                profile = {"tenant_id": tenant, "display_name": "Isolated local test business", "environment": "sandbox",
                           "currency": "USD", "capabilities": ["products.search", "orders.track", "returns.create"],
                           "connectors": [{"id": "oms", "kind": "http", "provider": "Independent scenario merchant",
                                           "roles": ["read", "write", "verify"], "credential_ref": variable + tenant.upper(),
                                           "settings": {"base_url": base, "timeout_ms": 300, "idempotent_writes": True,
                                                        "lookup_by_operation": True}}],
                           "bindings": {"read": "oms", "write": "oms", "verify": "oms"}}
                (profiles / (tenant + ".json")).write_text(json.dumps(profile))
                os.environ[variable + tenant.upper()] = token + ("other" if tenant == "other_demo" else "")
                stack.callback(os.environ.pop, variable + tenant.upper(), None)
            identity_pool = stack.enter_context(ConnectionPool(application, min_size=1, max_size=3))
            identity = IdentityRuntime(IdentitySettings(issuer="https://fixture-issuer.test", client_id="afi-scenarios",
                                                        public_origin="https://afi.test"), None,
                                       SQLIdentityStore(identity_pool), PostgresGrantStore(identity_pool))
            app = create_app(settings=Settings(db_path=":memory:", demo=True, database_url=application,
                migration_database_url=owner, company_config=str(profiles), mcp_enabled=True,
                worker_poll_seconds=0, cache_ttl_seconds=1, log_access=False), identity_runtime=identity)
            stack.callback(app.state.engine.store.pool.close)
            for tenant in ("maison_demo", "other_demo"):
                stack.callback(app.state.registry.tenant(tenant).reader("products.search").close)
            customer_sid, operator_sid, other_sid = (secrets.token_urlsafe(40) for _ in range(3))
            with ConnectionPool(owner, min_size=1, max_size=1) as pool:
                store = SQLIdentityStore(pool)
                issuer = identity.settings.issuer
                store.put_account(issuer, "fixture-operator", "operator", "maison_demo",
                                  permissions=["viewer", "reviewer", "policy_editor"])
                store.put_account(issuer, "fixture-customer", "customer", "maison_demo", customer_id="cus_alice")
                store.put_account(issuer, "fixture-other-customer", "customer", "other_demo", customer_id="cus_bob")
                store.put_client("maison_demo", "scenario-assistant", "Scenario assistant",
                                 ["products.search", "orders.track", "returns.create"])
                store.put_client("other_demo", "scenario-assistant", "Other tenant's assistant", ["products.search"])
                now = int(time.time())
                for role, sid in (("operator", operator_sid), ("customer", customer_sid)):
                    store.create_session(secret_hash(sid), issuer, "fixture-" + role, role,
                                         "csrf-" + role, now, now + 3600)
                store.create_session(secret_hash(other_sid), issuer, "fixture-other-customer", "customer",
                                     "csrf-other", now, now + 3600)
            client = stack.enter_context(TestClient(app, base_url="https://afi.test"))
            client.cookies.set(OPERATOR_COOKIE, operator_sid, domain="afi.test", path="/")
            client.cookies.set(CUSTOMER_COOKIE, customer_sid, domain="afi.test", path="/")
            agent = {}
            def consent():
                response = client.post("/v1/delegations", headers={"Origin": "https://afi.test", "X-CSRF-Token": "csrf-customer",
                    "Idempotency-Key": uuid4().hex}, json={"client_id": "scenario-assistant", "scopes": [
                    "products.search", "orders.track", "returns.create"], "allowed_resources": ["order:ord_1001", "order:ord_1004"],
                    "expires_in_seconds": 3600, "confirmed": True, "consent_version": "afi-v1"})
                _check(response.status_code == 200, "Customer consent must issue a scoped grant")
                data = response.json()
                agent.update(token=data["agent_token"], grant=data["grant"]["id"])
            consent()
            def submit(capability, inputs, key=None):
                return client.post("/v1/intents", headers={"Authorization": "Bearer " + agent["token"],
                    "Idempotency-Key": key or uuid4().hex}, json={"capability": capability, "input": inputs})
            def status(intent):
                return client.get("/v1/intents/" + intent, headers={"Authorization": "Bearer " + agent["token"]}).raise_for_status().json()
            def approve(doc):
                response = client.post("/v1/intents/" + doc["id"] + "/approval", headers={"Origin": "https://afi.test",
                    "X-CSRF-Token": "csrf-operator"}, json={"decision": "approve", "plan_hash": doc["approval"]["plan_hash"]})
                _check(response.status_code == 200, "The exact plan must accept operator approval")
            def revoke():
                response = client.delete("/v1/delegations/" + agent["grant"], headers={"Origin": "https://afi.test",
                    "X-CSRF-Token": "csrf-customer"})
                _check(response.status_code == 200, "Customer must be able to revoke their grant")
            def stats():
                return admin.get("/_admin/stats").raise_for_status().json()["calls"]
            def effects():
                return admin.get("/_admin/returns").raise_for_status().json()
            def fault(operation, mode, **extra):
                admin.post("/_admin/faults", json={"operation": operation, "mode": mode, **extra}).raise_for_status()
            def drive():
                app.state.worker.dispatch_once()
                app.state.worker.verify_once()
            def mcp_discovery():
                import httpx2
                from mcp import Client
                from mcp.client.streamable_http import streamable_http_client
                async def check():
                    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers={
                        "Authorization": "Bearer " + agent["token"]}) as http:
                        async with Client(streamable_http_client("https://afi.test/mcp/", http_client=http)) as mcp:
                            tools = await mcp.list_tools()
                            caps = await mcp.call_tool("afi_capabilities", {})
                            _check(not caps.is_error, "Delegated MCP discovery must succeed")
                            read = await mcp.call_tool("afi_request", {"request": {"capability": "orders.track",
                                "input": {"order_id": "ord_1001"}}, "idempotency_key": uuid4().hex})
                            _check(not read.is_error and read.structured_content["status"] == "succeeded",
                                   "A real MCP client must complete a delegated order read")
                            return {"tools": [t.name for t in tools.tools], "intent_id": read.structured_content["id"],
                                    "verification": read.structured_content["receipt"]["verification"]}
                return client.portal.call(check)
            _case(report["cases"], emit, "mcp", "Delegation and MCP request", mcp_discovery)

            def cache():
                before = stats()["search_products"]
                first = submit("products.search", {"query": "serum"}).raise_for_status().json()
                second = submit("products.search", {"query": "serum"}).raise_for_status().json()
                after = stats()["search_products"]
                _check(first["receipt"]["verification"] == "authoritative_read", "First product read must reach the merchant")
                _check(second["receipt"]["verification"] == "cached_read", "Equivalent fresh intent must use scoped cache")
                _check(first["id"] != second["id"] and after - before == 1, "Cache must avoid a product provider call, not replay an intent")
                return {"first_intent_id": first["id"], "cached_intent_id": second["id"], "provider_calls": after - before,
                        "cache_hits": 1, "cache_misses": 1, "ttl_seconds": 1}
            _case(report["cases"], emit, "cache", "Cold read and cache hit", cache)
            def expiry():
                before = stats()["search_products"]
                time.sleep(1.1)
                doc = submit("products.search", {"query": "serum"}).raise_for_status().json()
                after = stats()["search_products"]
                _check(doc["receipt"]["verification"] == "authoritative_read" and after - before == 1,
                       "Expired cache must refresh from the independent merchant")
                return {"intent_id": doc["id"], "provider_calls": after - before, "verification": doc["receipt"]["verification"]}
            _case(report["cases"], emit, "cache_expiry", "Cache expiry and refresh", expiry)
            def isolation():
                before = len(effects())
                other = submit("orders.track", {"order_id": "ord_1003"})
                _check(other.status_code in (403, 404), "Order outside delegated resources must not disclose data")
                _check(client.get("/v1/capabilities", headers={"Authorization": "Bearer demo-agent-key"}).status_code == 401,
                       "Fixture demo keys must not bypass delegated identity")
                _check(len(effects()) == before, "Denied access must not cause a merchant write")
                own_catalog = submit("products.search", {"query": ""}).raise_for_status().json()
                client.cookies.set(CUSTOMER_COOKIE, other_sid, domain="afi.test", path="/")
                try:
                    consent_response = client.post("/v1/delegations", headers={"Origin": "https://afi.test",
                        "X-CSRF-Token": "csrf-other", "Idempotency-Key": uuid4().hex}, json={
                        "client_id": "scenario-assistant", "scopes": ["products.search"],
                        "expires_in_seconds": 3600, "confirmed": True, "consent_version": "afi-v1"})
                    _check(consent_response.status_code == 200, "Other tenant must use its own customer consent")
                    other_token = consent_response.json()["agent_token"]
                finally:
                    client.cookies.set(CUSTOMER_COOKIE, customer_sid, domain="afi.test", path="/")
                other_catalog = client.post("/v1/intents", headers={"Authorization": "Bearer " + other_token,
                    "Idempotency-Key": uuid4().hex}, json={"capability": "products.search", "input": {"query": ""}}).raise_for_status().json()
                expected = admin.get("/_admin/snapshot", params={"tenant_id": "other_demo"}).raise_for_status().json()["products"]
                _check({p["id"] for p in other_catalog["result"]["products"]} == {p["id"] for p in expected},
                       "Another tenant's identical query must return only that tenant's authoritative catalog")
                _check(other_catalog["receipt"]["verification"] == "authoritative_read",
                       "A cache warmed by one tenant must not satisfy another tenant's request")
                foreign_intent = client.get("/v1/intents/" + own_catalog["id"], headers={"Authorization": "Bearer " + other_token})
                _check(foreign_intent.status_code == 404, "A tenant must not read another tenant's intent")
                return {"unauthorized_order_status": other.status_code, "demo_key_status": 401, "new_provider_writes": 0,
                        "other_tenant_cache_hit": False, "cross_tenant_intent_status": foreign_intent.status_code}
            _case(report["cases"], emit, "isolation", "Resource and tenant isolation", isolation)
            def unavailable():
                fault("search_products", "unavailable")
                response = submit("products.search", {"query": "unique-failure-query"})
                _check(response.status_code == 503, "Provider outage must be visible, not reported as successful")
                return {"http_status": response.status_code, "error_code": response.json()["detail"]["code"]}
            _case(report["cases"], emit, "provider_failure", "Provider outage fails visibly", unavailable)
            def revoke_pending():
                before = len(effects())
                doc = submit("returns.create", {"order_id": "ord_1001", "reason": "Fixture revoked request"}).raise_for_status().json()
                _check(doc["status"] == "pending_approval", "A return must pause for exact operator approval")
                approve(doc)
                revoke()
                drive()
                settled = client.get("/v1/intents/" + doc["id"]).raise_for_status().json()
                _check(settled["status"] == "denied" and settled["error"]["code"] == "delegation_revoked",
                       "The worker must abort prepared work after rechecking revoked delegation")
                _check(len(effects()) == before, "Revocation before dispatch must prevent the external action")
                _check(client.get("/v1/capabilities", headers={"Authorization": "Bearer " + agent["token"]}).status_code == 403,
                       "Revoked agent key must be denied")
                consent()
                return {"intent_id": doc["id"], "provider_writes": 0, "revoked_key_status": 403, "operation_status": settled["status"],
                        "new_grant": "Fresh confirmed consent issued for remaining scenarios"}
            _case(report["cases"], emit, "revocation_pending", "Revocation stops a prepared action", revoke_pending)
            returned = {}
            def approval():
                before = len(effects())
                key = uuid4().hex
                doc = submit("returns.create", {"order_id": "ord_1001", "reason": "Fixture approved return"}, key).raise_for_status().json()
                _check(doc["status"] == "pending_approval" and len(effects()) == before, "No merchant effect is allowed before approval")
                approve(doc)
                drive()
                final = status(doc["id"])
                rows = effects()
                _check(final["status"] == "succeeded" and final["receipt"]["verification"] == "verified",
                       "Only authoritative readback can complete the return")
                _check(len(rows) == before + 1 and final["receipt"]["resource"]["return_id"] == rows[-1]["id"],
                       "Receipt must match exactly one independent merchant record")
                returned.update(id=doc["id"], key=key)
                return {"intent_id": doc["id"], "provider_writes": 1, "receipt": final["receipt"],
                        "events": final["events"]}
            _case(report["cases"], emit, "approval", "Approval, execution and verified receipt", approval)
            def replay():
                _check(bool(returned), "Approved return is required for the replay scenario")
                before = len(effects())
                doc = submit("returns.create", {"order_id": "ord_1001", "reason": "Fixture approved return"}, returned["key"]).raise_for_status().json()
                changed = submit("returns.create", {"order_id": "ord_1001", "reason": "Changed payload"}, returned["key"])
                _check(doc["id"] == returned["id"] and len(effects()) == before, "Same request key must not create another return")
                _check(changed.status_code == 409, "Changed payload under the same request key must conflict")
                return {"intent_id": doc["id"], "additional_provider_writes": 0, "changed_payload_status": 409}
            _case(report["cases"], emit, "idempotency", "Replay and conflicting idempotency key", replay)
            def ambiguous():
                before = len(effects())
                doc = submit("returns.create", {"order_id": "ord_1004", "reason": "Fixture lost response"}).raise_for_status().json()
                _check(doc["status"] == "pending_approval", "Ambiguous-write fixture must first require approval")
                approve(doc)
                fault("create_return", "commit_then_timeout", delay_seconds=.6)
                app.state.worker.dispatch_once()
                pending = status(doc["id"])
                _check(pending["status"] == "verification_pending" and len(effects()) == before + 1,
                       "A lost response must remain uncertain while one merchant action exists")
                reconciled = client.post("/v1/intents/" + doc["id"] + "/reconcile", json={}, headers={
                    "Origin": "https://afi.test", "X-CSRF-Token": "csrf-operator"}).raise_for_status().json()
                _check(reconciled["status"] == "succeeded" and len(effects()) == before + 1,
                       "Reconciliation must verify the existing action without repeating it")
                return {"intent_id": doc["id"], "status_after_lost_response": pending["status"], "provider_writes": 1,
                        "receipt": reconciled["receipt"], "events": reconciled["events"]}
            _case(report["cases"], emit, "ambiguous_write", "Lost write response and reconciliation", ambiguous)
            def final_revocation():
                submit("products.search", {"query": "revocation-warm"}).raise_for_status()
                revoke()
                response = submit("products.search", {"query": "revocation-warm"})
                _check(response.status_code == 403, "Revocation must block a read even when its result is cached")
                protocol = client.post("/mcp/", headers={"Authorization": "Bearer " + agent["token"]},
                                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                _check(protocol.status_code == 403, "Revoked authority must also be refused by the MCP transport")
                return {"http_status": response.status_code, "mcp_http_status": protocol.status_code,
                        "cached_data_disclosed": False}
            _case(report["cases"], emit, "revocation_cache", "Revocation blocks cached reads", final_revocation)
            call_counts = stats()
            gateway_metrics = client.get("/v1/metrics").raise_for_status().json()
            report["metrics"] = {"provider_calls": sum(call_counts.values()), "provider_call_counts": call_counts,
                                 "cache_hits": gateway_metrics["cache_hits"], "cache_misses": gateway_metrics["cache_misses"],
                                 "provider_writes": len(effects()), "gateway": gateway_metrics}
            report["business"] = admin.get("/_admin/snapshot", params={"tenant_id": "maison_demo"}).raise_for_status().json()
    except Exception as exc:
        _case(report["cases"], emit, "setup", "Scenario environment", lambda: (_ for _ in ()).throw(exc))
    finally:
        if created:
            try:
                with psycopg.connect(owner_dsn, autocommit=True) as connection:
                    connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
            except Exception:
                _case(report["cases"], emit, "cleanup", "Isolated database cleanup",
                      lambda: _check(False, "The temporary scenario database could not be removed"))
    report["finished_at"] = _now()
    report["summary"] = {"passed": sum(c["status"] == "passed" for c in report["cases"]),
                         "failed": sum(c["status"] == "failed" for c in report["cases"]), "total": len(report["cases"])}
    return report
