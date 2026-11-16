"""Request correlation and redacted structured access logs."""
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import uuid4
import json
import logging
import re
import time

from starlette.responses import JSONResponse

REQUEST_ID_HEADER = "x-request-id"
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_SENSITIVE = re.compile(r"authorization|token|secret|password|credential|cookie|api[_-]?key", re.I)
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

access_log = logging.getLogger("gateway.access")
_current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def redact(value):
    """Drop values under credential-like keys, recursively."""
    if isinstance(value, dict):
        return {k: "[redacted]" if _SENSITIVE.search(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                 "level": record.levelname, "logger": record.name, "message": record.getMessage()}
        entry.update({k: v for k, v in vars(record).items() if k not in _RESERVED})
        return json.dumps(redact(entry), default=str, separators=(",", ":"))


def configure_logging(level: str) -> None:
    """Attach one JSON stderr handler to the `gateway` logger tree (idempotent)."""
    logger = logging.getLogger("gateway")
    logger.setLevel(level.upper())
    if not any(getattr(h, "_gateway_json", False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        handler._gateway_json = True
        logger.addHandler(handler)
    logger.propagate = False


def request_id(scope) -> str | None:
    return scope.get("state", {}).get("request_id")


def current_request_id() -> str | None:
    """The id of the HTTP request being handled, or None outside one (the outbox worker)."""
    return _current_request_id.get()


class RequestContext:
    """Assign a request id, echo it in `X-Request-ID`, and log one redacted line per request.

    An inbound id is kept only if it is short and header-safe, so clients can correlate
    retries without injecting log content. Bodies, query strings and headers are never logged.
    """
    def __init__(self, app, *, access_log_enabled: bool = True):
        self.app, self.access_log_enabled = app, access_log_enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        inbound = [v.decode("latin-1") for k, v in scope.get("headers", []) if k == REQUEST_ID_HEADER.encode()]
        rid = inbound[0] if len(inbound) == 1 and _VALID_REQUEST_ID.fullmatch(inbound[0]) else "req_" + uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = rid
        token = _current_request_id.set(rid)
        status, started, response_started = 500, time.perf_counter(), False

        async def send_with_id(message):
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status, response_started = message["status"], True
                message["headers"] = [*message.get("headers", []), (REQUEST_ID_HEADER.encode(), rid.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            # Answer here so the 500 still carries the request id; the outer server-error
            # middleware sees the response started and only re-raises for logging.
            if not response_started:
                await JSONResponse({"detail": {"code": "internal_error", "message": "Internal server error"}},
                                   500)(scope, receive, send_with_id)
            raise
        finally:
            _current_request_id.reset(token)
            if self.access_log_enabled:
                route = scope.get("route")
                principal = state.get("principal")
                access_log.info("request", extra={
                    "request_id": rid, "method": scope.get("method"),
                    "route": getattr(route, "path", None) or "unmatched", "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    "tenant_id": getattr(principal, "tenant_id", None),
                    "principal_id": getattr(principal, "principal_id", None)})
