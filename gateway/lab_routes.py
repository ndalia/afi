"""Local-only scenario controls, installed exclusively by gateway.lab's factory."""
from copy import deepcopy
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import threading
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from .identity.context import OperatorPermission

STATIC = Path(__file__).resolve().parent / 'static'


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ScenarioRuns:
    def __init__(self, owner_dsn, app_dsn, destination, runner=None):
        self.owner_dsn, self.app_dsn = owner_dsn, app_dsn
        self.destination = Path(destination)
        self.runner = runner
        self.lock = threading.Lock()
        self.thread = None
        self.run = None
        if self.destination.exists():
            try:
                self.run = json.loads(self.destination.read_text())
                if self.run.get('status') == 'running':
                    self.run.update(status='failed', error='Previous run was interrupted; start a fresh isolated run.')
            except (OSError, ValueError):
                self.run = None

    def view(self):
        with self.lock:
            return deepcopy(self.run)

    def start(self):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                raise HTTPException(409, detail='A scenario run is already in progress')
            self.run = {'id': uuid4().hex, 'status': 'running', 'started_at': timestamp(), 'finished_at': None,
                        'cases': [], 'summary': {'passed': 0, 'failed': 0, 'total': 0}, 'metrics': {},
                        'business': {}, 'auth_mode': 'fixture_sessions_not_browser_oidc'}
            self._save()
            self.thread = threading.Thread(target=self._execute, name='afi-local-scenarios', daemon=True)
            self.thread.start()
            return deepcopy(self.run)

    def _save(self):
        self.destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.destination.with_suffix('.tmp')
        with open(temporary, 'w', opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            json.dump(self.run, stream)
        temporary.chmod(0o600)
        temporary.replace(self.destination)

    def _emit(self, case):
        with self.lock:
            cases = self.run['cases']
            index = next((i for i, old in enumerate(cases) if old['id'] == case['id']), None)
            if index is None:
                cases.append(deepcopy(case))
            else:
                cases[index] = deepcopy(case)
            self.run['summary'] = {'total': len(cases), 'passed': sum(c['status'] == 'passed' for c in cases),
                                   'failed': sum(c['status'] == 'failed' for c in cases)}
            self._save()

    def _execute(self):
        try:
            if self.runner is None:
                from .lab_scenarios import run_scenarios
                runner = run_scenarios
            else:
                runner = self.runner
            result = runner(self.owner_dsn, self.app_dsn, self._emit)
            with self.lock:
                if not result.get('cases') or not all(c.get('status') in {'passed', 'failed', 'skipped'} for c in result['cases']):
                    raise ValueError('The scenario runner did not finish its checks')
                for key in ('cases', 'summary', 'metrics', 'business', 'auth_mode', 'source'):
                    if key in result:
                        self.run[key] = result[key]
                cases = self.run['cases']
                self.run['summary'] = {'total': len(cases), 'passed': sum(c['status'] == 'passed' for c in cases),
                                       'failed': sum(c['status'] == 'failed' for c in cases)}
                self.run['status'] = 'failed' if self.run['summary']['failed'] or not self.run['summary']['passed'] else 'completed'
        except Exception as exc:
            # A setup traceback can contain database connection details; keep it off HTTP/report output.
            with self.lock:
                self.run.update(status='failed', error=f'Scenario setup failed ({type(exc).__name__}). Check the local service logs.')
        finally:
            with self.lock:
                self.run['finished_at'] = timestamp()
                self._save()

    def close(self):
        if self.thread is not None:
            self.thread.join(timeout=20)


def install_lab_routes(app, identity, runs, business_url, admin_token, public_runs=None):
    def operator(request, permission=OperatorPermission.VIEWER):
        peer = request.client.host if request.client else ''
        host = request.url.hostname
        try:
            loopback = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            loopback = peer == 'testclient'
        if not loopback or host not in {'localhost', '127.0.0.1', '::1'}:
            raise HTTPException(403, detail='The scenario lab is available only on localhost')
        if 'authorization' in request.headers:
            raise HTTPException(401, detail='Use the operator browser sign-in for the local lab')
        actor = identity.operator(request)
        actor.require(permission)
        if actor.tenant_id != 'maison_demo':
            raise HTTPException(403, detail='The scenario lab belongs to the local fixture workspace')
        return actor

    def response(value, status=200):
        return JSONResponse(value, status_code=status, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.get('/lab', include_in_schema=False)
    def lab_page():
        return FileResponse(STATIC / 'lab.html', headers={'Cache-Control': 'no-store'})

    @app.get('/mock-business', include_in_schema=False)
    def business_page():
        return FileResponse(STATIC / 'mock-business.html', headers={'Cache-Control': 'no-store'})

    @app.get('/lab/api/state', include_in_schema=False)
    def state(request: Request):
        operator(request)
        run = runs.view() if runs else None
        return response({'available': runs is not None, 'running': bool(run and run['status'] == 'running'), 'run': run})

    @app.post('/lab/api/runs', include_in_schema=False)
    def start(request: Request, body: EmptyRequest):
        operator(request, OperatorPermission.REVIEWER)
        if runs is None:
            raise HTTPException(503, detail='Restart with scripts/login_lab.py to enable isolated scenario runs')
        return response(runs.start(), 202)

    @app.get('/lab/api/runs/{run_id}', include_in_schema=False)
    def result(request: Request, run_id: str):
        operator(request)
        run = runs.view() if runs else None
        if run is None or run['id'] != run_id:
            raise HTTPException(404, detail='Run not found; only the latest local result is retained')
        return response(run)

    @app.get('/lab/api/business', include_in_schema=False)
    def business(request: Request, run_id: str | None = None):
        operator(request)
        if run_id is not None:
            run = runs.view() if runs else None
            if run is None or run['id'] != run_id:
                raise HTTPException(404, detail='Scenario run not found')
            return response({**run.get('business', {}), 'run_id': run_id, 'source': 'Isolated scenario merchant snapshot'})
        if not business_url or not admin_token:
            raise HTTPException(503, detail='Start the local lab launcher to connect the fictional merchant')
        import httpx
        try:
            with httpx.Client(trust_env=False, timeout=5) as client:
                data = client.get(business_url + '/_admin/snapshot', params={'tenant_id': 'maison_demo'},
                                  headers={'Authorization': 'Bearer ' + admin_token}).raise_for_status().json()
            return response({**data, 'source': 'Current local fixture merchant', 'run_id': None})
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, detail='The fictional merchant is unavailable; restart the local lab') from None

    @app.get('/lab/api/public-state', include_in_schema=False)
    def public_state(request: Request):
        operator(request)
        run = public_runs.view() if public_runs else None
        return response({'available': public_runs is not None, 'running': bool(run and run['status'] == 'running'), 'run': run})

    @app.post('/lab/api/public-runs', include_in_schema=False)
    def public_start(request: Request, body: EmptyRequest):
        operator(request, OperatorPermission.REVIEWER)
        if public_runs is None:
            raise HTTPException(503, detail='Restart with scripts/login_lab.py to enable public catalog testing')
        last = public_runs.view()
        if last and last.get('finished_at'):
            finished = datetime.fromisoformat(last['finished_at'])
            if (datetime.now(timezone.utc) - finished).total_seconds() < 30:
                raise HTTPException(429, detail='Wait 30 seconds between live public catalog tests', headers={'Retry-After': '30'})
        return response(public_runs.start(), 202)
