"""Read-only console chat through actual MCP messages; model synthesis is isolated."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings

MCP_AVAILABLE = importlib.util.find_spec('mcp') is not None
OPERATOR = {'Authorization': 'Bearer demo-operator-key'}
AGENT = {'Authorization': 'Bearer demo-agent-key'}


@unittest.skipUnless(MCP_AVAILABLE, 'Install the mcp extra for console chat integration checks')
class ConsoleChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.settings = Settings(db_path=str(self.directory / 'gateway.db'), mcp_enabled=True,
                                 console_chat_enabled=True, log_access=False)
        self.which = patch('gateway.console_chat.shutil.which', return_value='/fixture/codex')
        self.which.start()
        self.addCleanup(self.which.stop)
        self.app = create_app(settings=self.settings)
        now = datetime.now(timezone.utc)
        self.app.state.knowledge.clock = lambda: now
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        # Seed public text locally; these tests do not fetch Stripe or call a model.
        created = self.client.post('/v1/knowledge/sources', headers=OPERATOR, json={
            'kind': 'document', 'title': 'Stripe public fixture', 'audience': 'customer',
            'category': 'company_profile', 'document': {'name': 'stripe.md',
                'content': 'Stripe builds programmable financial infrastructure to help businesses grow.'}})
        self.assertEqual(created.status_code, 201, created.text)
        self.source = created.json()
        published = self.client.post(f"/v1/knowledge/sources/{self.source['id']}/revisions/{self.source['latest_revision_id']}/publish",
                                     headers=OPERATOR, json={})
        self.assertEqual(published.status_code, 200, published.text)
        # Preserve real retrieval rows while providing the chat's public-source allowlist metadata.
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE knowledge_sources SET kind='website_page', url=? WHERE id=?",
                         ('https://stripe.com/about', self.source['id']))
        self.manifest = self.directory / 'stripe-agent.json'
        self.manifest.write_text(json.dumps({'source_id': self.source['id'], 'url': 'https://stripe.com/about'}))
        self.chat = self.app.state.console_chat
        self.answerer = AsyncMock(side_effect=self.answer)
        self.chat.answerer = self.answerer

    async def answer(self, question, context):
        return {'answer': 'Stripe builds programmable financial infrastructure.',
                'citation_ids': [context['citations'][0]['citation_id']]}

    def ask(self, question='financial infrastructure', **extra):
        return self.client.post('/v1/console-chat/messages', headers=OPERATOR,
                                json={'question': question, **extra})

    def test_actual_mcp_call_has_citations_and_server_cache_outcome(self):
        ready = self.client.get('/v1/console-chat/status', headers=OPERATOR)
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertTrue(ready.json()['ready'])
        first = self.ask()
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertEqual(body['status'], 'answered')
        self.assertEqual(body['model'], 'codex')
        self.assertEqual({c['source_id'] for c in body['citations']}, {self.source['id']})
        call = body['tool_calls'][0]
        self.assertEqual(call['tool'], 'afi_search_knowledge')
        self.assertIn(self.source['id'], json.dumps(call['arguments']))
        self.assertEqual(call['cache_status'], 'miss')
        self.assertGreaterEqual(call['duration_ms'], 0)
        second = self.ask()
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()['tool_calls'][0]['cache_status'], 'hit')
        self.assertEqual(self.answerer.await_count, 2)

    def test_authentication_and_body_cannot_choose_authority(self):
        self.assertEqual(self.client.post('/v1/console-chat/messages', json={'question': 'Stripe'}).status_code, 401)
        denied = self.client.post('/v1/console-chat/messages', headers=AGENT, json={'question': 'Stripe'})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.ask(tenant_id='other_demo').status_code, 422)
        self.assertEqual(self.ask(source_id=self.source['id']).status_code, 422)
        self.assertEqual(self.ask('x' * 501).status_code, 422)
        self.answerer.assert_not_awaited()

    def test_foreign_operator_cannot_use_shared_demo_agent_authority(self):
        other = replace(DEMO_PRINCIPALS['demo-operator-key'], tenant_id='other_demo')
        with patch.dict(DEMO_PRINCIPALS, {'other-chat-operator': other}):
            headers = {'Authorization': 'Bearer other-chat-operator'}
            status = self.client.get('/v1/console-chat/status', headers=headers)
            result = self.client.post('/v1/console-chat/messages', headers=headers, json={'question': 'Stripe'})
        self.assertEqual(result.status_code, 403)
        self.assertNotIn(self.source['id'], status.text)
        self.answerer.assert_not_awaited()

    def test_unknown_question_does_not_invoke_model(self):
        response = self.ask('zebralunarunmatched')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['status'], 'no_evidence')
        self.assertEqual(response.json()['model'], 'none')
        self.assertEqual(response.json()['citations'], [])
        self.assertEqual(response.json()['tool_calls'][0]['cache_status'], 'miss')
        self.answerer.assert_not_awaited()

    def test_missing_or_ineligible_source_is_not_ready(self):
        self.manifest.unlink()
        self.assertFalse(self.client.get('/v1/console-chat/status', headers=OPERATOR).json()['ready'])
        self.assertEqual(self.ask().status_code, 503)
        self.manifest.write_text(json.dumps({'source_id': self.source['id']}))
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE knowledge_sources SET audience='operator' WHERE id=?", (self.source['id'],))
        self.assertEqual(self.ask().status_code, 503)
        self.answerer.assert_not_awaited()

    def test_expired_evidence_does_not_invoke_model(self):
        later = self.app.state.knowledge.clock() + timedelta(days=365)
        self.app.state.knowledge.clock = lambda: later
        response = self.ask()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['status'], 'stale_evidence')
        self.assertEqual(response.json()['model'], 'none')
        self.assertEqual(response.json()['citations'][0]['freshness'], 'stale')
        self.answerer.assert_not_awaited()

    def test_revoked_source_stops_chat_even_after_cache_warmup(self):
        self.assertEqual(self.ask().status_code, 200)
        self.answerer.reset_mock()
        response = self.client.post(f"/v1/knowledge/sources/{self.source['id']}/revoke",
                                    headers=OPERATOR, json={'reason': 'Withdraw public fixture'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.ask().status_code, 503)
        self.answerer.assert_not_awaited()

    def test_revocation_during_synthesis_withholds_the_answer(self):
        async def revoke_during_answer(question, context):
            with self.app.state.store.tx() as conn:
                conn.execute("UPDATE knowledge_sources SET state='revoked' WHERE id=?", (self.source['id'],))
            return await self.answer(question, context)

        self.answerer.side_effect = revoke_during_answer
        response = self.ask()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertNotIn('Stripe builds programmable', response.text)

    def test_new_revision_during_synthesis_requires_a_retry(self):
        async def replace_during_answer(question, context):
            with self.app.state.store.tx() as conn:
                conn.execute("UPDATE knowledge_sources SET published_revision_id='changed_revision' WHERE id=?",
                             (self.source['id'],))
            return await self.answer(question, context)

        self.answerer.side_effect = replace_during_answer
        response = self.ask()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertNotIn('Stripe builds programmable', response.text)

    def test_manifest_cannot_enable_an_arbitrary_website(self):
        with self.app.state.store.tx() as conn:
            conn.execute("UPDATE knowledge_sources SET url=? WHERE id=?",
                         ('https://stripe.com.example.org/about', self.source['id']))
        response = self.ask()
        self.assertEqual(response.status_code, 503, response.text)
        self.answerer.assert_not_awaited()

    def test_model_cannot_invent_citations(self):
        self.answerer.side_effect = None
        self.answerer.return_value = {'answer': 'An unsupported claim.', 'citation_ids': ['invented:p1']}
        response = self.ask()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertNotIn('An unsupported claim', response.text)

    def test_busy_chat_is_rejected_before_retrieval_or_model(self):
        self.client.portal.call(self.chat.lock.acquire)
        try:
            response = self.ask()
            self.assertEqual(response.status_code, 409, response.text)
            self.answerer.assert_not_awaited()
        finally:
            self.client.portal.call(self.chat.lock.release)

    def test_disabled_setting_is_explicit(self):
        self.app.state.settings = replace(self.settings, console_chat_enabled=False)
        self.assertEqual(self.ask().status_code, 503)
        self.answerer.assert_not_awaited()
