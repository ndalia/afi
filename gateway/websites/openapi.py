"""Read an operator-supplied OpenAPI 3 document and propose how it maps onto connector HTTP protocol v1.

Ported from draft #46 (devin/1794652873-openapi-onboarding, gateway/onboarding/spec.py).
Changes: JSON only, bounded document size/depth/node count and operation count, external
``$ref`` values are counted and never followed, and the proposed profile names no
credential reference. The output is a proposal only; nothing is bound or published.

The http connector (gateway/commerce/http_connector.py) calls fixed routes under its
``base_url``. Each route is a requirement here; an endpoint in the spec either has
that exact shape ("ready"), serves the same purpose in another shape and needs an
adapter route in front of it ("needs_adapter"), only partly serves it ("partial"),
or is absent ("missing"). The spec is untrusted text: nothing here is fetched,
executed or enabled, and guarantees the spec suggests are reported as unconfirmed.
"""
from collections import Counter
from dataclasses import asdict, dataclass, field
import json
import re
from typing import Any
from urllib.parse import urlsplit

from gateway.company import CompanyProfile

METHODS = ("get", "post", "put", "patch", "delete")
MAX_SPEC_BYTES = 2_000_000
MAX_NODES = 200_000
MAX_DEPTH = 64
MAX_OPERATIONS = 2_000
IDEMPOTENCY_HEADERS = {"idempotency-key", "idempotency_key", "x-idempotency-key"}
KEY_PARAM_WORDS = ("operation", "idempot", "reference", "client", "external", "key")
INTERNAL_SEGMENTS = {"_admin", "admin", "internal", "_internal", "debug"}


class SpecError(ValueError):
    """The input is not an OpenAPI 3 document this prototype can read."""


@dataclass(frozen=True)
class Requirement:
    id: str
    label: str
    method: str
    route: str
    capability: str
    role: str


REQUIREMENTS = (
    Requirement("order_lookup", "Order lookup", "GET", "/v1/customers/{}/orders/{}", "orders.track", "read"),
    Requirement("return_create", "Return creation", "POST", "/v1/returns", "returns.create", "write"),
    Requirement("return_lookup", "Return lookup by operation key", "GET", "/v1/returns/{}", "returns.create", "verify"),
    Requirement("order_evidence", "Order eligibility evidence", "GET", "/v1/customers/{}/orders/{}/evidence",
                "returns.create", "read"),
    Requirement("product_search", "Product search", "GET", "/v1/products", "products.search", "read"),
)


@dataclass
class Endpoint:
    method: str
    path: str
    operation_id: str | None
    summary: str | None
    path_params: list[str]
    headers: list[str]
    query: list[str]
    static_words: list[str]
    text_words: set[str]

    @property
    def shape(self) -> str:
        return "/".join("{}" if s.startswith("{") else s for s in self.path.split("/"))

    @property
    def ends_with_param(self) -> bool:
        return self.path.rstrip("/").split("/")[-1].startswith("{")

    def label(self) -> str:
        return f"{self.method} {self.path}"


@dataclass
class Match:
    requirement: str
    label: str
    capability: str
    role: str
    expected: str
    status: str  # ready | needs_adapter | partial | missing
    endpoint: str | None = None
    operation_id: str | None = None
    notes: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)


@dataclass
class Proposal:
    title: str
    spec_version: str
    base_url: str | None
    matches: list[Match]
    guarantees: list[dict]
    missing: list[str]
    write: dict
    profile: dict
    ignored: list[str]
    endpoint_count: int
    external_refs_ignored: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def _words(text: str | None) -> list[str]:
    if not text:
        return []
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def _resolve(spec: dict, value: Any) -> Any:
    seen = 0
    while isinstance(value, dict) and isinstance(value.get("$ref"), str) and seen < 10:
        ref = value["$ref"]
        if not ref.startswith("#/"):
            return {}
        target: Any = spec
        for part in ref[2:].split("/"):
            target = target.get(part.replace("~1", "/").replace("~0", "~"), {}) if isinstance(target, dict) else {}
        value, seen = target, seen + 1
    return value if isinstance(value, dict) else {}


def _measure(document: Any) -> int:
    """Return the number of external $ref values; reject documents beyond the complexity bounds."""
    nodes, external, stack = 0, 0, [(document, 0)]
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES or depth > MAX_DEPTH:
            raise SpecError("The spec exceeds the inspection complexity limit")
        if isinstance(value, dict):
            ref = value.get("$ref")
            if isinstance(ref, str) and not ref.startswith("#/"):
                external += 1
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
    return external


def load(text_or_document: str | bytes | dict) -> dict:
    if isinstance(text_or_document, dict):
        document = text_or_document
    else:
        raw = text_or_document if isinstance(text_or_document, bytes) else text_or_document.encode()
        if len(raw) > MAX_SPEC_BYTES:
            raise SpecError("The spec is larger than 2 MB")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SpecError("The spec is not valid UTF-8 JSON") from None
        except RecursionError:
            raise SpecError("The spec exceeds the inspection complexity limit") from None
    _measure(document)
    if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith("3"):
        raise SpecError("Only OpenAPI 3.x documents are supported (no 'openapi: 3.x' field found)")
    if not isinstance(document.get("paths"), dict) or not document["paths"]:
        raise SpecError("The spec has no paths")
    return document


def endpoints(spec: dict) -> tuple[list[Endpoint], list[str]]:
    found, ignored = [], []
    for path, item in spec["paths"].items():
        if not isinstance(path, str) or not isinstance(item, dict):
            continue
        item = _resolve(spec, item)
        segments = [s for s in path.split("/") if s]
        shared = item.get("parameters") or []
        for method in METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            if len(found) + len(ignored) >= MAX_OPERATIONS:
                raise SpecError("The spec declares more operations than the inspection limit")
            if INTERNAL_SEGMENTS & {s.lower() for s in segments}:
                ignored.append(f"{method.upper()} {path}")
                continue
            params = [_resolve(spec, p) for p in [*shared, *(operation.get("parameters") or [])]]
            by_place: dict[str, list[str]] = {"path": [], "header": [], "query": []}
            for p in params:
                if isinstance(p.get("name"), str) and p.get("in") in by_place:
                    by_place[p["in"]].append(p["name"])
            static = [w for s in segments if not s.startswith("{") for w in _words(s)]
            text = set(_words(operation.get("operationId"))) | set(_words(operation.get("summary")))
            text |= {w for tag in operation.get("tags") or [] if isinstance(tag, str) for w in _words(tag)}
            found.append(Endpoint(method.upper(), path, operation.get("operationId"), operation.get("summary"),
                                  by_place["path"], by_place["header"], by_place["query"], static, text))
    return found, ignored


def _score(requirement: str, e: Endpoint) -> tuple[int, list[str]]:
    words = set(e.static_words)
    last_static = next((w for w in reversed(e.path.split("/")) if w and not w.startswith("{")), "")
    last_words = set(_words(last_static))
    customer_scoped = any("customer" in p.lower() for p in e.path_params)
    notes: list[str] = []
    if requirement == "order_lookup":
        if e.method != "GET" or "order" not in last_words or not e.ends_with_param or "return" in words:
            return 0, []
        if not customer_scoped:
            notes.append("Not scoped to a customer in the path; ownership must be enforced by the adapter")
        return 5 + customer_scoped, notes
    if requirement == "order_evidence":
        if e.method != "GET" or "order" not in words or e.ends_with_param:
            return 0, []
        if last_words & {"evidence", "eligibility", "returnability"} or {"eligibility", "evidence"} & e.text_words:
            return 5, notes
        return 0, []
    if requirement == "product_search":
        if e.method != "GET" or e.ends_with_param or not last_words & {"product", "catalog"}:
            return 0, []
        return 5 + bool(e.query), notes
    if requirement == "return_create":
        if e.method != "POST" or e.ends_with_param or not last_words & {"return", "rma"}:
            return 0, []
        if not {h.lower() for h in e.headers} & IDEMPOTENCY_HEADERS:
            notes.append("No Idempotency-Key header documented, so a lost response cannot be replayed safely")
        return 5, notes
    if requirement == "return_lookup":
        if e.method != "GET" or not e.ends_with_param or not last_words & {"return", "rma"}:
            return 0, []
        return 5, notes
    raise KeyError(requirement)


def _by_key(e: Endpoint) -> bool:
    param = e.path_params[-1].lower() if e.path_params else ""
    return any(word in param for word in KEY_PARAM_WORDS)


def _base_url(spec: dict, prefix: str) -> str | None:
    servers = spec.get("servers") or []
    server = servers[0] if servers and isinstance(servers[0], dict) else {}
    url = server.get("url")
    if not isinstance(url, str) or not urlsplit(url).scheme:
        return None
    for name, variable in (server.get("variables") or {}).items():
        if isinstance(variable, dict) and "default" in variable:
            url = url.replace("{" + name + "}", str(variable["default"]))
    return url.rstrip("/") + prefix


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40].rstrip("_")
    return slug if slug and slug[0].isalpha() else f"company_{slug}".rstrip("_")


def propose(document: str | dict, *, tenant_id: str | None = None, display_name: str | None = None) -> Proposal:
    spec = load(document)
    external_refs = _measure(spec)
    info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
    title = str(info.get("title") or "Unnamed API")[:120]
    found, ignored = endpoints(spec)

    best: dict[str, tuple[Endpoint, list[str]] | None] = {}
    alternatives: dict[str, list[str]] = {}
    for r in REQUIREMENTS:
        # A route the http connector can call as-is outranks a heuristically better-scored one.
        scored = sorted(((s, n, e) for e in found for s, n in [_score(r.id, e)] if s),
                        key=lambda t: (not (t[2].method == r.method and t[2].shape.endswith(r.route)), -t[0]))
        best[r.id] = (scored[0][2], scored[0][1]) if scored else None
        alternatives[r.id] = [e.label() for _, _, e in scored[1:4]]

    # The http connector needs every route under one base_url, so a ready route must share the prefix.
    prefixes = {}
    for r in REQUIREMENTS:
        hit = best[r.id]
        if hit and hit[0].method == r.method and hit[0].shape.endswith(r.route):
            prefixes[r.id] = hit[0].shape[: len(hit[0].shape) - len(r.route)]
    prefix = Counter(prefixes.values()).most_common(1)[0][0] if prefixes else ""

    matches = []
    for r in REQUIREMENTS:
        hit = best[r.id]
        match = Match(r.id, r.label, r.capability, r.role, f"{r.method} {{base_url}}{r.route.replace('{}', '{id}')}",
                      "missing", alternatives=alternatives[r.id])
        if hit:
            e, notes = hit
            match.endpoint, match.operation_id, match.notes = e.label(), e.operation_id, list(notes)
            ready_shape = prefixes.get(r.id) == prefix and "{" not in prefix
            match.status = "ready" if ready_shape else "needs_adapter"
            if not ready_shape:
                match.notes.append("Shape differs from the http connector route; put an adapter route in front of it")
            if r.id == "return_lookup" and not _by_key(e):
                match.status = "partial"
                match.notes.append(f"Looks up by the provider's own id ({e.path_params[-1] if e.path_params else '?'}), "
                                   "not by the gateway's operation key, so a lost write cannot be reconciled")
        matches.append(match)
    by_id = {m.requirement: m for m in matches}

    create, lookup = best["return_create"], best["return_lookup"]
    guarantees = [
        {"setting": "idempotent_writes", "proposed": False,
         "spec_suggests": bool(create and {h.lower() for h in create[0].headers} & IDEMPOTENCY_HEADERS),
         "evidence": (f"{create[0].label()} documents an Idempotency-Key header"
                      if create and {h.lower() for h in create[0].headers} & IDEMPOTENCY_HEADERS
                      else "No return-creation endpoint with an Idempotency-Key header"),
         "confirm": "Never from a spec: needs sandbox evidence under the write-enablement gate"},
        {"setting": "lookup_by_operation", "proposed": False,
         "spec_suggests": by_id["return_lookup"].status == "ready",
         "evidence": (f"{lookup[0].label()} looks up a return by a client key" if lookup and _by_key(lookup[0])
                      else "No return lookup by a client-supplied key"),
         "confirm": "Operator confirms before the verifier is used"},
        {"setting": "absence_authoritative_after_seconds", "proposed": None, "spec_suggests": False,
         "evidence": "An OpenAPI spec cannot say when 'not found' proves a write did not commit",
         "confirm": "Unset: absence never proves non-commit, so an ambiguous write stays unresolved"},
    ]

    tenant = tenant_id or _slug(title)
    ready = {m.requirement for m in matches if m.status == "ready"}
    capabilities = [c for c, need in (("products.search", "product_search"), ("orders.track", "order_lookup"))
                    if need in ready]
    roles = ["read"] + (["verify"] if "return_lookup" in ready else [])
    base_url = _base_url(spec, prefix)
    profile = {
        "tenant_id": tenant, "display_name": display_name or title, "environment": "sandbox", "currency": "USD",
        "capabilities": capabilities,
        "connectors": [{"id": "company_api", "kind": "http", "provider": title[:80], "roles": roles,
                        "settings": {"base_url": base_url or "https://api.example.invalid", "timeout_ms": 5000,
                                     "idempotent_writes": False, "lookup_by_operation": False},
                        "credential_ref": None}],
        "bindings": {"read": "company_api", **({"verify": "company_api"} if "verify" in roles else {})},
    }
    CompanyProfile.model_validate(profile)

    missing = [f"{m.label}: no endpoint found" for m in matches if m.status == "missing"]
    missing += [f"{m.label}: {m.endpoint} needs an adapter route" for m in matches if m.status == "needs_adapter"]
    missing += [f"{m.label}: {m.notes[-1]}" for m in matches if m.status == "partial"]
    if any(m.status == "needs_adapter" for m in matches):
        missing.append("Base URL: once an adapter serves the http connector routes, point base_url at the adapter")
    if base_url is None:
        missing.append("Base URL: the spec has no absolute server URL; the operator must supply one")
    write = {
        "endpoint": by_id["return_create"].endpoint, "status": "not_enabled",
        "reason": ("Spec-derived mappings never enable writes. returns.create stays unbound until the "
                   "write-enablement gate in docs/connectors/README.md is met with sandbox evidence."),
    }
    if external_refs:
        missing.append(f"References: {external_refs} external $ref value(s) were not followed")
    return Proposal(title, str(spec.get("openapi")), base_url, matches, guarantees, missing, write, profile,
                    ignored, len(found), external_refs)
