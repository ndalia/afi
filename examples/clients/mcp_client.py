#!/usr/bin/env python3
"""Call AFI's MCP gateway as an external customer agent.

Install with python -m pip install -e '.[mcp]'. No operator/provider key is used.
"""
import argparse
import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def gateway_endpoint(value):
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.scheme not in {"http", "https"}
            or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise argparse.ArgumentTypeError("Use HTTPS, or HTTP on localhost, without URL credentials, query or fragment")
    return value


def structured(result):
    if result.is_error:
        raise RuntimeError("MCP tool failed: " + json.dumps(
            [item.model_dump(mode="json") for item in result.content]))
    if not isinstance(result.structured_content, dict):
        raise RuntimeError("Expected a structured AFI tool result")
    return result.structured_content


async def run(args, token):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                  timeout=30, follow_redirects=False, trust_env=False) as http:
        transport = streamable_http_client(args.url, http_client=http)
        async with Client(transport, read_timeout_seconds=30, cache=None) as client:
            tools = await client.list_tools()
            print(json.dumps({"tools": [tool.name for tool in tools.tools]}, indent=2))
            capabilities = structured(await client.call_tool("afi_capabilities", {}))
            print(json.dumps({"capabilities": capabilities}, indent=2))
            if args.intent:
                result = structured(await client.call_tool("afi_request_status", {"intent_id": args.intent}))
            else:
                request = ({"capability": "products.search", "input": {"query": args.query}}
                           if args.scenario == "search" else
                           {"capability": "returns.create", "input": {"order_id": args.order, "reason": args.reason}}
                           if args.scenario == "return" else
                           {"capability": "orders.track", "input": {"order_id": args.order}})
                request["constraints"] = {"max_fee_cents": 0}
                result = structured(await client.call_tool("afi_request", {
                    "request": request, "idempotency_key": args.key}))
                print(json.dumps({"submitted": result}, indent=2))
                result = structured(await client.call_tool("afi_request_status", {"intent_id": result["id"]}))
            print(json.dumps({"status": result}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", type=gateway_endpoint, default="http://127.0.0.1:8000/mcp/")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--key", help="Stable key for one logical submission; reuse with the exact payload")
    action.add_argument("--intent", help="Read the existing intent without submitting another request")
    parser.add_argument("--scenario", choices=("search", "track", "return"), default="track")
    parser.add_argument("--reason", default="Wrong item")
    parser.add_argument("--query", default="serum")
    parser.add_argument("--order", default="ord_1001")
    args = parser.parse_args()
    token = os.environ.get("AFI_AGENT_TOKEN")
    if not token or "\r" in token or "\n" in token:
        parser.error("Set AFI_AGENT_TOKEN to a valid customer-delegated bearer token")
    try:
        asyncio.run(run(args, token))
    except Exception as exc:
        parser.exit(1, f"MCP request failed ({type(exc).__name__}). Keep the same key and payload if acceptance is uncertain.\n")


if __name__ == "__main__":
    main()
