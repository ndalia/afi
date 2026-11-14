"""Run a `Worker` on a background thread: dispatch and verify until idle, then poll."""
import logging
import threading

from .worker import Worker

log = logging.getLogger(__name__)


class WorkerLoop:
    def __init__(self, worker: Worker, poll_seconds: float):
        self.worker, self.poll_seconds = worker, poll_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"worker-{worker.owner}", daemon=True)

    def start(self) -> "WorkerLoop":
        self._thread.start()
        return self

    def stop(self, timeout: float = 10) -> None:
        self._stop.set()
        self._thread.join(timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                # Both steps every pass, so a dispatch backlog never starves verification.
                dispatched = self.worker.dispatch_once() is not None
                verified = self.worker.verify_once() is not None
                busy = dispatched or verified
            except Exception:
                log.exception("worker step failed; retrying after the poll interval")
                busy = False
            if not busy:
                self._stop.wait(self.poll_seconds)
