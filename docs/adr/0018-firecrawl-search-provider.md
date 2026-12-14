# ADR-0018: Firecrawl as the search provider (search seam only)

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0001 (decision 2, Pattern B — code searches and fetches, the model only reasons;
  decision 3, the provider is a swappable setting), ADR-0004 (the fetch client that opens the URLs
  the search provider returns)

> Numbering note: this ADR lands on `main` (which holds ADR-0001–0007). ADR-0008–0017 are reserved
> for the in-flight enrichment branch (`feat/verifier-append-only`), so this one takes 0018 to avoid a
> merge-time collision rather than reusing a number that branch already claims.

## Context

The search seam (`agent/tools/search.py`) was wired to Tavily: `POST api.tavily.com/search` with the
API key in the JSON body and results under a flat `results[]` array. The operator asked to use
[Firecrawl](https://www.firecrawl.dev/) instead.

Firecrawl is a scraper-first platform that also exposes a web-search endpoint. It can serve the search
seam, but it is **not** a drop-in config swap — its request and response shapes differ from Tavily
(documented at Firecrawl's API reference, retrieved 2026-12-14):

- Endpoint: `POST https://api.firecrawl.dev/v2/search`.
- Auth: `Authorization: Bearer <key>` header — not an `api_key` body field.
- Max-results parameter: `limit` (1–100), not `max_results`.
- Response: results nest under **`data.web[]`**, each carrying `url` / `title` / `description` — not a
  flat `results[]`. A code path that still read `results` would get nothing and return **zero
  candidates with no error** (a silent-empty run), the worst failure mode.

## Decision

1. **Swap the provider at the search seam only.** `config.yaml` now sets `provider: firecrawl` and
   `endpoint: https://api.firecrawl.dev/v2/search`. `_provider_search` sends the key as a Bearer header
   and a body of `{query, limit, sources:[{type:web}]}`. `_shape_results` reads `data.web`. The
   provider-agnostic env var name `SEARCH_API_KEY` is unchanged, so no workflow edit is needed.

2. **Search-only — no `scrapeOptions`.** Firecrawl can return scraped page bodies inline with search
   results, which would collapse search and fetch into one call. We deliberately do **not** do this.
   Page fetching stays in `agent/tools/fetch.py` (SSRF-hardened per ADR-0004, robots-respecting,
   content-hashed), because the write-time receipt gate (`run.py`) and the verifier both **re-fetch the
   cited URL through fetch.py** to confirm the verbatim funding quote. If Firecrawl were the fetcher,
   extraction would see Firecrawl's render while verification saw fetch.py's — two fetchers, desynced
   receipts — and the SSRF/robots guarantees would move off our code to a third party. Firecrawl is the
   "code searches" half of Pattern B; fetch.py stays the "code fetches" half.

3. **Keep the code-side banned-domain filter.** `_is_banned` still runs on whatever the provider
   returns (defense in depth), independent of Firecrawl's own `excludeDomains`. We do not rely on the
   provider to enforce the source bans.

## Alternatives considered

- **Keep Tavily.** Rejected per the operator's request. Tavily is a search-first API and was a closer
  shape match, but the choice is the operator's.
- **Use Firecrawl as the fetcher too (scrapeOptions).** Rejected — see Decision 2. It would undermine
  the receipt gate, the SSRF boundary (ADR-0004), and Pattern B's single-fetcher provenance.
- **Config-only swap (change the endpoint, keep the Tavily body/parse).** Rejected because it does not
  work: the auth scheme, the `limit` parameter, and the `data.web` response key all differ, and the
  mismatched parse fails silently rather than loudly.

## Consequences

- Positive: the operator's chosen provider is in place; Firecrawl search defaults `country: US` (matches
  the US-only scope) and offers a `tbs` recency filter if we want it later. The silent-empty failure
  mode is guarded by a discriminating test (below). Pattern B and the receipt gate are untouched.
- Negative / limits:
  - Firecrawl's zero-data-retention mode is Enterprise-plan only (`enterprise: true`). Our search
    queries are lane keywords with no operator identity or PII, so retention here is low-risk; this is a
    weaker ZDR posture than the model seam, not a PII exposure. The model-provider ZDR pinning is a
    separate decision and is unaffected.
  - Credits are shared across Firecrawl endpoints; a weekly run issues ~28 queries (7 lanes × 4
    templates), well within the documented free tier (reported as 1,000 credits/month, retrieved
    2026-12-14 — confirm against the live pricing page). Keeping search-only avoids scrape-credit spend.
  - `_provider_search` now encodes Firecrawl's request/response shape; a future provider swap is again a
    code change, not config-only. The "swappable" label means one seam to change, not zero.

## Verification

- `tests/test_search.py::test_shape_results_reads_firecrawl_web_and_tolerates_malformed`: parses
  `data.web`, and **asserts a flat `results` payload parses to empty** — a discriminating check that
  fails if the parser regresses to the Tavily shape, instead of a silent zero-candidate run.
- `tests/test_search.py` retry tests exercise the Bearer-header POST path (transient-retry and
  fail-fast-on-4xx) with the new `headers` argument.
- `tests/test_search.py` and `features/search/banned_sources.feature` (UC #7) keep the banned-source,
  non-http, and cap guarantees green; those stub `_provider_search`, so they are provider-agnostic and
  prove the swap did not weaken the filters.
- Not covered by an offline test (stays `not-assessed` until a live keyed run): that a real Firecrawl
  call returns the documented `data.web` shape and that the configured key authenticates. First live
  run on GitHub Actions is the measurement that upgrades this.
