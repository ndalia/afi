# Test a public website

An operator can now use **Company setup → Public website inspection**, or call:

```http
POST /v1/websites/inspect
Content-Type: application/json

{"url":"https://YOUR-PUBLIC-WEBSITE.example"}
```

Use the signed-in operator cookie and CSRF header, or a local demo operator credential in demo mode. Agents and anonymous callers cannot use this as an arbitrary fetch service.

The inspector makes bounded public HTTPS GET requests and reports reachability, page title/description, platform hints and explicitly declared integration links. It never logs into the website, follows page instructions, fetches declared integration endpoints automatically, probes guessed private endpoints, or performs writes. Hints remain unverified.

Controls include public-address validation for every DNS answer and redirect, pinned TLS connections that verify the original hostname, no credential/cookie/proxy forwarding, bounded time/bytes/redirects, and explicit failure states. This version accepts HTTPS port 443 URLs without credentials, query strings or fragments. Large pages are sampled to 64 KiB and explicitly marked partial. Bot challenges or unsupported encodings may produce an inconclusive result; missing evidence is not proof that the website lacks integrations.

Every report has `public_inspection_only: true`, `private_access: false`, and `write_ready: false`. To test private orders or actions, the business must authorize a supported connector and provide verified customer mapping. A public URL alone cannot establish that authority.

Use AFI's independent fixture provider for the full approval/write/verification/recovery walkthrough while real account access is unavailable. The website itself must not be treated as a writable test sandbox.

A public-only Allbirds homepage inspection returned HTTP 200, a partial content sample and a Shopify script hint. It did not authenticate to Allbirds, prove merchant ownership, connect a private API, or execute a business action. This was also exercised interactively through the AFI console.
