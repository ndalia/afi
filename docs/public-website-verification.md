# Public-company console verification

Live manual console checks performed on 2026-11-16. These are unaffiliated public-data
checks, not private account integrations. External requests were anonymous HTTPS GETs;
publication and revocation occurred only in the local SQLite demo workspace.

| URL | Observed result | Evidence and limit |
| --- | --- | --- |
| `https://plausible.io/privacy` | 8 passed, 0 failed, 0 skipped | 9,937 extracted characters; source citations, measured cache hit, refusal checks and cleanup passed. |
| `https://37signals.com/` | 8 passed, 0 failed, 0 skipped | 1,115 extracted characters. Switching directly from Plausible regenerated the question and cited the new test revision. |
| `https://www.pythonanywhere.com/` | 8 passed, 0 failed, 0 skipped | Initial request timed out. A later run's one bounded inspection retry succeeded; 11,809 characters ingested, with citations, cache and cleanup verified. |
| `https://www.stripe.com/` | 4 passed, 1 failed, 3 skipped | Cross-origin redirect to `https://stripe.com/` was inspected and registered correctly. Ingestion refused the homepage as `page_too_large`; dependent publication/citation/cache checks were skipped. Independent refusal checks and cleanup passed. |

The final source-scoped path was rechecked on 37signals; earlier rows record live runs from
this same exercise before that last isolation improvement. Source, tenant, audience and cache
isolation also have deterministic regression coverage.

Public responses can change or be rate limited. A successful test is evidence for that run,
not a promise that a site will always respond. Large or script-dependent homepages may require
a smaller public HTML content page. The 64 KiB limit, TLS validation, public-address checks,
tenant boundaries and inspection quotas remain enabled.

## Repairs from this exercise

- A generated question previously carried over when changing companies, causing a false
  citation failure on 37signals. Generated questions now refresh per run; custom questions
  remain explicit overrides. The original failing sequence was repeated successfully.
- Timeouts and recorded DNS/network read failures receive at most one retry. Ingestion retries
  refresh the same temporary source. HTTP errors, TLS errors, size refusals and blocked
  destinations are not retried. Retry events are visible in test history.
- Automatic retrieval now filters to the run's source. Other workspace pages cannot satisfy or
  crowd out its citation test. Manual retrieval remains workspace-wide. Tests verify that the
  source filter changes the cache key and cannot expose another tenant or operator-only content.
- HTTP error responses fail the automatic inspection check, even if the host is reachable.
- Test history includes the URL so successive company runs can be distinguished.

## Reproduce

Open the local console at `http://127.0.0.1:8000/#websites`, choose **Use local demo
credentials** if signed out, enter one URL above and choose **Run all tests**. No manual API
calls or real-company credentials are needed. Each created test source is revoked afterward;
if cleanup fails, use its explicit retry control before starting another run.

The deterministic runner checks cover success, dependency skips, unrelated citations, measured
cache failures, cleanup retry, redirects, source reuse, generated/custom questions, bounded
transient retries, and non-retryable TLS/HTTP/size failures. Browser acceptance tests are also
included under `tests/ui/test_websites.py`; they require optional Playwright. Live network
observations above are separate from those local fixture tests.

## Automatic fallback follow-up

A subsequent live console run of `https://stripe.com/` passed all eight checks. The normal
64 KiB homepage ingestion was refused; bounded link discovery selected the actual `/about`
link. Linked-page ingestion used its explicit 1 MiB HTML budget and extracted 2,368 characters.
Citations, measured caching and cleanup passed. A separate actual-SDK MCP smoke test retrieved
freshly fetched Stripe About-page citations from an isolated SQLite snapshot and revoked the
source. No private Stripe account or payment action was connected. These later results supersede
the earlier homepage-limit-only result for the automatic runner.
