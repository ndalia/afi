"""Draft a company profile with a read-only mapped_http connector for a store.

    python scripts/propose_mapping.py https://store.example/api/products --provider "Example Store" > profile.json
    python scripts/propose_mapping.py https://store.example/openapi.json --openapi --provider "Example Store"

The profile goes to stdout and the review notes to stderr. Review the field mapping and
preview, set credential_ref if the API needs one, then start the gateway with
GATEWAY_COMPANY_CONFIG=profile.json. Fetches use the public egress policy.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gateway.websites.egress import EgressPolicy  # noqa: E402
from gateway.websites.mapping_proposal import (ProposalError, fetch_json, propose_from_openapi,  # noqa: E402
                                               propose_from_sample)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", help="Catalog endpoint URL (sample) or OpenAPI document URL (--openapi)")
    parser.add_argument("--provider", required=True, help="Human label for the store")
    parser.add_argument("--tenant", default="maison_demo", help="Tenant id for the profile (default: maison_demo)")
    parser.add_argument("--openapi", action="store_true", help="The URL serves an OpenAPI 3 JSON document")
    parser.add_argument("--base-url", help="With --openapi: override the spec's server URL")
    args = parser.parse_args(argv)
    try:
        document = fetch_json(args.url, EgressPolicy())
        if args.openapi:
            proposal = propose_from_openapi(document, provider=args.provider, tenant_id=args.tenant,
                                            base_url=args.base_url)
        else:
            proposal = propose_from_sample(document, url=args.url, provider=args.provider, tenant_id=args.tenant)
    except ProposalError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    review = {k: proposal[k] for k in ("status", "products", "order", "preview", "problems", "notes")}
    print(json.dumps(review, indent=2), file=sys.stderr)
    print(json.dumps(proposal["profile"], indent=2))
    return 0 if proposal["status"] == "ready_for_review" else 1


if __name__ == "__main__":
    raise SystemExit(main())
