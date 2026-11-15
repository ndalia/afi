"""Public catalog acceptance uses mocked HTTP payloads, never a live merchant in unit tests."""
import importlib.util
import json
from unittest import skipUnless
from unittest.mock import patch

from gateway.public_scenario import run_public_catalog
from tests.persistence.support import PostgresTestCase, requires_postgres


@requires_postgres
@skipUnless(all(importlib.util.find_spec(name) for name in ('authlib', 'mcp', 'httpx2')),
            'install the identity and MCP extras')
class PublicCatalogAcceptanceTests(PostgresTestCase):
    def test_real_gateway_path_proves_cache_and_blocks_private_capabilities(self):
        from gateway.websites.inspection import FetchResponse
        calls = []
        def fetch(path, deadline):
            calls.append(path)
            data = ({'currency': 'USD'} if path == '/cart.js' else {
                'resources': {'results': {'products': [
                    {'id': 42, 'title': 'Fixture public shoe', 'handle': 'fixture-public-shoe', 'price': '17.99'}]}}})
            return FetchResponse(200, {'content-type': 'application/json'}, json.dumps(data).encode())
        updates = []
        with patch('gateway.commerce.allbirds_public.public_fetch', side_effect=fetch):
            report = run_public_catalog(self.owner_url, self.app_url, updates.append)
        self.assertEqual(report['summary'], {'total': 3, 'passed': 3, 'failed': 0}, report['cases'])
        self.assertEqual(len(calls), 2)
        self.assertEqual(report['metrics'], {'network_reads': 2, 'cache_hits': 1, 'cache_misses': 1, 'provider_writes': 0})
        self.assertEqual(report['business']['products'][0]['inventory'], None)
        self.assertEqual(report['business']['products'][0]['price_cents'], 1799)
        self.assertEqual(report['source']['source_links'], {'42': 'https://www.allbirds.com/products/fixture-public-shoe'})
        self.assertEqual(report['source']['affiliation'], 'none')
        self.assertFalse(report['source']['private_access'])
        self.assertFalse(report['source']['write_ready'])
        self.assertNotIn('afi_agent_', json.dumps(report))
        self.assertEqual(len(updates), 6)
        self.assertEqual(report['cases'][2]['evidence']['http_statuses'], {'orders.track': 403, 'returns.create': 403})
        with self.owner() as connection:
            self.assertFalse(connection.execute('SELECT 1 FROM pg_database WHERE datname=%s', (report['isolation_id'],)).fetchone())

    def test_public_outage_fails_without_fictional_catalog_fallback(self):
        with patch('gateway.commerce.allbirds_public.public_fetch', side_effect=OSError('do-not-expose-secret')):
            report = run_public_catalog(self.owner_url, self.app_url, lambda update: None)
        self.assertEqual(report['summary'], {'total': 3, 'passed': 1, 'failed': 2}, report['cases'])
        self.assertEqual(report['business']['products'], [])
        self.assertEqual(report['metrics']['provider_writes'], 0)
        self.assertEqual(report['metrics']['cache_hits'], 0)
        self.assertNotIn('do-not-expose-secret', json.dumps(report))
        with self.owner() as connection:
            self.assertFalse(connection.execute('SELECT 1 FROM pg_database WHERE datname=%s', (report['isolation_id'],)).fetchone())
