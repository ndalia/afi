# Start with AFI locally

AFI gives agents one governed interface to a business. Start with public knowledge, then add
business capabilities only when the company authorizes them. A website URL is a starting point,
not permission to access accounts or perform transactions.

## 1. Try a company in two minutes

1. Open `http://127.0.0.1:8000/#websites`.
2. If signed out, click **Use local demo credentials**. No registration or password is needed.
3. Enter `https://stripe.com/` and click **Run all tests**.
4. Read the eight results. AFI tries linked content pages if the homepage exceeds 64 KiB.
   The chosen page, attempts and fixed fallback limits are visible. In the verified Stripe run,
   AFI chose `https://stripe.com/about` and all eight checks passed.

The run temporarily publishes content to test citations and caching, then revokes every tracked
temporary source. Its receipts are historical evidence; it does not leave knowledge published.
Generated questions are smoke tests of retrieval. Enter your own question to test useful answers.

## 2. Keep knowledge you want an agent to use

After a successful run, the selected Page URL is filled in for you. Click **Ingest preview**,
read the extracted content, then **Publish reviewed page**. This manual publication is retained.
The selected linked-page budget is remembered in this tab; after a reload, run the test again
to rediscover it. Content remains untrusted: it cannot grant scopes, change policy, or prove
ownership of a private order.

## 3. Understand web → MCP → agent

```mermaid
flowchart LR
    W[Public website] --> K[Reviewed, cited knowledge]
    B[Authorized business API] --> C[Typed capabilities]
    E[External AI agent] --> M[MCP interface]
    M --> R[Search knowledge]
    R --> K
    M --> A[AFI company agent]
    A --> K
    A --> C
    C --> G[Authority, policy and approval checks]
    G --> V[Execute and verify result]
```

- **Website:** supplies public information. AFI extracts bounded text with URL, hash and freshness.
- **MCP:** is the standard tool interface an AI client uses to reach AFI. It is not the planner.
- **`afi_search_knowledge`:** a read-only MCP tool for published customer-facing knowledge,
  returning citations or a clear `no_evidence` result. It cannot crawl, publish or approve.
- **AFI company agent:** accepts a typed outcome through `afi_agent_request`, consults knowledge,
  and coordinates permitted capabilities through the existing execution engine. The local
  planner is deterministic; it is not an unrestricted autonomous browser or an LLM.
- **Business API:** supplies authoritative account data and actions. Connecting it requires
  an authorized account, a supported adapter, scopes and customer delegation. Website text
  cannot replace these checks. Public Stripe knowledge does not enable Stripe payments.

The current console's orders and returns remain Maison fixtures. A real business pilot needs
real operator/customer authentication and delegation, an authorized provider integration, and
production operational controls. Those are separate from the public website demo.

## 4. Enable MCP when you are ready

MCP is optional and remains off in the default local console. In the checkout's directory,
install the extra, stop the existing AFI server, then restart on loopback:

```bash
.venv/bin/python -m pip install -e '.[mcp]'
GATEWAY_MCP_ENABLED=true .venv/bin/python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
```

Connect a local MCP-capable client to `http://127.0.0.1:8000/mcp/` with
`Authorization: Bearer demo-agent-key`. This public fixture key is for the local demo only;
operator credentials cannot access MCP. A hosted AI service cannot reach your laptop's
`127.0.0.1`; remote hosting and production authorization are not configured here.

Try `afi_search_knowledge` with `{"request":{"query":"Stripe"}}` after publishing the page.
For a specific source, add `source_id` inside `request`. Read the returned citations, freshness
and unresolved status rather than assuming an answer is verified. For business workflows,
start with `afi_capabilities`, then use the company-agent request/status tools. Operator approval
stays in the separately authenticated console.

## Verification and limits

A live console run selected Stripe's About page and passed all eight checks. An isolated SQLite
snapshot plus the actual MCP SDK also fetched that public page, published it for the smoke test,
retrieved its citations through `afi_search_knowledge`, and revoked it. This was a read-only
public-data demonstration, not a Stripe account integration or an external LLM-client evaluation.

Discovery reads one HTML sample up to 1 MiB, returns at most eight same-origin content links,
and the runner tries at most three. Each fallback page has a 1 MiB HTML cap; extracted text is
capped at 20,000 characters. No recursive crawl, scripts, cookies, credentials, sitemap crawl,
private destination or off-origin candidate is enabled. If the bounded attempts fail, AFI says so.

## Prepared local Stripe chat

On the prepared workstation, MCP is enabled on the loopback AFI server and Stripe's public
About page is published for ongoing questions. Double-click **Start Stripe Chat.command**
in the repository to open a Codex chat, or run:

```bash
.venv/bin/python scripts/chat_stripe.py
```

Ask “What does Stripe focus on and what does it build?” The launcher connects Codex to local
AFI and exposes only `afi_search_knowledge`; it supplies no operator credential to the agent.
It uses your existing Codex/ChatGPT sign-in, not a new API key. AFI and MCP run locally; the
Codex model response uses your signed-in service. The prepared knowledge is the About page,
not a complete crawl of Stripe documentation. Unknown or stale evidence should be reported.

For one question without the interactive screen:

```bash
.venv/bin/python scripts/chat_stripe.py "What does Stripe build?"
```

The source reference is kept in ignored `data/stripe-agent.json` for this local checkout.
Refreshing and publishing that same source in the console preserves its reference. This local
setup has been verified with a real Codex agent question through MCP, returning a citation to
`https://stripe.com/about`. After a computer restart, start AFI with MCP as shown in step 4
before opening chat. These fixture credentials must remain loopback-only.

Codex MCP settings used by the launcher are documented in the
[official MCP configuration guide](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).
