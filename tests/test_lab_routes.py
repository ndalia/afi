"""Local test automation never creates an unauthenticated or production write path."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from gateway.identity.context import OperatorContext, OperatorPermission
from gateway.identity.errors import IdentityError
from gateway.lab_routes import ScenarioRuns, install_lab_routes


class FixtureIdentity:
    def operator(self, request):
        if request.headers.get('x-test-session') != 'operator':
            raise IdentityError(401, 'login_required', 'Sign in')
        if request.method == 'POST' and (request.headers.get('origin') != 'http://localhost:8040'
                or request.headers.get('x-csrf-token') != 'test-csrf'):
            raise IdentityError(403, 'csrf_required', 'CSRF required')
        perms = {OperatorPermission.VIEWER}
        if request.headers.get('x-test-reviewer') == 'true':
            perms.add(OperatorPermission.REVIEWER)
        return OperatorContext(request.headers.get('x-test-tenant', 'maison_demo'), 'operator', frozenset(perms))


class LabRouteTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        def runner(owner, app, emit):
            case = {'id': 'actual-check', 'label': 'Check', 'status': 'passed', 'summary': 'Checked',
                    'duration_ms': 1, 'evidence': {'provider_writes': 1}}
            emit(case)
            self.release.wait(3)
            return {'cases': [case], 'business': {'returns': [{'id': 'fixture-return'}]}}
        self.runs = ScenarioRuns('owner-secret', 'application-secret', Path(self.temp.name) / 'latest.json', runner)
        app = FastAPI()
        @app.exception_handler(IdentityError)
        async def identity_error(request, exc):
            return JSONResponse({'detail': exc.code}, status_code=exc.status)
        self.public_runs = ScenarioRuns('owner-secret', 'application-secret', Path(self.temp.name) / 'public.json', runner)
        install_lab_routes(app, FixtureIdentity(), self.runs, None, None, self.public_runs)
        self.client = TestClient(app, base_url='http://localhost:8040')
        self.addCleanup(self.client.close)
        self.headers = {'x-test-session': 'operator', 'x-test-reviewer': 'true',
                        'Origin': 'http://localhost:8040', 'X-CSRF-Token': 'test-csrf'}

    def test_operator_csrf_permission_tenant_and_loopback_are_required(self):
        self.assertEqual(self.client.get('/lab/api/state').status_code, 401)
        self.assertEqual(self.client.get('/lab/api/state', headers={**self.headers, 'Authorization': 'Bearer invalid'}).status_code, 401)
        headers = dict(self.headers); headers.pop('X-CSRF-Token')
        self.assertEqual(self.client.post('/lab/api/runs', headers=headers, json={}).status_code, 403)
        headers = {**self.headers, 'x-test-reviewer': 'false'}
        self.assertEqual(self.client.post('/lab/api/runs', headers=headers, json={}).status_code, 403)
        self.assertEqual(self.client.get('/lab/api/state', headers={**self.headers, 'x-test-tenant': 'other_demo'}).status_code, 403)
        self.assertEqual(self.client.get('/lab/api/state', headers={**self.headers, 'Host': 'evil.example'}).status_code, 403)
        self.assertEqual(self.client.post('/lab/api/runs', headers=self.headers, json={'url': 'https://evil.example'}).status_code, 422)

    def test_one_run_persists_safe_evidence_and_rejects_concurrent_start(self):
        first = self.client.post('/lab/api/runs', headers=self.headers, json={})
        self.assertEqual(first.status_code, 202)
        self.assertEqual(self.client.post('/lab/api/runs', headers=self.headers, json={}).status_code, 409)
        self.release.set(); self.runs.close()
        state = self.client.get('/lab/api/state', headers=self.headers).json()
        self.assertEqual(state['run']['status'], 'completed')
        self.assertEqual(state['run']['summary']['passed'], 1)
        saved = self.runs.destination.read_text()
        self.assertNotIn('owner-secret', saved); self.assertNotIn('application-secret', saved)
        restored = ScenarioRuns(None, None, self.runs.destination)
        self.assertEqual(restored.view()['id'], first.json()['id'])
        snapshot = self.client.get('/lab/api/business', headers=self.headers, params={'run_id': first.json()['id']})
        self.assertEqual(snapshot.json()['returns'][0]['id'], 'fixture-return')
        self.assertEqual(self.client.get('/lab/api/business', headers=self.headers, params={'run_id': '../secret'}).status_code, 404)

    def test_empty_or_failed_runner_never_reports_green_success(self):
        for action in (lambda *args: {}, lambda *args: (_ for _ in ()).throw(RuntimeError('postgresql://secret'))):
            with self.subTest(action=action):
                self.runs.runner = action
                self.runs.start(); self.runs.close()
                result = self.runs.view()
                self.assertEqual(result['status'], 'failed')
                self.assertNotIn('postgresql://secret', json.dumps(result))

    def test_default_gateway_does_not_install_local_automation_routes(self):
        from gateway.app import create_app
        from gateway.config import Settings
        with TestClient(create_app(settings=Settings(db_path=':memory:', log_access=False))) as client:
            self.assertEqual(client.get('/lab').status_code, 404)
            self.assertEqual(client.post('/lab/api/runs', json={}).status_code, 404)
            self.assertEqual(client.get('/lab/api/business').status_code, 404)
            self.assertEqual(client.get('/lab/api/public-state').status_code, 404)
            self.assertEqual(client.post('/lab/api/public-runs', json={}).status_code, 404)

    def test_live_public_runs_require_csrf_and_enforce_a_cooldown(self):
        self.assertEqual(self.client.get('/lab/api/public-state').status_code, 401)
        headers = dict(self.headers); headers.pop('X-CSRF-Token')
        self.assertEqual(self.client.post('/lab/api/public-runs', headers=headers, json={}).status_code, 403)
        self.assertEqual(self.client.post('/lab/api/public-runs', headers=self.headers,
                                          json={'url': 'https://another-site.example'}).status_code, 422)
        self.release.set()
        started = self.client.post('/lab/api/public-runs', headers=self.headers, json={})
        self.assertEqual(started.status_code, 202)
        self.public_runs.close()
        state = self.client.get('/lab/api/public-state', headers=self.headers).json()
        self.assertEqual(state['run']['id'], started.json()['id'])
        repeated = self.client.post('/lab/api/public-runs', headers=self.headers, json={})
        self.assertEqual(repeated.status_code, 429)
        self.assertEqual(repeated.headers['Retry-After'], '30')
