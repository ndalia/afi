"""Live public catalog acceptance checks; no Allbirds account or private authority."""
from contextlib import ExitStack
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from .lab_scenarios import _case, _check, _now


def run_public_catalog(owner_dsn, app_dsn, emit):
    """Exercise AFI's actual MCP/cache path using only the fixed public connector.

    The caller authenticates the local operator. Seeded customer sessions express
    local test authority only, never membership of an Allbirds customer account.
    """
    import httpx2
    import psycopg
    from psycopg import conninfo, sql
    from psycopg_pool import ConnectionPool
    from fastapi.testclient import TestClient
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from .app import create_app
    from .config import Settings
    from .identity.runtime import CUSTOMER_COOKIE, IdentityRuntime, IdentitySettings, secret_hash
    from .identity.store import SQLIdentityStore
    from .persistence.grants import PostgresGrantStore
    from .persistence.migrate import migrate

    source = {'company': 'Allbirds', 'origin': 'https://www.allbirds.com', 'query': 'runner',
              'source_links': {}, 'real_public_data': True, 'affiliation': 'none',
              'private_access': False, 'write_ready': False,
              'authority': 'Local fixture identity; no Allbirds customer account is connected'}
    report = {'started_at': _now(), 'finished_at': None, 'auth_mode': 'fixture_sessions_not_browser_oidc',
              'cases': [], 'summary': {'passed': 0, 'failed': 0, 'total': 0}, 'source': source,
              'business': {'products': [], 'orders': [], 'returns': []},
              'metrics': {'network_reads': 0, 'cache_hits': 0, 'cache_misses': 0, 'provider_writes': 0}}
    name = 'afi_public_' + uuid4().hex[:16]
    report['isolation_id'] = name
    created = False
    try:
        with ExitStack() as stack:
            with psycopg.connect(owner_dsn, autocommit=True) as connection:
                connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
                created = True
            owner = conninfo.make_conninfo(owner_dsn, dbname=name)
            application = conninfo.make_conninfo(app_dsn, dbname=name)
            migrate(owner)
            with psycopg.connect(owner, autocommit=True) as connection:
                role = conninfo.conninfo_to_dict(application)['user']
                connection.execute(sql.SQL('GRANT afi_app TO {}').format(sql.Identifier(role)))
            directory = Path(stack.enter_context(TemporaryDirectory(prefix='afi-public-')))
            profile = directory / 'company.json'
            profile.write_text(json.dumps({
                'tenant_id': 'maison_demo', 'display_name': 'Allbirds public catalog — unaffiliated read-only test',
                'environment': 'live', 'currency': 'USD', 'capabilities': ['products.search'],
                'connectors': [{'id': 'public_catalog', 'kind': 'allbirds_public',
                                'provider': 'Allbirds public website (unaffiliated)', 'roles': ['read'], 'settings': {}}],
                'bindings': {'read': 'public_catalog'}}))
            pool = stack.enter_context(ConnectionPool(application, min_size=1, max_size=3))
            identity = IdentityRuntime(IdentitySettings(issuer='https://fixture-issuer.test', client_id='afi-public-test',
                                                        public_origin='https://afi.test'), None,
                                       SQLIdentityStore(pool), PostgresGrantStore(pool))
            app = create_app(settings=Settings(db_path=':memory:', demo=True, database_url=application,
                migration_database_url=owner, company_config=str(profile), mcp_enabled=True,
                worker_poll_seconds=0, cache_ttl_seconds=60, log_access=False), identity_runtime=identity)
            stack.callback(app.state.engine.store.pool.close)
            connector = app.state.registry.tenant('maison_demo').reader('products.search')
            stack.callback(connector.close)
            sid = secrets.token_urlsafe(40)
            with ConnectionPool(owner, min_size=1, max_size=1) as owner_pool:
                store = SQLIdentityStore(owner_pool)
                store.put_account(identity.settings.issuer, 'public-fixture-reader', 'customer', 'maison_demo',
                                  customer_id='public_fixture_reader')
                store.put_client('maison_demo', 'public-test-assistant', 'Local public catalog reader', ['products.search'])
                now = int(time.time())
                store.create_session(secret_hash(sid), identity.settings.issuer, 'public-fixture-reader', 'customer',
                                     'public-test-csrf', now, now + 3600)
            client = stack.enter_context(TestClient(app, base_url='https://afi.test'))
            client.cookies.set(CUSTOMER_COOKIE, sid, domain='afi.test', path='/')
            consent = client.post('/v1/delegations', headers={'Origin': 'https://afi.test',
                'X-CSRF-Token': 'public-test-csrf', 'Idempotency-Key': uuid4().hex}, json={
                'client_id': 'public-test-assistant', 'scopes': ['products.search'], 'allowed_resources': None,
                'expires_in_seconds': 600, 'confirmed': True, 'consent_version': 'afi-v1'})
            _check(consent.status_code == 200, 'Local public-read consent must succeed')
            token = consent.json()['agent_token']
            first = {}

            def mcp_request():
                async def execute():
                    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers={
                            'Authorization': 'Bearer ' + token}) as http:
                        async with Client(streamable_http_client('https://afi.test/mcp/', http_client=http)) as mcp:
                            result = await mcp.call_tool('afi_request', {'request': {
                                'capability': 'products.search', 'input': {'query': source['query']}},
                                'idempotency_key': uuid4().hex})
                            _check(not result.is_error, 'The live public catalog request failed; no mock fallback was used')
                            return result.structured_content
                return client.portal.call(execute)

            def live_read():
                doc = mcp_request()
                _check(doc['status'] == 'succeeded', 'The public catalog request must complete successfully')
                products = doc.get('result', {}).get('products', [])
                _check(bool(products), 'The live public query returned no products; no fixture data was substituted')
                _check(doc['receipt']['verification'] == 'authoritative_read', 'The first result must come from the public source')
                _check(connector.network_attempts == 2, 'The first read must perform only currency and product GETs')
                _check(all(p['inventory'] is None for p in products), 'Public stock quantity must remain unknown')
                first.update(doc)
                report['business']['products'] = products
                source['source_links'] = dict(connector.source_links)
                report['metrics']['cache_misses'] = 1
                return {'intent_id': doc['id'], 'product_count': len(products), 'network_reads': connector.network_attempts,
                        'receipt': doc['receipt'], 'products': products, 'source_links': source['source_links']}
            _case(report['cases'], emit, 'public_live_read', 'Live public catalog through MCP', live_read)

            def cached_read():
                _check(bool(first), 'A successful live read is required before checking the cache')
                before = connector.network_attempts
                doc = mcp_request()
                _check(doc['id'] != first['id'], 'Cache proof requires a distinct request, not idempotency replay')
                _check(doc['status'] == 'succeeded' and doc['receipt']['verification'] == 'cached_read',
                       'The equivalent second request must use AFI\'s scoped cache')
                _check(doc['result']['products'] == first['result']['products'] and connector.network_attempts == before,
                       'The cached request must avoid further public network reads')
                report['metrics']['cache_hits'] = 1
                return {'first_intent_id': first['id'], 'cached_intent_id': doc['id'], 'additional_network_reads': 0,
                        'receipt': doc['receipt'], 'ttl_seconds': 60}
            _case(report['cases'], emit, 'public_cache', 'Equivalent request uses AFI cache', cached_read)

            def private_denied():
                before = connector.network_attempts
                codes = {}
                for capability in ('orders.track', 'returns.create'):
                    response = client.post('/v1/intents', headers={'Authorization': 'Bearer ' + token,
                        'Idempotency-Key': uuid4().hex}, json={'capability': capability, 'input': {'order_id': 'not-an-account'}})
                    _check(response.status_code == 403, 'Public read credentials must not authorize private or write capabilities')
                    codes[capability] = response.status_code
                _check(connector.network_attempts == before, 'Denied private operations must cause no public source call')
                return {'http_statuses': codes, 'additional_network_reads': 0, 'provider_writes': 0,
                        'private_access': False}
            _case(report['cases'], emit, 'public_read_only', 'Private orders and writes remain blocked', private_denied)
            report['metrics']['network_reads'] = connector.network_attempts
    except Exception as exc:
        _case(report['cases'], emit, 'public_setup', 'Public integration setup', lambda: (_ for _ in ()).throw(exc))
    finally:
        if created:
            try:
                with psycopg.connect(owner_dsn, autocommit=True) as connection:
                    connection.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
            except Exception:
                _case(report['cases'], emit, 'public_cleanup', 'Public test database cleanup',
                      lambda: _check(False, 'The temporary public-test database could not be removed'))
    report['finished_at'] = _now()
    report['summary'] = {'total': len(report['cases']), 'passed': sum(c['status'] == 'passed' for c in report['cases']),
                         'failed': sum(c['status'] == 'failed' for c in report['cases'])}
    return report
