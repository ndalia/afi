#!/usr/bin/env python3
"""Standalone external-agent client for an AFI gateway's published HTTP API.

Uses only the Python standard library and the public routes in docs/openapi.json:
GET /healthz, GET /v1/capabilities, POST /v1/intents and GET /v1/intents/{id}.
It holds one customer-agent credential and nothing else: no operator key, no
provider secret, and no approval or reconciliation route.

Configuration (never put a bearer secret on the command line):
  AFI_GATEWAY_URL        gateway origin, unless --gateway is given
  AFI_AGENT_TOKEN        customer-agent bearer token, or
  AFI_AGENT_TOKEN_FILE   path to a file holding it (must not be group/world readable)
  AFI_CLIENT_STATE       request ledger file (default ~/.afi-client/requests.json)

  python examples/clients/gateway_client.py capabilities --gateway http://127.0.0.1:8000
  python examples/clients/gateway_client.py submit --request examples/track-request.json --key track-001
  python examples/clients/gateway_client.py status --intent <intent-id> --wait
  python examples/clients/gateway_client.py revise --from-key ret-001 --key ret-002 --set reason="Wrong size"
"""
import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
try:
    import fcntl
except ImportError:  # Windows: no advisory lock; one command at a time.
    fcntl = None
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

CLIENT_VERSION = "1"
SUPPORTED = ("products.search", "orders.track", "returns.create")
WRITES = {"returns.create"}
REQUEST_FIELDS = {"capability", "input", "constraints", "note"}
CONSTRAINT_FIELDS = {"max_fee_cents"}
KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
INTENT_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
WAITING = {"pending_approval", "verification_pending"}
UNRESOLVED = WAITING | {"sending"}

# Exit codes: 0 done, 1 unexpected, 2 usage (argparse), then one per outcome class.
OK, ERROR, NEEDS_INPUT, WAITING_EXIT, DENIED, SETUP, AUTH, RATE_LIMITED, CONFLICT, UNCERTAIN, INVALID = (
    0, 1, 10, 11, 12, 13, 14, 15, 16, 17, 18)

RETRY_SAME_KEY = "Retry later with the same command and the same key; nothing new is created by a retry."
NEW_REQUEST_LATER = ("This request has finished and will not run again; when the condition clears, submit a new "
                     "request with a new key.")
NEXT_STEPS = {
    "unauthorized": (AUTH, "Check AFI_AGENT_TOKEN or AFI_AGENT_TOKEN_FILE. Obtain a current delegation for this "
                           "customer from the business; the gateway does not reveal why a credential is invalid."),
    "agent_required": (AUTH, "Use a customer-agent credential. Operator credentials do not belong in an external agent."),
    "scope_required": (SETUP, "The customer's delegation does not include this capability. Ask the customer to "
                              "grant it; the agent cannot widen its own scopes."),
    "capability_not_enabled": (SETUP, "The business has not connected or published this capability. Ask the "
                                      "business to finish connecting its account; no request was created."),
    "capability_unavailable": (SETUP, "This gateway does not publish the capability for your credential. Ask the "
                                      "business to connect and publish it; no request was sent."),
    "unsupported_capability": (SETUP, "This client submits only products.search, orders.track and returns.create. "
                                      "It never calls arbitrary APIs, URLs or tools."),
    "not_found": (DENIED, "Not found or not available to this customer. The gateway does not say which."),
    "resource_not_accessible": (DENIED, "The order is not available to this customer. Confirm the order id with "
                                        "the customer; do not try other order ids."),
    "idempotency_conflict": (CONFLICT, "This key was already used for a different request. Reuse the exact original "
                                       "payload to retry it, or choose a new key for a new request."),
    "local_key_conflict": (CONFLICT, "This key is recorded for a different payload. Changed input is a new logical "
                                     "request and needs a new key; to retry, reuse the original payload."),
    "unresolved_request_exists": (CONFLICT, "An earlier request for the same write is still unresolved. Track it with "
                                            "`status`; a lost response never justifies a replacement write."),
    "request_key_conflict": (CONFLICT, "This request key was already used for a different agent request. Reuse "
                                       "the exact original body to retry it, or choose a new key."),
    "revision_not_allowed": (CONFLICT, "Only a needs_input request can be continued. Read its status; submit a new "
                                       "request for different intent."),
    "revision_conflict": (CONFLICT, "The request moved to a newer revision. Read its status and answer the current "
                                    "clarification."),
    "not_cancellable": (CONFLICT, "The request has already finished; nothing is cancelled or reversed."),
    "unsupported_request": (DENIED, "The company agent cannot serve this outcome. Use one of the published "
                                    "capabilities as a structured outcome."),
    "capability_not_permitted": (SETUP, "The capability is not enabled or not delegated for this customer. Ask the "
                                        "business or the customer; the agent cannot widen its own access."),
    "outcome_unknown": (WAITING_EXIT, "A write's outcome is unknown. Keep polling the same request; never submit a "
                                      "replacement."),
    "needs_input": (NEEDS_INPUT, "Collect the named fields from the customer; the client never guesses them."),
    "invalid_request": (INVALID, "Fix the request body to match the capability's published input schema."),
    "invalid_input": (INVALID, "Fix the input fields to match the capability's published input schema."),
    "invalid_idempotency_key": (INVALID, "Use 1-128 letters, digits, dots, colons, underscores or hyphens."),
    "body_too_large": (INVALID, "The request body is limited to 16 KiB."),
    "rate_limited": (RATE_LIMITED, "Wait for the Retry-After interval. " + RETRY_SAME_KEY),
    "limiter_unavailable": (RATE_LIMITED, "The gateway cannot admit writes right now. " + RETRY_SAME_KEY),
    "provider_throttled": (RATE_LIMITED, "The business's system is throttling and processed nothing. " + RETRY_SAME_KEY),
    "writes_disabled": (SETUP, "The business has switched off writes; reads still work and nothing was created. "
                               + RETRY_SAME_KEY),
    "authorization_required": (SETUP, "The business must reconnect its own account. The agent cannot fix this."),
    "reauthorization_required": (SETUP, "The business must reauthorize its own account. The agent cannot fix this."),
    "insufficient_scope": (SETUP, "The business's connection lacks a permission for this call. The business must "
                                  "grant it; the agent cannot fix this."),
    "connector_unavailable": (SETUP, "The business's system is unavailable. " + RETRY_SAME_KEY),
    "provider_unreachable": (SETUP, "The business's system is unreachable. " + RETRY_SAME_KEY),
    "redirect_refused": (SETUP, "The gateway answered with a redirect. The client never follows redirects with a "
                                "credential; configure the gateway origin that serves the API directly."),
    "transport_uncertain": (UNCERTAIN, "Acceptance is unknown. Re-run the same command with the same key and payload; "
                                       "never pick a new key because a response was lost."),
    "transport_failed": (ERROR, "The gateway could not be reached; nothing was submitted."),
    "unexpected_response": (ERROR, "The gateway returned something this client does not understand."),
    "delegation_revoked": (DENIED, "The customer's delegation is no longer valid. Ask the customer to delegate again."),
    "approval_expired": (DENIED, "The approval window passed. Submit a new request with a new key."),
    "approval_mismatch": (DENIED, "The plan changed after approval. Submit a new request with a new key."),
    "policy_changed": (DENIED, "The business policy changed. Submit a new request with a new key to see the new plan."),
    "fee_constraint_exceeded": (DENIED, "The business fee exceeds the customer's max_fee_cents. Only the customer can "
                                        "raise that limit."),
    "return_window_closed": (DENIED, "The order is outside the business return window."),
    "return_already_exists": (DENIED, "A return already exists for this order. Track the existing one."),
    "order_not_delivered": (DENIED, "Only delivered orders are eligible."),
}


class ClientError(Exception):
    def __init__(self, code, message, *, status=None, retry_after=None, extra=None):
        super().__init__(message)
        self.code, self.message, self.status, self.retry_after = code, message, status, retry_after
        self.extra = extra or {}

    @property
    def exit_code(self):
        return NEXT_STEPS.get(self.code, (DENIED if self.status in (403, 404) else ERROR, ""))[0]

    def document(self):
        doc = {"code": self.code, "message": self.message,
               "next_step": NEXT_STEPS.get(self.code, (None, "Report the code to the business."))[1]}
        if self.status is not None:
            doc["http_status"] = self.status
        if self.retry_after is not None:
            doc["retry_after_seconds"] = self.retry_after
        return {**doc, **self.extra}


# Configuration -------------------------------------------------------------------------------

def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def gateway_origin(value):
    """An explicit origin only: https anywhere, plain http only on loopback, no path tricks."""
    if not value:
        raise ClientError("gateway_required", "Set --gateway or AFI_GATEWAY_URL to the gateway origin")
    parts = urlsplit(value)
    if parts.scheme not in {"https", "http"} or not parts.hostname:
        raise ClientError("invalid_gateway", "The gateway must be an http(s) origin such as https://gateway.example")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment \
            or parts.path not in {"", "/"}:
        raise ClientError("invalid_gateway", "Give only the gateway origin: no credentials, path, query or fragment")
    if parts.scheme == "http" and not loopback(parts.hostname):
        raise ClientError("invalid_gateway", "Plain http is accepted only for a loopback gateway; use https")
    try:
        port = parts.port
    except ValueError:
        raise ClientError("invalid_gateway", "The gateway port is invalid") from None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def load_token(environ=os.environ):
    token = environ.get("AFI_AGENT_TOKEN")
    path = environ.get("AFI_AGENT_TOKEN_FILE")
    if not token and path:
        file = Path(path)
        try:
            mode = file.stat().st_mode
            if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
                raise ClientError("unsafe_token_file", "AFI_AGENT_TOKEN_FILE must be readable only by you (chmod 600)")
            token = file.read_text().strip()
        except OSError:
            raise ClientError("token_unreadable", "AFI_AGENT_TOKEN_FILE cannot be read") from None
    if not token:
        raise ClientError("unauthorized", "Set AFI_AGENT_TOKEN or AFI_AGENT_TOKEN_FILE to a customer-agent credential")
    if any(ch.isspace() or ord(ch) < 32 for ch in token):
        raise ClientError("unauthorized", "The configured credential contains whitespace or control characters")
    return token


def default_state_path(environ=os.environ):
    return Path(environ.get("AFI_CLIENT_STATE") or Path.home() / ".afi-client" / "requests.json")


# Transport -----------------------------------------------------------------------------------

class RefuseRedirects(HTTPRedirectHandler):
    """Never resend the credential after a redirect, whatever origin it names."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        raise ClientError("redirect_refused", f"The gateway redirected ({code}) to "
                          f"{target.scheme}://{target.netloc or '(same origin)'}; the credential was not forwarded",
                          status=code)


class Gateway:
    """Fixed, published routes only. Nothing from a request file or server reply selects a URL."""

    def __init__(self, origin, token, timeout=15.0):
        self.origin, self._token, self.timeout = origin, token, timeout
        self._open = build_opener(ProxyHandler({}), RefuseRedirects()).open

    def _call(self, method, path, *, body=None, key=None, auth=True):
        headers = {"Accept": "application/json", "User-Agent": f"afi-gateway-client/{CLIENT_VERSION}"}
        if auth:
            headers["Authorization"] = f"Bearer {self._token}"
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        request = Request(self.origin + path, data=data, headers=headers, method=method)
        try:
            with self._open(request, timeout=self.timeout) as response:
                return self._json(response.read(), response.status)
        except HTTPError as exc:
            raise self._api_error(exc) from None
        except ClientError:
            raise
        except (URLError, http.client.HTTPException, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            refused = isinstance(reason, ConnectionRefusedError)
            raise ClientError("transport_failed" if refused else "transport_uncertain",
                              f"Transport failure ({type(reason).__name__})") from None

    @staticmethod
    def _json(raw, status):
        try:
            return json.loads(raw or b"null")
        except ValueError:
            raise ClientError("unexpected_response", "The gateway returned a non-JSON body", status=status) from None

    @staticmethod
    def _api_error(exc):
        retry = exc.headers.get("Retry-After") if exc.headers else None
        try:
            retry = int(retry) if retry is not None else None
        except ValueError:
            retry = None
        try:
            body = json.loads(exc.read() or b"{}")
            detail = body.get("detail") or body.get("error") or {}  # Engine and company-agent/v1 envelopes.
        except (ValueError, AttributeError, OSError):
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        extra = {}
        if isinstance(detail.get("errors"), list):
            # Field locations and types only; the gateway never reflects submitted values.
            extra["fields"] = [{"loc": e.get("loc"), "type": e.get("type"), "msg": e.get("msg")}
                               for e in detail["errors"] if isinstance(e, dict)]
        code = detail.get("code") if isinstance(detail.get("code"), str) else f"http_{exc.code}"
        message = detail.get("message") if isinstance(detail.get("message"), str) else f"HTTP {exc.code}"
        return ClientError(code, message, status=exc.code, retry_after=retry, extra=extra)

    def health(self):
        return self._call("GET", "/healthz", auth=False)

    def capabilities(self):
        return self._call("GET", "/v1/capabilities")

    def submit(self, body, key):
        return self._call("POST", "/v1/intents", body=body, key=key)

    def agent_submit(self, body, key):
        return self._call("POST", "/v1/agent/requests", body=body, key=key)

    def agent_request(self, request_id):
        return self._call("GET", "/v1/agent/requests/" + self._id(request_id))

    def agent_continue(self, request_id, body, key):
        return self._call("POST", f"/v1/agent/requests/{self._id(request_id)}/continuations", body=body, key=key)

    def agent_cancel(self, request_id, revision):
        return self._call("POST", f"/v1/agent/requests/{self._id(request_id)}/cancel", body={"revision": revision})

    @staticmethod
    def _id(value):
        if not INTENT_PATTERN.fullmatch(value or ""):
            raise ClientError("invalid_request_id", "Request ids contain only letters, digits, '_' and '-'")
        return quote(value, safe="")

    def intent(self, intent_id):
        if not INTENT_PATTERN.fullmatch(intent_id or ""):
            raise ClientError("invalid_intent_id", "Intent ids contain only letters, digits, '_' and '-'")
        return self._call("GET", "/v1/intents/" + quote(intent_id, safe=""))


# Request ledger ------------------------------------------------------------------------------

def fingerprint(body):
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Ledger:
    """One record per logical request: key, payload fingerprint, intent id and last state.

    Holds no credential. Kept so that a retry after a lost response reuses the same key and
    payload, and so that changed input cannot silently reuse an old key.
    """

    def __init__(self, path):
        self.path = Path(path)
        try:
            self.data = json.loads(self.path.read_text())
        except FileNotFoundError:
            self.data = {"version": 1, "requests": {}}
        except (OSError, ValueError):
            raise ClientError("state_unreadable", f"The request ledger {self.path} is unreadable") from None
        self.data.setdefault("requests", {})

    @staticmethod
    def _id(origin, key):
        return f"{origin} {key}"

    def get(self, origin, key):
        return self.data["requests"].get(self._id(origin, key))

    def by_intent(self, origin, intent_id):
        return next((r for r in self.data["requests"].values()
                     if r["gateway"] == origin and r.get("intent_id") == intent_id), None)

    def entries(self, origin):
        return [r for r in self.data["requests"].values() if r["gateway"] == origin]

    def put(self, record):
        """Merge one record into the file as it is now, so concurrent commands never drop each other's."""
        record["updated_at"] = now()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            if fcntl:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                current = json.loads(self.path.read_text())
            except FileNotFoundError:
                current = {"version": 1, "requests": {}}
            except (OSError, ValueError):
                raise ClientError("state_unreadable", f"The request ledger {self.path} is unreadable") from None
            current.setdefault("requests", {})[self._id(record["gateway"], record["key"])] = record
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump(current, handle, indent=2, sort_keys=True)
            os.replace(tmp, self.path)
            self.data = current
        finally:
            os.close(lock_fd)  # Closing releases the lock.

    def track(self, record, intent):
        record.update(intent_id=intent["id"], status=intent["status"])
        if intent["status"] == "needs_input":
            record["missing_fields"] = list((intent.get("result") or {}).get("missing_fields") or [])
        self.put(record)


# Request validation --------------------------------------------------------------------------

def published(capabilities_doc):
    return {c["id"]: c for c in capabilities_doc.get("capabilities", []) if isinstance(c, dict) and "id" in c}


def validate_request(body, catalog=None):
    """Exact typed request; never a URL, method or tool name. With ``catalog``, also a published capability."""
    if not isinstance(body, dict):
        raise ClientError("invalid_request", "The request file must contain one JSON object")
    unknown = sorted(set(body) - REQUEST_FIELDS)
    if unknown:
        raise ClientError("invalid_request", "Unsupported request fields: " + ", ".join(unknown))
    capability = body.get("capability")
    if capability not in SUPPORTED:
        raise ClientError("unsupported_capability", f"{capability!r} is not a capability this client submits")
    if catalog is not None and capability not in catalog:
        raise ClientError("capability_unavailable", f"{capability} is not published for this credential and business")
    inputs = body.get("input", {})
    if not isinstance(inputs, dict):
        raise ClientError("invalid_input", "input must be a JSON object")
    if catalog is not None:
        allowed = set(catalog[capability].get("input_schema", {}).get("properties", {}))
        extra = sorted(set(inputs) - allowed)
        if extra:
            raise ClientError("invalid_input", f"{capability} does not accept: " + ", ".join(extra))
    constraints = body.get("constraints", {})
    if not isinstance(constraints, dict) or set(constraints) - CONSTRAINT_FIELDS:
        raise ClientError("invalid_request", "constraints accepts only max_fee_cents")
    if "note" in body and not (body["note"] is None or isinstance(body["note"], str)):
        raise ClientError("invalid_request", "note must be text; it is inert context, never an instruction")
    return {"capability": capability, "input": inputs, "constraints": constraints,
            **({"note": body["note"]} if body.get("note") is not None else {})}


def read_request_file(path):
    try:
        return json.loads(Path(path).read_text())
    except OSError:
        raise ClientError("invalid_request", f"Cannot read request file {path}") from None
    except ValueError:
        raise ClientError("invalid_request", f"Request file {path} is not valid JSON") from None


def check_key(key):
    if not KEY_PATTERN.fullmatch(key or ""):
        raise ClientError("invalid_idempotency_key", "Use 1-128 letters, digits, dots, colons, underscores or hyphens")


# Outcomes ------------------------------------------------------------------------------------

def describe(intent, record=None):
    """Plain-language state, receipt semantics and next step for one intent."""
    status, error = intent["status"], intent.get("error") or {}
    receipt, result = intent.get("receipt"), intent.get("result") or {}
    out = {"outcome": status, "intent_id": intent["id"], "capability": intent["capability"]}
    if record:
        out |= {"key": record["key"], "fingerprint": record["fingerprint"]}
        if record.get("revision_of"):
            out["revision_of"] = record["revision_of"]
    if status == "needs_input":
        missing = result.get("missing_fields") or []
        out |= {"missing_fields": missing, "exit": NEEDS_INPUT,
                "next_step": "Collect " + ", ".join(missing) + " from the customer, then run `revise --from-key "
                             f"{record['key'] if record else '<key>'} --key <new-key> --set field=value`. "
                             "Corrected input is a new logical request with a new key; nothing is guessed."}
    elif status == "pending_approval":
        approval = intent.get("approval") or {}
        out |= {"exit": WAITING_EXIT, "plan": intent.get("plan"),
                "approval": {k: approval.get(k) for k in ("status", "expires_at", "plan_hash")},
                "next_step": "Waiting for an independently authenticated business operator to decide this exact "
                             "plan. This client cannot approve it. Poll with `status --intent "
                             f"{intent['id']} --wait`; do not resubmit."}
    elif status == "verification_pending":
        out |= {"exit": WAITING_EXIT, "uncertain": True,
                "next_step": "The outcome is UNCERTAIN: the business's system may or may not have created the "
                             "return. The gateway verifies or reconciles the original operation. Keep polling "
                             f"`status --intent {intent['id']}`; never submit a replacement request."}
    elif status == "succeeded" and receipt and receipt.get("verification") == "verified":
        resource = receipt.get("resource") or {}
        out |= {"exit": OK, "receipt": receipt,
                "receipt_meaning": f"Verified: the return record {resource.get('return_id', '')} exists in "
                                   f"{receipt.get('provider')} (operation {receipt.get('operation_id')}), read back at "
                                   f"{receipt.get('verified_at')}. A return record does not mean a refund, shipment "
                                   "or settlement has happened."}
    elif status == "succeeded" and receipt:
        kind = receipt.get("verification")
        ttl = result.get("freshness_ttl_seconds")
        meaning = (f"Fresh read from {receipt.get('provider')} as of {receipt.get('as_of')}"
                   if kind == "authoritative_read" else
                   f"Reused an authorized read from {receipt.get('provider')} made at {receipt.get('as_of')}")
        out |= {"exit": OK, "receipt": receipt, "result": result,
                "receipt_meaning": meaning + (f"; reusable for up to {ttl} s." if ttl is not None else ".")}
    elif status in {"denied", "failed"}:
        code = error.get("code", status)
        exit_code, step = NEXT_STEPS.get(code, (DENIED, "The business declined this request. Do not retry it "
                                                        "through another route."))
        # A finished intent is replayed as it is, so a same-key retry can never run it again.
        out |= {"exit": exit_code, "error": error, "next_step": step.replace(RETRY_SAME_KEY, NEW_REQUEST_LATER)}
    else:
        out |= {"exit": ERROR, "next_step": "Unrecognized intent state; report it to the business."}
    return out


class Output:
    def __init__(self, as_json, token):
        self.as_json, self._token = as_json, token

    def scrub(self, text):
        return text.replace(self._token, "[REDACTED]") if self._token else text

    def emit(self, doc, human):
        text = json.dumps(doc, indent=2, sort_keys=True) if self.as_json else human
        print(self.scrub(text), flush=True)

    def error(self, exc):
        doc = {"error": exc.document()}
        if self.as_json:
            print(self.scrub(json.dumps(doc, indent=2, sort_keys=True)), flush=True)
        else:
            lines = [f"Error {exc.code}: {exc.message}"]
            if exc.retry_after is not None:
                lines.append(f"Retry after: {exc.retry_after} s")
            if doc["error"]["next_step"]:
                lines.append("Next step: " + doc["error"]["next_step"])
            print(self.scrub("\n".join(lines)), file=sys.stderr, flush=True)
        return exc.exit_code


def human_intent(doc):
    lines = [f"Intent {doc['intent_id']} ({doc['capability']}): {doc['outcome']}"]
    if "key" in doc:
        lines.append(f"Request key: {doc['key']}  fingerprint: {doc['fingerprint']}")
    if doc.get("revision_of"):
        lines.append(f"Revision of request key: {doc['revision_of']}")
    if doc.get("missing_fields"):
        lines.append("Missing fields: " + ", ".join(doc["missing_fields"]))
    if doc.get("plan"):
        plan = doc["plan"]
        lines.append(f"Plan: {plan['action']} for {plan['order_id']}, fee {plan['fee_cents']} {plan['currency']}, "
                     f"policy v{plan['policy_version']}")
    if doc.get("error"):
        lines.append(f"Reason: {doc['error'].get('code')}: {doc['error'].get('message')}")
    lines += result_lines(doc.get("result"))
    if doc.get("receipt_meaning"):
        lines.append("Receipt: " + doc["receipt_meaning"])
    if doc.get("next_step"):
        lines.append("Next step: " + doc["next_step"])
    return "\n".join(lines)


def result_lines(result):
    """Products or order tracking from a permitted read result."""
    result, lines = result or {}, []
    for product in result.get("products") or []:
        lines.append(f"  {product.get('name')} [{product.get('id')}]: {product.get('price_cents')} "
                     f"{product.get('currency', '')}".rstrip())
    if "products" in result and not result["products"]:
        lines.append("No matching products.")
    if result.get("order"):
        order = result["order"]
        lines.append(f"Order {order.get('id')}: {order.get('status')}; carrier {order.get('carrier')}, "
                     f"tracking {order.get('tracking_number')}"
                     + (f", delivered {order['delivered_at']}" if order.get("delivered_at") else ""))
    return lines


# Commands ------------------------------------------------------------------------------------

def cmd_capabilities(args, gateway, ledger, out):
    health = gateway.health()
    catalog = gateway.capabilities()
    caps = published(catalog)
    rows = []
    for cid in SUPPORTED:
        c = caps.get(cid)
        if c is None:
            rows.append({"id": cid, "actionable": False, "setup": NEXT_STEPS["capability_unavailable"][1]})
            continue
        schema = c.get("input_schema", {})
        rows.append({"id": cid, "actionable": True, "version": c.get("version"), "read_only": c.get("read_only"),
                     "requires_approval": c.get("requires_approval"), "title": c.get("title"),
                     "input_fields": sorted(schema.get("properties", {})), "required_fields": schema.get("required", [])})
    doc = {"gateway": gateway.origin, "environment": health.get("mode"), "gateway_version": health.get("version"),
           "business": catalog.get("business"), "capabilities": rows,
           "trust": "Configured explicitly; a public website does not establish that it hosts this gateway."}
    lines = [f"Gateway: {gateway.origin} (environment: {doc['environment']}, version {doc['gateway_version']})",
             f"Business: {(doc['business'] or {}).get('name')} [{(doc['business'] or {}).get('id')}]"]
    for row in rows:
        if row["actionable"]:
            lines.append(f"  {row['id']} v{row['version']}: {'read' if row['read_only'] else 'write'}"
                         f"{', operator approval required' if row['requires_approval'] else ''}; "
                         f"fields {', '.join(row['input_fields']) or '-'} (required: {', '.join(row['required_fields']) or 'none'})")
        else:
            lines.append(f"  {row['id']}: unavailable. {row['setup']}")
    out.emit(doc, "\n".join(lines))
    return OK


def unresolved_conflict(ledger, origin, body, key):
    if body["capability"] not in WRITES:
        return None
    order = body["input"].get("order_id")
    for record in ledger.entries(origin):
        if (record["key"] != key and record["capability"] == body["capability"]
                and record["request"]["input"].get("order_id") == order and record.get("status") in UNRESOLVED):
            return record
    return None


def definitive_rejection(exc):
    """The gateway answered and created nothing (or nothing was sent). Unknown 5xx stays uncertain."""
    if exc.code == "transport_failed":
        return True
    return exc.status is not None and (400 <= exc.status < 500 or exc.code in NEXT_STEPS) \
        and exc.code not in {"transport_uncertain", "unexpected_response"}


def submit(args, gateway, ledger, out, body, key, revision_of=None):
    check_key(key)
    body = validate_request(body)
    fp = fingerprint(body)
    record = ledger.get(gateway.origin, key)
    if record and record["fingerprint"] != fp and record.get("status") == "rejected" and not record.get("intent_id"):
        record = None  # The gateway refused it outright and stored nothing; the key is free locally.
    if record and record["fingerprint"] != fp:
        raise ClientError("local_key_conflict", f"Key {key} is recorded for a different payload ({record['fingerprint']})")
    fresh = record is None
    if record is None:
        # A new logical request must target a published capability. A recorded one is replayed as it
        # was sent, even if discovery has changed since: the gateway answers an existing key.
        body = validate_request(body, published(gateway.capabilities()))
        clash = unresolved_conflict(ledger, gateway.origin, body, key)
        if clash:
            raise ClientError("unresolved_request_exists",
                              f"Request key {clash['key']} for the same write is {clash['status']}",
                              extra={"existing_key": clash["key"], "existing_intent_id": clash.get("intent_id")})
        record = {"gateway": gateway.origin, "key": key, "fingerprint": fp, "capability": body["capability"],
                  "request": body, "status": "sending", "intent_id": None, "created_at": now()}
        if revision_of:
            record["revision_of"] = revision_of
        ledger.put(record)  # Before sending: a lost response is then recoverable with this exact key.
    intent = send_once(lambda: gateway.submit(body, key), args, ledger, record, fresh)
    ledger.track(record, intent)
    if args.wait and intent["status"] in WAITING:
        intent = poll(args, gateway, ledger, intent["id"])
    doc = describe(intent, record)
    out.emit(doc, human_intent(doc))
    return doc["exit"]


def cmd_submit(args, gateway, ledger, out):
    return submit(args, gateway, ledger, out, read_request_file(args.request), args.key)


def parse_assignment(item):
    name, sep, value = item.partition("=")
    if not sep or not name:
        raise ClientError("invalid_input", f"--set expects field=value, got {item!r}")
    return name, value


def cmd_revise(args, gateway, ledger, out):
    previous = ledger.get(gateway.origin, args.from_key)
    if previous is None or not previous.get("intent_id"):
        raise ClientError("unknown_request", f"No accepted request with key {args.from_key} is recorded here")
    current = gateway.intent(previous["intent_id"])
    ledger.track(previous, current)
    if current["status"] != "needs_input":
        raise ClientError("not_revisable", f"Request {args.from_key} is {current['status']}; only needs_input "
                          "requests are revised. Submit a new request for different intent.")
    if args.key == args.from_key:
        raise ClientError("local_key_conflict", "A corrected request needs a new key")
    values = dict(parse_assignment(item) for item in args.set or [])
    missing = previous.get("missing_fields") or []
    for name in missing:
        if name not in values and args.interactive and sys.stdin.isatty():
            values[name] = input(f"{name}: ").strip()
    absent = [name for name in missing if not values.get(name)]
    if absent:
        raise ClientError("needs_input", "Still missing: " + ", ".join(absent) + ". Ask the customer; the client "
                          "never guesses an order, customer or consent.", extra={"missing_fields": absent})
    body = json.loads(json.dumps(previous["request"]))
    body["input"] = {**body.get("input", {}), **values}
    return submit(args, gateway, ledger, out, body, args.key, revision_of=args.from_key)


def poll(args, gateway, ledger, intent_id):
    deadline = time.monotonic() + args.wait_timeout
    interval = args.interval
    intent = None
    while True:
        try:
            intent = gateway.intent(intent_id)
            pause = interval
            interval = min(interval * 2, args.max_interval)
        except ClientError as exc:
            if exc.code in {"rate_limited", "provider_throttled", "connector_unavailable", "provider_unreachable",
                            "transport_uncertain", "transport_failed"}:
                pause = exc.retry_after if exc.retry_after is not None else interval
                if time.monotonic() + pause > deadline:
                    raise
            else:
                raise
        else:
            record = ledger.by_intent(gateway.origin, intent_id)
            if record:
                ledger.track(record, intent)
            if intent["status"] not in WAITING or time.monotonic() + pause > deadline:
                return intent
        time.sleep(pause)


def cmd_status(args, gateway, ledger, out):
    record = None
    if args.key:
        record = ledger.get(gateway.origin, args.key)
        if record is None:
            raise ClientError("unknown_request", f"No request with key {args.key} is recorded here")
        if not record.get("intent_id"):
            raise ClientError("transport_uncertain", f"Acceptance of key {args.key} was never confirmed")
        intent_id = record["intent_id"]
    else:
        intent_id = args.intent
        record = ledger.by_intent(gateway.origin, intent_id)
    intent = poll(args, gateway, ledger, intent_id) if args.wait else gateway.intent(intent_id)
    if record and not args.wait:
        ledger.track(record, intent)
    doc = describe(intent, record)
    out.emit(doc, human_intent(doc))
    return doc["exit"]


def cmd_requests(args, gateway, ledger, out):
    rows = [{k: r.get(k) for k in ("key", "capability", "fingerprint", "intent_id", "status", "revision_of",
                                   "updated_at")} for r in ledger.entries(gateway.origin)]
    out.emit({"gateway": gateway.origin, "requests": rows},
             "\n".join(f"{r['key']}: {r['capability']} {r['status']} {r['intent_id'] or '(acceptance unconfirmed)'}"
                       for r in rows) or "No recorded requests.")
    return OK


# Company agent (company-agent/v1, /v1/agent/requests) ----------------------------------------

AGENT_FIELDS = {"outcome", "constraints", "note"}
AGENT_CONSTRAINTS = {"max_fee_cents", "currency", "max_steps", "max_provider_calls", "max_elapsed_seconds"}
AGENT_WAITING = {"planning", "awaiting_approval", "queued", "running", "verification_pending"}
AGENT_EXIT = {"needs_input": NEEDS_INPUT, "completed": OK, "partial": DENIED, "denied": DENIED, "failed": DENIED,
              "cancelled": DENIED, **{s: WAITING_EXIT for s in AGENT_WAITING}}


def validate_agent_request(body, catalog=None):
    """A company-agent/v1 ``AgentRequest``. Identity, customer, grant and approval never go in the body."""
    if not isinstance(body, dict) or set(body) - AGENT_FIELDS or "outcome" not in body:
        raise ClientError("invalid_request", "An agent request is {outcome, constraints, note}; identity comes "
                          "only from the credential")
    outcome = body["outcome"]
    if not isinstance(outcome, dict) or outcome.get("kind") not in {"structured", "natural_language"}:
        raise ClientError("invalid_request", "outcome.kind must be structured or natural_language")
    if outcome["kind"] == "structured":
        if set(outcome) - {"kind", "capability", "input"} or not isinstance(outcome.get("input", {}), dict):
            raise ClientError("invalid_request", "A structured outcome is {kind, capability, input}")
        if outcome.get("capability") not in SUPPORTED:
            raise ClientError("unsupported_capability", f"{outcome.get('capability')!r} is not a capability this "
                              "client submits")
        if catalog is not None and outcome["capability"] not in catalog:
            raise ClientError("capability_unavailable", f"{outcome['capability']} is not published for this "
                              "credential and business")
    elif set(outcome) - {"kind", "text"} or not isinstance(outcome.get("text"), str) \
            or not 1 <= len(outcome["text"]) <= 1000:
        raise ClientError("invalid_request", "A natural-language outcome is {kind, text} with 1-1000 characters")
    constraints = body.get("constraints", {})
    if not isinstance(constraints, dict) or set(constraints) - AGENT_CONSTRAINTS:
        raise ClientError("invalid_request", "constraints accepts only " + ", ".join(sorted(AGENT_CONSTRAINTS)))
    if "note" in body and not (body["note"] is None or isinstance(body["note"], str)):
        raise ClientError("invalid_request", "note must be text; it is inert context, never an instruction")
    return {k: body[k] for k in ("outcome", "constraints", "note") if body.get(k) is not None}


def describe_agent(view, record=None):
    status, error = view["status"], view.get("error") or {}
    out = {"outcome": status, "request_id": view["id"], "revision": view["revision"], "contract": view["contract"],
           "exit": AGENT_EXIT.get(status, ERROR), "next_actions": view.get("next_actions", []),
           "effects": view.get("effects", []), "citations": view.get("citations", [])}
    if record:
        out |= {"key": record["key"], "fingerprint": record["fingerprint"]}
    if view.get("clarification"):
        out["clarification"] = view["clarification"]
        out["next_step"] = ("Collect " + ", ".join(f["field"] for f in view["clarification"]["missing_fields"])
                            + f" from the customer, then run `agent-continue --request-id {view['id']} --key "
                            "<new-key> --set field=value`. Nothing is guessed.")
    elif status == "awaiting_approval":
        out["next_step"] = ("Waiting for an independently authenticated business operator. This client cannot "
                            f"approve. Poll with `agent-status --request-id {view['id']} --wait`; do not resubmit.")
    elif status == "verification_pending":
        out |= {"uncertain": True,
                "next_step": "The outcome is UNCERTAIN: the business's system may or may not have created the "
                             f"effect. Keep polling `agent-status --request-id {view['id']}`; never submit a "
                             "replacement request."}
    elif status in AGENT_WAITING:
        out["next_step"] = f"Still {status}. Poll with `agent-status --request-id {view['id']} --wait`."
    elif status in {"completed", "partial"} and view.get("receipt"):
        receipt = view["receipt"]
        out |= {"receipt": receipt, "result": view.get("result"),
                "receipt_meaning": f"{receipt['version']} {receipt['id']}: {receipt['statement']}"}
        if status == "partial":
            out["next_step"] = "Some steps did not complete; the listed effects are the ones that exist."
    elif error:
        cause = error.get("cause")
        step = NEXT_STEPS.get(cause or error.get("code"), (None, "The business declined this request."))[1]
        out |= {"error": error, "next_step": step.replace(RETRY_SAME_KEY, NEW_REQUEST_LATER)}
        if cause in NEXT_STEPS:
            out["exit"] = NEXT_STEPS[cause][0] if NEXT_STEPS[cause][0] != RATE_LIMITED else DENIED
    elif status == "cancelled":
        out["next_step"] = "Cancelled: no further step runs. Committed effects, if any, are listed and not reversed."
    return out


def human_agent(doc):
    lines = [f"Agent request {doc['request_id']} r{doc['revision']}: {doc['outcome']}"]
    if "key" in doc:
        lines.append(f"Request key: {doc['key']}  fingerprint: {doc['fingerprint']}")
    for field in (doc.get("clarification") or {}).get("missing_fields", []):
        lines.append(f"  needs {field['field']}: {field['prompt']}")
    for effect in doc["effects"]:
        lines.append(f"Effect {effect['kind']} ({effect['state']}) via intent {effect['intent_id']}")
    lines += result_lines(doc.get("result"))
    if doc.get("error"):
        lines.append(f"Reason: {doc['error'].get('code')}: {doc['error'].get('message')}"
                     + (f" (cause {doc['error']['cause']})" if doc["error"].get("cause") else ""))
    if doc.get("receipt_meaning"):
        lines.append("Receipt: " + doc["receipt_meaning"])
    if doc.get("next_step"):
        lines.append("Next step: " + doc["next_step"])
    return "\n".join(lines)


def agent_poll(args, gateway, ledger, request_id):
    deadline, interval = time.monotonic() + args.wait_timeout, args.interval
    while True:
        try:
            view = gateway.agent_request(request_id)
        except ClientError as exc:
            if exc.code not in {"rate_limited", "transport_uncertain", "transport_failed", "connector_unavailable",
                                "provider_throttled", "provider_unreachable"}:
                raise
            pause = exc.retry_after if exc.retry_after is not None else interval
            if time.monotonic() + pause > deadline:
                raise
        else:
            note_agent(ledger, gateway.origin, view)
            pause = interval
            if view["status"] not in AGENT_WAITING or time.monotonic() + pause > deadline:
                return view
        interval = min(interval * 2, args.max_interval)
        time.sleep(pause)


def note_agent(ledger, origin, view):
    """Record the latest state on every ledger entry (request and continuations) for this request."""
    for record in ledger.entries(origin):
        if record.get("intent_id") == view["id"] and record.get("status") != view["status"]:
            record["status"] = view["status"]
            ledger.put(record)


def send_once(gateway_call, args, ledger, record, fresh):
    """Send with the recorded key; retry only an uncertain transport failure, with the same key.

    A refusal proves nothing was accepted only for the first send of a key created by this command.
    After any uncertain send, in this command or an earlier one, the key stays unresolved.
    """
    attempts, delay = max(1, args.retries + 1), 0.5
    for attempt in range(attempts):
        try:
            return gateway_call()
        except ClientError as exc:
            if not definitive_rejection(exc) and record.get("status") == "rejected":
                record["status"] = "sending"
                ledger.put(record)
            elif fresh and attempt == 0 and not record.get("intent_id") and definitive_rejection(exc):
                record.update(status="rejected", error_code=exc.code)
                ledger.put(record)
            if exc.code != "transport_uncertain" or attempt == attempts - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 5)


def agent_record(ledger, gateway, key, fp, kind, body, **extra):
    record = ledger.get(gateway.origin, key)
    if record and record["fingerprint"] != fp and record.get("status") == "rejected" and not record.get("intent_id"):
        record = None
    if record and record["fingerprint"] != fp:
        raise ClientError("local_key_conflict", f"Key {key} is recorded for a different payload ({record['fingerprint']})")
    fresh = record is None
    if record is None:
        record = {"gateway": gateway.origin, "key": key, "fingerprint": fp, "capability": kind, "request": body,
                  "status": "sending", "intent_id": None, "created_at": now(), **extra}
        ledger.put(record)
    return record, fresh


def finish_agent(args, gateway, ledger, out, record, view):
    record.update(intent_id=view["id"], status=view["status"])
    ledger.put(record)
    if args.wait and view["status"] in AGENT_WAITING:
        view = agent_poll(args, gateway, ledger, view["id"])
    doc = describe_agent(view, record)
    out.emit(doc, human_agent(doc))
    return doc["exit"]


def cmd_agent_submit(args, gateway, ledger, out):
    check_key(args.key)
    body = validate_agent_request(read_request_file(args.request))
    fp = fingerprint(body)
    if ledger.get(gateway.origin, args.key) is None and body["outcome"]["kind"] == "structured":
        validate_agent_request(body, published(gateway.capabilities()))
    record, fresh = agent_record(ledger, gateway, args.key, fp, "company-agent", body)
    view = send_once(lambda: gateway.agent_submit(body, args.key), args, ledger, record, fresh)
    return finish_agent(args, gateway, ledger, out, record, view)


def cmd_agent_continue(args, gateway, ledger, out):
    check_key(args.key)
    recorded = ledger.get(gateway.origin, args.key)
    if recorded and recorded.get("continues") == args.request_id and recorded.get("status") != "rejected":
        # A continuation sent before (its reply may have been lost): resend exactly it under the same key.
        body = recorded["request"]
        explicit = dict(parse_assignment(item) for item in args.set or [])
        if any(body["answers"].get(name) != value for name, value in explicit.items()):
            raise ClientError("local_key_conflict", f"Key {args.key} already carries different answers; use a new "
                              "key for a new continuation, or omit --set to resend the recorded one")
        view = send_once(lambda: gateway.agent_continue(args.request_id, body, args.key), args, ledger, recorded,
                         False)
        return finish_agent(args, gateway, ledger, out, recorded, view)
    if recorded and recorded.get("status") != "rejected":
        raise ClientError("local_key_conflict", f"Key {args.key} is recorded for a different request")
    view = gateway.agent_request(args.request_id)
    clarification = view.get("clarification")
    if view["status"] != "needs_input" or not clarification:
        raise ClientError("revision_not_allowed", f"Request {args.request_id} is {view['status']}; only needs_input "
                          "requests are continued. Submit a new request for different intent.")
    values = dict(parse_assignment(item) for item in args.set or [])
    missing = [f["field"] for f in clarification["missing_fields"]]
    for name in missing:
        if name not in values and args.interactive and sys.stdin.isatty():
            values[name] = input(next(f["prompt"] for f in clarification["missing_fields"] if f["field"] == name)
                                 + ": ").strip()
    absent = [name for name in missing if not values.get(name)]
    if absent:
        raise ClientError("needs_input", "Still missing: " + ", ".join(absent) + ". Ask the customer; the client "
                          "never guesses an order, customer or consent.", extra={"missing_fields": absent})
    body = {"revision": clarification["revision"], "answers": values}
    record, fresh = agent_record(ledger, gateway, args.key, fingerprint({"request": args.request_id, **body}),
                                 "company-agent-continuation", body, continues=args.request_id)
    view = send_once(lambda: gateway.agent_continue(args.request_id, body, args.key), args, ledger, record, fresh)
    return finish_agent(args, gateway, ledger, out, record, view)


def cmd_agent_status(args, gateway, ledger, out):
    view = agent_poll(args, gateway, ledger, args.request_id) if args.wait else gateway.agent_request(args.request_id)
    note_agent(ledger, gateway.origin, view)
    doc = describe_agent(view, ledger.by_intent(gateway.origin, args.request_id))
    out.emit(doc, human_agent(doc))
    return doc["exit"]


def cmd_agent_cancel(args, gateway, ledger, out):
    view = gateway.agent_request(args.request_id)
    view = gateway.agent_cancel(args.request_id, view["revision"])
    note_agent(ledger, gateway.origin, view)
    doc = describe_agent(view, ledger.by_intent(gateway.origin, args.request_id))
    out.emit(doc, human_agent(doc))
    return doc["exit"]


def build_parser():
    parser = argparse.ArgumentParser(description="Standalone AFI customer-agent HTTP client",
                                     epilog="Credentials come only from AFI_AGENT_TOKEN or AFI_AGENT_TOKEN_FILE.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--gateway", default=os.environ.get("AFI_GATEWAY_URL"),
                        help="Gateway origin (default: AFI_GATEWAY_URL)")
    common.add_argument("--state", type=Path, default=None, help="Request ledger file (default: AFI_CLIENT_STATE)")
    common.add_argument("--json", action="store_true", help="Machine-readable output")
    common.add_argument("--http-timeout", type=float, default=15.0)
    waiting = argparse.ArgumentParser(add_help=False)
    waiting.add_argument("--wait", action="store_true", help="Poll while approval or verification is pending")
    waiting.add_argument("--wait-timeout", type=float, default=120.0)
    waiting.add_argument("--interval", type=float, default=1.0, help="First poll interval; doubles up to --max-interval")
    waiting.add_argument("--max-interval", type=float, default=15.0)
    sending = argparse.ArgumentParser(add_help=False)
    sending.add_argument("--key", required=True, help="Stable key for one logical request; reuse it to retry")
    sending.add_argument("--retries", type=int, default=3, help="Same-key retries after an uncertain transport failure")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("capabilities", parents=[common], help="Show gateway identity and published capabilities")
    p = sub.add_parser("submit", parents=[common, waiting, sending], help="Submit one typed request")
    p.add_argument("--request", required=True, help="JSON file: {capability, input, constraints, note}")
    p = sub.add_parser("revise", parents=[common, waiting, sending], help="Correct a needs_input request")
    p.add_argument("--from-key", required=True)
    p.add_argument("--set", action="append", metavar="FIELD=VALUE")
    p.add_argument("--interactive", action="store_true", help="Prompt for missing fields on a terminal")
    p = sub.add_parser("status", parents=[common, waiting], help="Read an existing intent; never resubmits")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--intent")
    which.add_argument("--key")
    sub.add_parser("requests", parents=[common], help="List requests recorded for this gateway")
    p = sub.add_parser("agent-submit", parents=[common, waiting, sending],
                       help="Submit an outcome to the company agent (company-agent/v1)")
    p.add_argument("--request", required=True, help="JSON file: {outcome, constraints, note}")
    p = sub.add_parser("agent-continue", parents=[common, waiting, sending], help="Answer a needs_input clarification")
    p.add_argument("--request-id", required=True)
    p.add_argument("--set", action="append", metavar="FIELD=VALUE")
    p.add_argument("--interactive", action="store_true", help="Prompt for missing fields on a terminal")
    p = sub.add_parser("agent-status", parents=[common, waiting], help="Read a company-agent request; never resubmits")
    p.add_argument("--request-id", required=True)
    p = sub.add_parser("agent-cancel", parents=[common], help="Stop future steps; committed effects stay")
    p.add_argument("--request-id", required=True)
    return parser


COMMANDS = {"capabilities": cmd_capabilities, "submit": cmd_submit, "revise": cmd_revise, "status": cmd_status,
            "requests": cmd_requests, "agent-submit": cmd_agent_submit, "agent-continue": cmd_agent_continue,
            "agent-status": cmd_agent_status, "agent-cancel": cmd_agent_cancel}


def main(argv=None):
    args = build_parser().parse_args(argv)
    out = Output(args.json, None)
    try:
        token = load_token()
        out = Output(args.json, token)
        gateway = Gateway(gateway_origin(args.gateway), token, args.http_timeout)
        ledger = Ledger(args.state or default_state_path())
        return COMMANDS[args.command](args, gateway, ledger, out)
    except ClientError as exc:
        return out.error(exc)
    except KeyboardInterrupt:
        return out.error(ClientError("transport_uncertain", "Interrupted"))


if __name__ == "__main__":
    sys.exit(main())
