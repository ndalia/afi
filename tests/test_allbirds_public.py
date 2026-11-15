"""The real public connector never invents private inventory or acquires write authority."""
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from gateway.commerce.allbirds_public import AllbirdsPublicConnector, public_fetch, MAX_BODY
from gateway.commerce.contract import (CommerceContext, ConnectorError, InvalidEvidence, KnownRejection,
                                       ProductQuery, ReturnWriter)
from gateway.commerce.registry import ConnectorConfigError
from gateway.company import ConnectorConfig
from gateway.websites.inspection import FetchResponse


CTX = CommerceContext('public_test', 'local_test_customer')


def spec(**changes):
    return ConnectorConfig(**{'id': 'allbirds', 'kind': 'allbirds_public', 'provider': 'Allbirds public catalog',
                             'roles': ('read',), **changes})


def reply(value, status=200, truncated=False):
    return FetchResponse(status, {'content-type': 'application/json'}, json.dumps(value).encode(), truncated)


def product(**changes):
    return {'id': 123, 'title': 'Public Runner', 'price': '110.00', 'handle': 'public-runner',
            'available': True, 'body': '<p>Do not copy full product description</p>', **changes}


class AllbirdsPublicTests(unittest.TestCase):
    def connector(self, rows=None, currency='USD'):
        calls = []
        def fetch(path, deadline):
            calls.append(path)
            if path == '/cart.js':
                return reply({'currency': currency, 'token': 'anonymous-cart-token-not-retained'})
            return reply({'resources': {'results': {'products': [product()] if rows is None else rows}}})
        return AllbirdsPublicConnector(spec(), fetch=fetch), calls

    def test_fixed_public_search_maps_verified_currency_exact_money_and_unknown_inventory(self):
        connector, calls = self.connector()
        rows = connector.search_products(CTX, ProductQuery('runner'))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].price_cents, 11000)
        self.assertEqual(rows[0].currency, 'USD')
        self.assertIsNone(rows[0].inventory)
        self.assertEqual(rows[0].description, '')
        self.assertEqual(connector.source_links, {'123': 'https://www.allbirds.com/products/public-runner'})
        self.assertEqual(connector.network_attempts, 2)
        self.assertEqual(calls[0], '/cart.js')
        search = urlsplit(calls[1])
        self.assertEqual(search.path, '/search/suggest.json')
        self.assertEqual(parse_qs(search.query), {'q': ['runner'], 'resources[type]': ['product'], 'resources[limit]': ['5']})
        self.assertFalse(isinstance(connector, ReturnWriter))

    def test_connector_configuration_cannot_add_credentials_urls_or_write_roles(self):
        for config, credential in ((spec(roles=('read', 'write')), None),
                                   (spec(roles=('write',)), None),
                                   (spec(credential_ref='SECRET'), None),
                                   (spec(), 'secret'),
                                   (spec(settings={'base_url': 'https://other.example'}), None)):
            with self.subTest(config=config, credential=credential), self.assertRaises(ConnectorConfigError):
                AllbirdsPublicConnector(config, credential)

    def test_private_order_operations_and_invalid_searches_send_nothing(self):
        connector, calls = self.connector()
        for text in ('', 'a' * 121, 'hello\nworld'):
            with self.subTest(text=text), self.assertRaises(KnownRejection):
                connector.search_products(CTX, ProductQuery(text))
        for operation in (connector.get_order, connector.order_evidence):
            with self.assertRaises(KnownRejection):
                operation(CTX, 'private-order')
        self.assertEqual(calls, [])

    def test_currency_is_verified_before_search_not_guessed_from_domain(self):
        for currency in (None, 'EUR', '', {'active': 'USD'}):
            connector, calls = self.connector(currency=currency)
            with self.subTest(currency=currency), self.assertRaises(InvalidEvidence):
                connector.search_products(CTX, ProductQuery('runner'))
            self.assertEqual(calls, ['/cart.js'])

    def test_errors_redirects_oversized_and_invalid_json_fail_closed(self):
        values = [reply({}, status=302), reply({}, status=401), reply({}, status=429), reply({}, status=503),
                  reply({}, truncated=True), FetchResponse(200, {}, b'x' * (MAX_BODY + 1)),
                  FetchResponse(200, {}, b'<html>challenge</html>'), reply([])]
        for value in values:
            connector = AllbirdsPublicConnector(spec(), fetch=lambda *_: value)
            with self.subTest(value=value.status), self.assertRaises(ConnectorError):
                connector.search_products(CTX, ProductQuery('runner'))
            self.assertEqual(connector.network_attempts, 1)

    def test_malformed_prices_identities_and_results_are_not_published(self):
        rows = [[product(price=value)] for value in ('NaN', '-1', '1.001', 'Infinity', '99999999999999999999999', '1e999999999')]
        rows += [[product(id=True)], [product(handle='../private')], [product(handle='other.example/product')],
                 [product(), product()], [product()] * 6]
        for values in rows:
            connector, _ = self.connector(rows=values)
            with self.subTest(rows=values), self.assertRaises(InvalidEvidence):
                connector.search_products(CTX, ProductQuery('runner'))
            self.assertEqual(connector.source_links, {})

    def test_price_filter_does_not_claim_missing_inventory_or_fetch_another_page(self):
        connector, _ = self.connector(rows=[product(id=1, price='0.01', handle='one'),
                                          product(id=2, price='1.10', handle='two')])
        rows = connector.search_products(CTX, ProductQuery('runner', max_price_cents=1))
        self.assertEqual([row.id for row in rows], ['1'])
        self.assertEqual(connector.source_links, {'1': 'https://www.allbirds.com/products/one'})
        self.assertEqual(connector.network_attempts, 2)

    def test_pinned_transport_never_sends_or_reuses_cookies_or_authorization(self):
        sent, closed = [], []
        class Response:
            status = 200
            def getheaders(self):
                return [('Content-Type', 'application/json'), ('Set-Cookie', 'secret=not-reused')]
            def read(self, size):
                return b'{"currency":"USD"}'
            def close(self):
                closed.append('response')
        class Connection:
            def __init__(self, target, **kwargs):
                self.target = target
            def request(self, method, path, headers):
                sent.append((method, path, headers, self.target))
            def getresponse(self):
                return Response()
            def close(self):
                closed.append('connection')
        with patch('gateway.commerce.allbirds_public._resolve', return_value=('93.184.216.34',)), patch(
                'gateway.commerce.allbirds_public.PinnedHTTPSConnection', Connection):
            public_fetch('/cart.js', 999999999)
            public_fetch('/search/suggest.json?q=runner', 999999999)
        self.assertEqual(len(sent), 2)
        for method, path, headers, target in sent:
            self.assertEqual(method, 'GET')
            self.assertEqual(target.hostname, 'www.allbirds.com')
            self.assertEqual(target.ip, '93.184.216.34')
            self.assertNotIn('Cookie', headers)
            self.assertNotIn('Authorization', headers)
            self.assertEqual(headers['Accept-Encoding'], 'identity')
        self.assertEqual(closed.count('connection'), 2)
        self.assertEqual(closed.count('response'), 2)
        with self.assertRaises(KnownRejection):
            public_fetch('/checkout', 999999999)


class PublicProfileTests(unittest.TestCase):
    def test_public_catalog_is_credential_free_but_cannot_publish_private_capabilities(self):
        from gateway.company import CompanyProfile
        from pydantic import ValidationError
        profile = {'tenant_id': 'public_test', 'display_name': 'Unaffiliated public test', 'environment': 'live',
                   'capabilities': ['products.search'], 'connectors': [spec().model_dump()], 'bindings': {'read': 'allbirds'}}
        parsed = CompanyProfile.model_validate(profile)
        self.assertEqual(parsed.available_capabilities(environ={}), frozenset({'products.search'}))
        with self.assertRaises(ValidationError):
            CompanyProfile.model_validate({**profile, 'capabilities': ['orders.track']})
