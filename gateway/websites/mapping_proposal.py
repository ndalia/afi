"""Draft a ``mapped_http`` mapping from a sample response or an OpenAPI document.

The output is a proposal for an operator to review, never a binding: nothing here is
published or enabled, the sample and spec are untrusted text, and a proposal is
read-only by construction. A preview applies the draft to the sample through the same
code the connector runs, so the operator sees exactly the records agents would get.
"""
import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from ..commerce.contract import InvalidEvidence, Order, Product, parse
from ..commerce.mapping import ReadMapping, build, load_mapping, select
from ..commerce.registry import ConnectorConfigError
from ..company import CompanyProfile, looks_secret
from . import inspection, openapi
from .egress import EgressPolicy

LIST_KEYS = ("data", "products", "items", "results", "records", "catalog", "nodes", "edges")
MAX_DEPTH = 3
PREVIEW = 3
PRODUCT_FIELDS = {
    "id": ("id", "sku", "handle", "productid", "uuid", "slug"),
    "name": ("name", "title", "productname", "displayname"),
    "description": ("description", "summary", "shortdescription", "subtitle", "bodyhtml"),
    "price_cents": ("pricecents", "unitpricecents", "amountcents", "price", "unitprice", "amount", "priceamount",
                    "saleprice"),
    "currency": ("currency", "currencycode", "pricecurrency", "pricecurrencycode"),
    "inventory": ("inventory", "inventoryquantity", "stock", "stocklevel", "quantity", "available", "quantityavailable"),
}
ORDER_FIELDS = {
    "id": ("id", "orderid", "number", "ordernumber", "name"),
    "customer_id": ("customerid", "customer.id", "customerid", "userid", "buyerid"),
    "status": ("status", "state", "fulfillmentstatus", "orderstatus"),
    "total_cents": ("totalcents", "totalpricecents", "amountcents", "total", "totalprice", "amount", "grandtotal"),
    "delivered_at": ("deliveredat", "deliverydate", "delivered"),
    "currency": ("currency", "currencycode"),
    "carrier": ("carrier", "shippingcarrier", "trackingcompany"),
    "tracking_number": ("trackingnumber", "tracking", "trackingcode"),
}
DESCRIPTION_HINTS = ("category", "categories", "type", "producttype", "tags", "vendor", "brand", "benefits", "features")
SEARCH_PARAMS = ("q", "query", "search", "term", "keyword", "keywords")
CENT_SYNONYMS = ("pricecents", "unitpricecents", "amountcents", "totalcents", "totalpricecents")


class ProposalError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _flatten(record: Any, prefix: str = "", depth: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(record, dict) or depth >= MAX_DEPTH:
        return out
    for key, value in list(record.items())[:100]:
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_$-]+", key):
            continue
        selector = f"{prefix}.{key}" if prefix else key
        out[selector] = value
        out.update(_flatten(value, selector, depth + 1))
    return out


def find_items(body: Any) -> tuple[str | None, list]:
    """The selector of the record list in a response: the root list or a known wrapper key."""
    if isinstance(body, list):
        if body and all(isinstance(v, dict) for v in body[:5]):
            return None, body
        raise ProposalError("no_record_list", "The response is an empty list or not a list of records")
    if isinstance(body, dict):
        for key in (*LIST_KEYS, *body.keys()):
            value = body.get(key)
            if isinstance(value, list) and value and all(isinstance(v, dict) for v in value[:5]):
                return key, value
            if isinstance(value, dict):
                for inner in LIST_KEYS:
                    nested = value.get(inner)
                    if isinstance(nested, list) and nested and all(isinstance(v, dict) for v in nested[:5]):
                        return f"{key}.{inner}", nested
    raise ProposalError("no_record_list", "The response has no list of records to map")


def _field_spec(target: str, selector: str, value: Any, synonym: str) -> Any:
    if target in ("price_cents", "total_cents"):
        if synonym in CENT_SYNONYMS:
            return selector if type(value) is int else {"path": selector, "transform": "integer"}
        return {"path": selector, "transform": "dollars_to_cents"}
    if target in ("id", "customer_id") and type(value) is int:
        return {"path": selector, "transform": "string"}
    return selector


def match_fields(record: dict, targets: dict[str, tuple[str, ...]]) -> tuple[dict, list[dict]]:
    flat = _flatten(record)
    by_norm: dict[str, list[str]] = {}
    for selector in flat:
        by_norm.setdefault(_norm(selector), []).append(selector)
        by_norm.setdefault(_norm(selector.split(".")[-1]), []).append(selector)
    fields, report = {}, []
    used: set[str] = set()
    for target, synonyms in targets.items():
        for rank, synonym in enumerate(synonyms):
            candidates = [s for s in by_norm.get(_norm(synonym), []) if s not in used
                          and isinstance(flat[s], (str, int, float)) and not isinstance(flat[s], bool)]
            if candidates:
                selector = min(candidates, key=lambda s: s.count("."))
                used.add(selector)
                fields[target] = _field_spec(target, selector, flat[selector], _norm(synonym))
                report.append({"field": target, "source": selector,
                               "confidence": "exact" if rank == 0 else "likely"})
                break
    return fields, report


def _description_join(record: dict, used: set[str]) -> list[str]:
    flat = _flatten(record)
    picks = []
    for selector, value in flat.items():
        if selector in used or _norm(selector.split(".")[-1]) not in DESCRIPTION_HINTS:
            continue
        if isinstance(value, str) or (isinstance(value, list) and value and all(isinstance(v, str) for v in value)):
            picks.append(selector)
    return picks[:8]


def _preview(rows: list, fields: dict, model, defaults: dict) -> tuple[list[dict], list[str]]:
    shown, errors = [], []
    for row in rows[:PREVIEW]:
        try:
            shown.append(parse(model, build(row, fields, defaults)).model_dump())
        except InvalidEvidence as exc:
            errors.append(str(exc))
    return shown, errors


def _products(record_list: list, items: str | None, path: str, params: dict, filter_: str) -> dict:
    record = record_list[0]
    fields, report = match_fields(record, PRODUCT_FIELDS)
    if "description" not in fields:
        joined = _description_join(record, {r["source"] for r in report})
        if joined:
            fields["description"] = {"join": joined, "sep": ", "}
            report.append({"field": "description", "source": " + ".join(joined), "confidence": "fallback"})
    unmapped = [t for t in PRODUCT_FIELDS if t not in fields]
    endpoint = {"path": path, "items": items, "filter": filter_, "params": params, "fields": fields}
    if items is None:
        endpoint.pop("items")
    return {"endpoint": endpoint, "fields": report, "unmapped": unmapped}


def _finish(provider: str, base_url: str, products: dict | None, order: dict | None, *, auth: dict,
            tenant_id: str, display_name: str | None, notes: list[str], previews: dict) -> dict:
    mapping = {"version": 1, "base_url": base_url, "auth": auth, "currency": "USD"}
    if products:
        mapping["products"] = products["endpoint"]
    if order:
        mapping["order"] = order["endpoint"]
    problems = []
    try:
        load_mapping(mapping)
    except ConnectorConfigError as exc:
        problems.append(str(exc))
    connector_id = re.sub(r"[^a-z0-9_]+", "_", provider.lower()).strip("_")[:40] or "company"
    connector = {"id": connector_id, "kind": "mapped_http", "provider": provider[:80], "roles": ["read"],
                 "credential_ref": None, "mapping": mapping}
    capabilities = sorted(ReadMapping.model_validate(mapping).capabilities()) if not problems else []
    profile = {"tenant_id": tenant_id, "display_name": display_name or provider[:120], "environment": "sandbox",
               "capabilities": capabilities, "connectors": [connector], "bindings": {"read": connector_id}}
    if not problems and capabilities:
        try:
            CompanyProfile.model_validate(profile)
        except ValueError as exc:
            problems.append(str(exc))
    if auth.get("scheme") != "none":
        notes.append("Set credential_ref to the name of the credential the company issued to the gateway")
    notes.append("Read-only: a mapping never enables returns.create or any other write")
    return {"status": "ready_for_review" if not problems and capabilities else "needs_changes",
            "provider": provider, "mapping": mapping, "profile": profile,
            "products": products and {k: v for k, v in products.items() if k != "endpoint"},
            "order": order and {k: v for k, v in order.items() if k != "endpoint"},
            "preview": previews, "problems": problems, "notes": notes}


def fetch_json(url: str, policy: EgressPolicy, **kwargs) -> Any:
    """GET a public JSON document through the website egress policy (pinned, bounded, no private networks)."""
    try:
        document = inspection.fetch_descriptor(url, policy=policy, **kwargs)
    except inspection.WebsiteInspectionError as exc:
        raise ProposalError(exc.code, exc.message) from None
    try:
        return json.loads(document.body)
    except ValueError:
        raise ProposalError("invalid_json", "The URL did not return JSON") from None


def split_url(url: str) -> tuple[str, str, dict, list[str]]:
    """Base URL, path, and the query as mapping params: search terms become {query}, others stay fixed."""
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ProposalError("invalid_url", "The sample URL must be an absolute http(s) URL")
    params, notes = {}, []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if _norm(key) in SEARCH_PARAMS:
            params[key] = "{query}"
        elif looks_secret(key):
            notes.append(f"Dropped query parameter {key!r}: it looks like a secret; use credential_ref")
        elif "{" in value or "}" in value or len(params) >= 16:
            notes.append(f"Dropped query parameter {key!r}: it cannot be kept as a fixed value")
        else:
            params[key] = value
    return f"{parts.scheme}://{parts.netloc}", parts.path or "/", params, notes


def propose_from_sample(sample: Any, *, url: str, provider: str, tenant_id: str = "company",
                        display_name: str | None = None, authenticated: bool = False) -> dict:
    """Draft a product-search mapping from one JSON response of the store's catalog endpoint."""
    base_url, path, params, dropped = split_url(url)
    items, rows = find_items(sample)
    searches = "{query}" in params.values()
    products = _products(rows, items, path, params, "provider" if searches else "gateway")
    notes = [f"Found {len(rows)} records under {items or 'the response root'}", *dropped]
    if not searches:
        notes.append("The endpoint takes no search parameter, so the gateway filters the returned list")
    shown, errors = _preview(rows, products["endpoint"]["fields"], Product,
                             {"description": "", "currency": "USD", "inventory": None})
    return _finish(provider, base_url, products, None, auth={"scheme": "bearer" if authenticated else "none"},
                   tenant_id=tenant_id, display_name=display_name, notes=notes,
                   previews={"products": shown, "errors": errors})


def _schema_sample(spec: dict, schema: Any, depth: int = 0) -> Any:
    schema = openapi._resolve(spec, schema) if isinstance(schema, dict) else {}
    if not isinstance(schema, dict) or depth > 5:
        return None
    if "example" in schema:
        return schema["example"]
    for key in ("allOf", "oneOf", "anyOf"):
        if isinstance(schema.get(key), list) and schema[key]:
            merged: dict = {}
            for part in schema[key][:5]:
                value = _schema_sample(spec, part, depth + 1)
                if isinstance(value, dict):
                    merged.update(value)
            return merged or _schema_sample(spec, schema[key][0], depth + 1)
    kind = schema.get("type")
    if kind == "array" or "items" in schema:
        return [_schema_sample(spec, schema.get("items"), depth + 1)]
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        return {k: _schema_sample(spec, v, depth + 1) for k, v in list(props.items())[:60]}
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.5
    if kind == "boolean":
        return True
    if schema.get("format") == "date-time":
        return "2026-01-01T00:00:00+00:00"
    return "text"


def _response_sample(spec: dict, path: str, method: str) -> Any:
    item = openapi._resolve(spec, spec["paths"].get(path) or {})
    operation = item.get(method.lower()) if isinstance(item, dict) else None
    responses = operation.get("responses") if isinstance(operation, dict) else None
    if not isinstance(responses, dict):
        return None
    response = openapi._resolve(spec, responses.get("200") or responses.get("201") or {})
    content = response.get("content") if isinstance(response, dict) else None
    media = (content or {}).get("application/json") if isinstance(content, dict) else None
    return _schema_sample(spec, media.get("schema")) if isinstance(media, dict) else None


def _order_path(endpoint: openapi.Endpoint) -> str | None:
    params = re.findall(r"\{([^{}/]+)\}", endpoint.path)
    if not params:
        return None
    path = endpoint.path
    for name in params:
        if "customer" in name.lower():
            path = path.replace("{" + name + "}", "{customer_id}")
    path = path.replace("{" + params[-1] + "}", "{order_id}")
    return None if re.search(r"\{(?!customer_id\}|order_id\})", path) else path


def propose_from_openapi(document: str | dict, *, provider: str | None = None, tenant_id: str | None = None,
                         base_url: str | None = None) -> dict:
    """Draft product-search and order-lookup mappings from an OpenAPI 3 document's own endpoints."""
    try:
        spec = openapi.load(document)
        found, _ = openapi.endpoints(spec)
    except openapi.SpecError as exc:
        raise ProposalError("invalid_spec", str(exc)) from None
    info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
    title = str(info.get("title") or "Company API")[:80]
    provider = provider or title
    base = base_url or openapi._base_url(spec, "")
    if not base:
        raise ProposalError("base_url_required", "The spec has no absolute server URL; supply base_url")
    base = base.rstrip("/")
    notes: list[str] = []
    previews: dict = {}

    def best(requirement):
        scored = sorted(((s, e) for e in found for s, _ in [openapi._score(requirement, e)] if s), key=lambda t: -t[0])
        return scored[0][1] if scored else None

    products = order = None
    search = best("product_search")
    if search:
        sample = _response_sample(spec, search.path, search.method)
        try:
            items, rows = find_items(sample)
            params = {q: "{query}" for q in search.query if _norm(q) in SEARCH_PARAMS}
            products = _products(rows, items, search.path, params, "provider" if params else "gateway")
            previews["products"], previews["products_errors"] = _preview(
                rows, products["endpoint"]["fields"], Product, {"description": "", "currency": "USD", "inventory": None})
            notes.append(f"Product search: {search.label()}")
        except ProposalError:
            notes.append(f"Product search: {search.label()} has no documented list response")
    lookup = best("order_lookup")
    if lookup and (path := _order_path(lookup)):
        sample = _response_sample(spec, lookup.path, lookup.method)
        record = sample if isinstance(sample, dict) else {}
        items = None
        if isinstance(record.get("data"), dict):
            items, record = "data", record["data"]
        fields, report = match_fields(record, ORDER_FIELDS)
        missing = [f for f in ("id", "customer_id", "status", "total_cents") if f not in fields]
        if missing:
            notes.append(f"Order lookup: {lookup.label()} is missing {', '.join(missing)}; not mapped")
        else:
            endpoint = {"path": path, "fields": fields, **({"items": items} if items else {})}
            order = {"endpoint": endpoint, "fields": report, "unmapped": [t for t in ORDER_FIELDS if t not in fields]}
            if "{customer_id}" not in path:
                notes.append("Order lookup is not scoped to a customer in the path; the gateway hides other customers' orders")
            notes.append(f"Order lookup: {lookup.label()}")
    if not products and not order:
        raise ProposalError("nothing_to_map", "No product search or order lookup endpoint could be mapped")
    return _finish(provider, base, products, order, auth={"scheme": "bearer"},
                   tenant_id=tenant_id or (re.sub(r"[^a-z0-9_]+", "_", title.lower()).strip("_")[:40] or "company"),
                   display_name=title, notes=notes, previews=previews)
