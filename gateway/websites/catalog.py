"""Match public evidence and descriptor proposals to the connector kinds this gateway implements.

A candidate is a suggestion. Only an implemented connector kind with descriptor evidence
can make a website an ``integration_candidate``; a platform hint alone never does.
"""
CAPABILITY_REQUIREMENTS = {"products.search": ("product_search",), "orders.track": ("order_lookup",)}
WRITE_CAPABILITIES = ("returns.create",)

ADAPTERS = {
    "http": {"name": "Company HTTP API (connector protocol v1)", "kind": "http",
             "auth": "Bearer credential held by the gateway under a credential reference",
             "description": "Connect a test account and store its credential reference; account checks run in the connection lab"},
    "shopify": {"name": "Shopify", "kind": None},
    "mcp_server": {"name": "MCP server", "kind": None},
}


def _planned(adapter_id, evidence):
    return {"adapter_id": adapter_id, "adapter_name": ADAPTERS[adapter_id]["name"], "implementation": "planned",
            "confidence": "hint_only", "selected": False, "evidence": evidence, "required_connection": None,
            "supported_capabilities": [], "unavailable_capabilities": [
                {"capability": "*", "reason": f"No {ADAPTERS[adapter_id]['name']} connector is implemented in this gateway"}],
            "missing_requirements": [], "next_action": "integration_not_supported"}


def _http_candidate(analysis):
    ready = {m["requirement"] for m in analysis["matches"] if m["status"] == "ready"}
    supported = [c for c, needs in CAPABILITY_REQUIREMENTS.items() if all(n in ready for n in needs)]
    adapter = ADAPTERS["http"]
    unavailable = [{"capability": c, "reason": "Spec-derived mappings never enable writes"} for c in WRITE_CAPABILITIES]
    unavailable += [{"capability": c, "reason": "The descriptor has no endpoint in the connector route shape"}
                    for c in CAPABILITY_REQUIREMENTS if c not in supported]
    partial = any(m["status"] in ("needs_adapter", "partial") for m in analysis["matches"])
    return {"adapter_id": "http", "adapter_name": adapter["name"], "implementation": "implemented",
            "confidence": "descriptor_match" if supported else "partial_descriptor_match", "selected": False,
            "evidence": [f"{m['label']}: {m['endpoint']} ({m['status']})" for m in analysis["matches"] if m["endpoint"]],
            "required_connection": {"adapter_id": "http", "auth": adapter["auth"], "account_verification": "required",
                                    "description": adapter["description"]},
            "supported_capabilities": supported, "unavailable_capabilities": unavailable,
            "missing_requirements": list(analysis["missing"]),
            "next_action": "connect_account" if supported else ("configure_custom_api" if partial else "review_descriptor")}


def match(report: dict, analysis: dict | None, implemented_kinds) -> tuple[list[dict], str, list[dict]]:
    """Return (integration_candidates, result, next_actions) for one inspection."""
    candidates = []
    if analysis and analysis["status"] == "analyzed" and "http" in implemented_kinds:
        if any(m["endpoint"] for m in analysis["matches"]):
            candidates.append(_http_candidate(analysis))
    for hint in report["platform_hints"]:
        adapter_id = hint["platform"] if hint["platform"] in ADAPTERS else None
        if adapter_id and ADAPTERS[adapter_id]["kind"] not in implemented_kinds:
            candidates.append(_planned(adapter_id, [hint["evidence"]]))
    if any(d["kind"] == "mcp" for d in report["declared_descriptors"]):
        candidates.append(_planned("mcp_server", ["The page declares an MCP endpoint (not fetched or verified)"]))

    result = report["status"]
    matched = [c for c in candidates if c["implementation"] == "implemented" and c["confidence"] == "descriptor_match"]
    if matched and result in ("reachable", "unsupported_site"):
        result = "integration_candidate"

    actions = []
    if result == "blocked_destination":
        actions.append({"action": "fix_url", "message": "Supply a public HTTPS URL; private and internal destinations are never inspected"})
    elif result == "unreachable":
        actions.append({"action": "retry_inspection", "message": "Retry once the public website responds"})
    for c in candidates:
        if c["implementation"] == "implemented":
            actions.append({"action": c["next_action"], "adapter_id": c["adapter_id"], "message": {
                "connect_account": "Connect a test account for this adapter; nothing is connected or published yet",
                "configure_custom_api": "Put an adapter route in front of the API so it serves connector protocol v1",
                "review_descriptor": "The descriptor matched no connector route; review it with the company"}[c["next_action"]]})
    if analysis and analysis["status"] != "analyzed":
        actions.append({"action": "review_descriptor", "url": analysis["url"],
                        "message": "The supplied descriptor could not be analyzed; check its URL and format"})
    if not analysis and result not in ("blocked_destination", "unreachable"):
        declared = next((d for d in report["declared_descriptors"] if d["kind"] == "openapi"), None)
        actions.append({"action": "supply_descriptor", "url": declared["url"] if declared else None, "message": (
            "The page declares an OpenAPI descriptor; re-inspect with it as the operator-supplied descriptor to analyze it"
            if declared else "Supply the company's OpenAPI descriptor URL to match it to an implemented adapter")})
    for c in candidates:
        if c["implementation"] == "planned":
            actions.append({"action": "integration_not_supported", "adapter_id": c["adapter_id"],
                            "message": f"{c['adapter_name']} is detected as a hint only; no connector for it is implemented"})
    return candidates, result, actions
