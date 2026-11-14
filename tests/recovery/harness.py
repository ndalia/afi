"""Fakes for driving the worker through crashes, outages, and races without I/O."""
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from itertools import count

from gateway.workers.memory import InMemoryOperationStore
from gateway.commerce.contract import Guarantees
from gateway.workers.ports import ConnectorsById, DispatchResult, LookupResult, Operation
from gateway.workers.worker import Worker
from gateway.workflows.lifecycle import TERMINAL, State
from gateway.workflows.preflight import DispatchFacts
from gateway.workflows.retry import Outcome, RetryPolicy

START = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)
VERSIONS = ("returns.create/1", "fake-commerce/1")
_ids = count(1)


class SimulatedCrash(BaseException):
    """The process died; it is a BaseException so the worker cannot catch and handle it."""


class Clock:
    def __init__(self, now: datetime = START):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float):
        self.now += timedelta(seconds=seconds)


class FakeProvider:
    """A provider that stores one record per operation key and follows a script of dispatch behaviours.

    ok, reject, throttle, crash_before_send, crash_after_commit, timeout_after_commit, timeout_before_commit;
    lookups follow read, outage, mismatch, lag (a committed record not yet visible).
    """

    def __init__(self, clock: Clock, *, dispatch_script=(), lookup_script=(),
                 guarantees=Guarantees(True, True, absence_authoritative_after_seconds=60)):
        self.clock, self.guarantees = clock, guarantees
        self.dispatch_script, self.lookup_script = list(dispatch_script), list(lookup_script)
        self.records: dict[str, dict] = {}
        self.keys_sent: list[str] = []
        self.on_dispatch = None

    @property
    def writes(self) -> int:
        return len(self.records)

    def dispatch(self, operation: Operation) -> DispatchResult:
        step = self.dispatch_script.pop(0) if self.dispatch_script else "ok"
        if step == "crash_before_send":
            raise SimulatedCrash
        if step == "throttle":
            return DispatchResult(Outcome.SAFE_PRE_DISPATCH_FAILURE, retry_after_seconds=120)
        self.keys_sent.append(operation.operation_key)
        if step == "reject":
            return DispatchResult(Outcome.KNOWN_REJECTION)
        if step == "timeout_before_commit":
            raise TimeoutError("connection reset")
        record = self.records.setdefault(operation.operation_key, {
            "ref": f"ret_{len(self.records) + 1}", "order_id": operation.request["order_id"]})
        if self.on_dispatch:
            self.on_dispatch()
        if step == "crash_after_commit":
            raise SimulatedCrash
        if step == "timeout_after_commit":
            raise TimeoutError("read timed out")
        return DispatchResult(Outcome.ACCEPTED, provider_ref=record["ref"])

    def lookup(self, operation: Operation) -> LookupResult:
        step = self.lookup_script.pop(0) if self.lookup_script else "read"
        if step == "outage":
            raise ConnectionError("verifier unavailable")
        record = self.records.get(operation.operation_key)
        if not record or step == "lag":
            return LookupResult(Outcome.ABSENT)
        if step == "mismatch" or record["order_id"] != operation.request["order_id"]:
            return LookupResult(Outcome.INVALID_EVIDENCE)
        return LookupResult(Outcome.VERIFIED, provider_ref=record["ref"])


@dataclass
class Authority:
    grant_active: bool = True
    writes_enabled: bool = True
    supported_versions: frozenset = frozenset({VERSIONS})
    eligibility_violation: str | None = None
    provider_reads: list = field(default_factory=list)

    def facts(self, operation: Operation, now: datetime, read_provider: bool = True) -> DispatchFacts:
        if read_provider:
            self.provider_reads.append(operation.id)
        return DispatchFacts(
            now=now, grant_active=self.grant_active, grant_scopes=frozenset({"returns.create"}),
            capability="returns.create", writes_enabled=self.writes_enabled, approval_required=True,
            approval_status="approved", approved_plan_hash="h1", current_plan_hash="h1",
            approval_expires_at=now + timedelta(minutes=5), pinned_policy_version=1, current_policy_version=1,
            eligibility_violation=self.eligibility_violation if read_provider else None, fee_cents=0, max_fee_cents=0,
            pinned_versions=(operation.workflow_version, operation.connector_version),
            supported_versions=self.supported_versions)


class Gateway:
    """One store, provider, authority, and clock shared by any number of workers ("processes")."""

    def __init__(self, provider_kwargs=None, policy=RetryPolicy()):
        self.clock = Clock()
        self.store = InMemoryOperationStore()
        self.provider = FakeProvider(self.clock, **(provider_kwargs or {}))
        self.authority = Authority()
        self.connectors = ConnectorsById(fake=self.provider)
        self.policy = policy

    def worker(self, owner: str = "w1") -> Worker:
        return Worker(self.store, self.connectors, self.authority, self.clock, owner=owner,
                      policy=self.policy, lease_seconds=30)

    def enqueue(self, *, key: str | None = None, order_id: str = "ord_1001") -> Operation:
        n = next(_ids)
        return self.store.enqueue(Operation(
            id=f"op_{n}", tenant_id="maison_demo", intent_id=f"int_{n}", operation_key=key or f"opkey_{n}",
            write_connector_id="fake", verify_connector_id="fake", workflow_version=VERSIONS[0],
            connector_version=VERSIONS[1], request={"order_id": order_id}), self.clock())

    def get(self, operation: Operation) -> Operation:
        return self.store.get(operation.tenant_id, operation.id)

    def drain(self, owner: str = "w2", limit: int = 50):
        """Run workers until nothing is due, advancing the clock to the next scheduled attempt."""
        worker = self.worker(owner)
        for _ in range(limit):
            if worker.dispatch_once() or worker.verify_once():
                continue
            due = [row.next_attempt_at for row in self.store._rows.values()
                   if row.state not in TERMINAL and row.state is not State.ESCALATED and row.next_attempt_at]
            leases = [row.lease_expires_at for row in self.store._rows.values() if row.lease_expires_at]
            upcoming = [t for t in due + leases if t > self.clock.now]
            if not upcoming:
                return
            self.clock.now = min(upcoming)


def resolution(operation: Operation) -> str:
    """Every recovery outcome must be one of exactly three things."""
    if operation.state is State.VERIFIED:
        return "verified_completion"
    if operation.state in (State.FAILED, State.ABORTED):
        return "known_safe_failure"
    if operation.state is State.ESCALATED or operation.next_attempt_at is not None:
        return "visible_unresolved"
    raise AssertionError(f"{operation.id} is {operation.state.value} with nothing scheduled: work was lost")
