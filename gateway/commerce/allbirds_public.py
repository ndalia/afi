"""Unaffiliated, read-only integration with Allbirds' public US storefront.

Only two fixed public GET paths are used. No customer account, cookie, credential,
cart modification, order lookup or mutation is supported.
"""
from decimal import Decimal, DecimalException, InvalidOperation
import http.client
import json
import re
import socket
import time
from urllib.parse import urlencode

from .contract import (CommerceContext, ConnectorError, Guarantees, InvalidEvidence,
                       KnownRejection, Product, ProductQuery)
from .registry import ConnectorConfigError
from ..websites.inspection import (FetchResponse, PinnedHTTPSConnection, ResolvedTarget,
                                   WebsiteInspectionError, _resolve)

HOST = 'www.allbirds.com'
ORIGIN = 'https://' + HOST
MAX_BODY = 262_144
TOTAL_SECONDS = 12


def public_fetch(path, deadline):
    """Resolve once, reject private DNS answers, and pin the TLS connection."""
    if path != '/cart.js' and not path.startswith('/search/suggest.json?'):
        raise KnownRejection('Only public catalog reads are supported', code='public_catalog_only')
    addresses = _resolve(HOST, socket.getaddrinfo, deadline)
    target = ResolvedTarget(ORIGIN + path, HOST, addresses[0], path, addresses)
    connection = PinnedHTTPSConnection(target, timeout=5, deadline=deadline)
    response = None
    try:
        connection.request('GET', path, headers={
            'Host': HOST, 'Accept': 'application/json', 'Accept-Encoding': 'identity',
            'User-Agent': 'AFI-Public-Catalog/0.1', 'Connection': 'close'})
        response = connection.getresponse()
        headers = {key.lower(): value for key, value in response.getheaders()}
        if response.status != 200:
            return FetchResponse(response.status, headers, b'')
        if headers.get('content-encoding', 'identity').lower() not in ('', 'identity'):
            raise WebsiteInspectionError('unsupported_encoding', 'Unsupported public response encoding')
        body = response.read(MAX_BODY + 1)
        return FetchResponse(response.status, headers, body[:MAX_BODY], len(body) > MAX_BODY)
    finally:
        if response is not None:
            response.close()
        connection.close()


class AllbirdsPublicConnector:
    guarantees = Guarantees()

    def __init__(self, spec, credential=None, *, fetch=None):
        if set(spec.roles) != {'read'} or spec.credential_ref or credential or spec.settings:
            raise ConnectorConfigError('Allbirds public catalog accepts only read role, no credentials and no settings')
        self._fetch = fetch or public_fetch
        self.network_attempts = 0
        self.source_links = {}

    def close(self):
        # Each request owns and closes its pinned connection; no session is retained.
        pass

    def _json(self, path, deadline):
        self.network_attempts += 1
        try:
            response = self._fetch(path, deadline)
        except (WebsiteInspectionError, OSError, http.client.HTTPException):
            raise ConnectorError('The public Allbirds catalog could not be reached', code='public_catalog_unavailable') from None
        if response.status != 200:
            raise ConnectorError(f'The public catalog returned HTTP {response.status}', code='public_catalog_unavailable')
        if response.truncated or len(response.body) > MAX_BODY:
            raise InvalidEvidence('The public catalog response exceeded its size limit')
        try:
            data = json.loads(response.body)
        except (ValueError, UnicodeError):
            raise InvalidEvidence('The public catalog returned invalid JSON') from None
        if not isinstance(data, dict):
            raise InvalidEvidence('The public catalog returned an invalid document')
        return data

    def search_products(self, ctx: CommerceContext, query: ProductQuery) -> list[Product]:
        text = query.query.strip()
        if not text or len(text) > 120 or any(ord(char) < 32 for char in text):
            raise KnownRejection('Use a public catalog query of 1–120 characters', code='invalid_public_query')
        self.source_links = {}
        deadline = time.monotonic() + TOTAL_SECONDS
        # Currency is observed on an anonymous read, never assumed from the domain.
        currency = self._json('/cart.js', deadline).get('currency')
        if currency != 'USD':
            raise InvalidEvidence('The public US storefront currency could not be verified as USD')
        path = '/search/suggest.json?' + urlencode({'q': text, 'resources[type]': 'product', 'resources[limit]': '5'})
        document = self._json(path, deadline)
        try:
            rows = document['resources']['results']['products']
        except (KeyError, TypeError):
            raise InvalidEvidence('The public catalog response has no product list') from None
        if not isinstance(rows, list) or len(rows) > 5:
            raise InvalidEvidence('The public catalog returned an invalid or oversized result list')
        products = []
        links = {}
        for row in rows:
            if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                    or not isinstance(row.get('title'), str) or not 1 <= len(row['title']) <= 500
                    or not isinstance(row.get('handle'), str)
                    or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,199}', row['handle'])
                    or not isinstance(row.get('price'), str)):
                raise InvalidEvidence('The public catalog returned a malformed product')
            try:
                amount = Decimal(row['price']) * 100
                if not amount.is_finite() or amount < 0 or amount > 1_000_000_000 or amount != amount.to_integral_value():
                    raise InvalidOperation
                cents = int(amount)
            except (DecimalException, ValueError):
                raise InvalidEvidence('The public catalog returned an invalid product price') from None
            if query.max_price_cents is not None and cents > query.max_price_cents:
                continue
            product_id = str(row['id'])
            if product_id in links:
                raise InvalidEvidence('The public catalog returned duplicate product identities')
            products.append(Product(id=product_id, name=row['title'], description='',
                                    price_cents=cents, currency=currency, inventory=None))
            links[product_id] = ORIGIN + '/products/' + row['handle']
        self.source_links = links
        return products

    def get_order(self, ctx, order_id):
        raise KnownRejection('Public catalog integration does not access orders', code='public_catalog_only')

    def order_evidence(self, ctx, order_id):
        raise KnownRejection('Public catalog integration does not access customer data', code='public_catalog_only')


def allbirds_public_factory(spec, credential):
    return AllbirdsPublicConnector(spec, credential)
