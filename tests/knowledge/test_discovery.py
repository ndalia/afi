from unittest import TestCase
from gateway.knowledge.discovery import ContentLinks
from gateway.websites.egress import PUBLIC_POLICY
from tests.knowledge.test_knowledge import KnowledgeCase, OPERATOR, AGENT, OTHER_OPERATOR
from fastapi import HTTPException
from unittest.mock import patch


class LinkSafetyTests(TestCase):
    def test_html_base_is_respected_without_allowing_external_candidates(self):
        parser = ContentLinks('https://company.example/', 'https://company.example', PUBLIC_POLICY)
        parser.feed('<base href="/en/"><a href="about">About</a><base href="/ignored/">')
        self.assertEqual(parser.candidates(), ['https://company.example/en/about'])
        external = ContentLinks('https://company.example/', 'https://company.example', PUBLIC_POLICY)
        external.feed('<base href="https://evil.example/"><a href="about">Other</a><a href="https://company.example/privacy">Privacy</a>')
        self.assertEqual(external.candidates(), ['https://company.example/privacy'])

    def test_only_bounded_same_origin_content_links_are_proposed(self):
        parser = ContentLinks('https://company.example/', 'https://company.example', PUBLIC_POLICY)
        parser.feed('''<a href="/about">About</a><a href="/privacy#section">Privacy</a>
            <a href="https://evil.example/about">Other</a><a href="/logout">Logout</a>
            <a href="/admin/remove">Admin</a><a href="/search?q=x">Query</a>
            <a href="javascript:alert(1)">JS</a><a href="/file.pdf">PDF</a>
            <a href="https://user:secret@company.example/help">Credentials</a>''')
        self.assertEqual(parser.candidates(), ['https://company.example/about', 'https://company.example/privacy'])
        parser.feed(''.join(f'<a href="/page/{n}">Page</a>' for n in range(300)))
        self.assertLessEqual(len(parser.links), 128)
        self.assertLessEqual(len(parser.candidates()), 8)


class DiscoveryTests(KnowledgeCase):
    def test_discovery_is_tenant_owned_and_does_not_publish(self):
        website_id = self.website()
        body = {'website_id': website_id, 'url': self.site.origin + '/help/shipping'}
        result = self.client.post('/v1/knowledge/page-candidates', headers=OPERATOR, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['candidates'], [])
        self.assertIsNone(result.json()['error'])
        self.assertEqual(self.client.get('/v1/knowledge/sources', headers=OPERATOR).json()['sources'], [])
        self.assertEqual(self.client.post('/v1/knowledge/page-candidates', headers=AGENT, json=body).status_code, 403)
        self.assertEqual(self.client.post('/v1/knowledge/page-candidates', headers=OPERATOR,
            json={**body, 'url': 'https://other.example/'}).status_code, 422)

    def test_foreign_website_and_private_redirect_are_refused(self):
        website_id = self.website()
        with self.assertRaises(HTTPException) as caught:
            self.knowledge.page_candidates(OTHER_OPERATOR, website_id, self.site.origin + '/help/shipping')
        self.assertEqual(caught.exception.status_code, 404)
        result = self.client.post('/v1/knowledge/page-candidates', headers=OPERATOR,
            json={'website_id': website_id, 'url': self.site.origin + '/help/private'}).json()
        self.assertEqual(result['error']['code'], 'destination_blocked')
        self.assertEqual(result['candidates'], [])

    def test_extended_linked_page_budget_is_explicit_and_still_bounded(self):
        normal = self.page('/help/large').json()
        self.assertEqual(normal['revisions'][0]['error']['code'], 'page_too_large')
        extended = self.page('/help/large', html_budget='linked_page').json()
        self.assertEqual(extended['revisions'][0]['state'], 'preview')
        self.assertLessEqual(extended['revisions'][0]['char_count'], 20000)
        invalid = self.page('/help/large', html_budget='unlimited')
        self.assertEqual(invalid.status_code, 422)
        with patch.dict(self.site.pages, {'/help/huge': ('text/html', b'<p>' + b'x' * 1_100_000 + b'</p>')}):
            huge = self.page('/help/huge', html_budget='linked_page').json()
        self.assertEqual(huge['revisions'][0]['error']['code'], 'page_too_large')

    def test_filtered_source_lookup_preserves_audience_and_finds_older_rows(self):
        old = self.publish(self.page('/help/shipping', category='company_profile'))
        self.publish(self.page('/help/shipping', category='company_profile', audience='operator'))
        with self.knowledge.store.tx() as conn:
            row = dict(conn.execute('SELECT * FROM knowledge_sources WHERE id=?', (old['id'],)).fetchone())
            columns = list(row)
            for n in range(201):
                copy = {**row, 'id': f'ks_archived_{n}', 'state': 'revoked', 'published_revision_id': None}
                conn.execute('INSERT INTO knowledge_sources (' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')', [copy[k] for k in columns])
        result = self.client.get('/v1/knowledge/sources', headers=OPERATOR, params={
            'website_id': self.website(), 'url': self.site.origin + '/help/shipping',
            'audience': 'customer', 'category': 'company_profile'})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual([s['id'] for s in result.json()['sources']], [old['id']])
