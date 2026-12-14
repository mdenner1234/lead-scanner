# ADR-0004: Page fetch client with SSRF controls, robots honoring, and readable-text hashing

- Status: Accepted
- Date: 2026-12-12
- Deciders: Morgan Denner

## Context

Pattern B (ADR-0001) has code, not the model, fetch every page. The fetch layer turns a URL into
a tamper-evident Source record: readable text plus a SHA-256 of that text, so the write-time
receipt gate and the verifier can re-open a cited source and confirm a verbatim funding quote.
Because the fetch layer makes outbound requests to URLs chosen from search results, it is an
SSRF surface, and it must honor a site's robots directive.

## Decision

Implement `agent/tools/fetch.py` as a deterministic leaf adapter (same shape as the search
adapter): one `get(url) -> dict` that returns `url`, `fetched_at`, `http_status`, `content_hash`,
`text` (kept in-process), and `excerpt`. A fetch that is refused raises `FetchRefused` rather than
returning a malformed record.

- **Readable text:** `trafilatura.extract` for main-content extraction, with a stdlib `html.parser`
  tag-strip fallback when it returns nothing. Deterministic for a given input and library version,
  so the content hash is stable (the receipt gate re-fetches in the same deployment/version).
- **Content hash:** SHA-256 of the extracted text (not the raw HTML), so ad/nav churn around the
  article does not break the receipt match.
- **Robots:** `urllib.robotparser` over a robots.txt fetched through the same validated client; a
  disallow raises `FetchRefused("robots")` (skipped, not forced). Absent/unreachable robots.txt is
  allowed, the standard crawler convention.

### Security-decision record (OWASP threat model)

- **Surface (step 1):** `get(url)` issues outbound HTTP to URLs selected from the search provider's
  results (Firecrawl, ADR-0018) and model triage; entry = the URL, exit = the HTTP client, trust
  boundary = our network to the public internet.
- **Threats (step 2):** SSRF to a private/internal host or a cloud-metadata endpoint
  (`169.254.169.254`) — ranked **critical** (credential theft / internal access); a fetched page
  redirecting to an internal target — **critical**; a non-http scheme (`file://`, `gopher://`) —
  **high**; an oversized response — **medium**.
- **Countermeasures (step 3), per the OWASP SSRF cheat sheet (deny-list, Case 2):** http/https
  scheme allow-list; resolve the host and refuse any private, loopback, link-local (covers
  metadata), reserved, multicast, or unspecified IP; redirects are **not** auto-followed — each
  hop is re-validated before the request; an over-cap response body is refused before it is hashed
  or analyzed; a 30s timeout.
- **Scenarios added (step 4):** the `@security @owasp:ssrf` metadata-address scenario in
  `features/fetch/fetch_client.feature`, plus unit tests for a private DNS resolution, a
  redirect-to-internal hop, and a non-http scheme — each asserting **no connection is opened**.

## Considered options

- **readability-lxml / BeautifulSoup `get_text`** — viable; `trafilatura` chosen for cleaner
  main-content extraction, which cuts boilerplate the model would otherwise reason over. The ticket
  sanctions "a readability or trafilatura pass."
- **httpx `follow_redirects=True`** — rejected: it would not re-validate each hop against the SSRF
  policy, so a first-party page could redirect into the internal network.
- **Return a skipped Source record instead of raising** — rejected: the run-output schema requires
  `http_status` as an integer, so a "not fetched" record cannot be schema-valid; raising keeps "not
  forced" literal and the record shape clean.

## Scope / limits (stated, not hidden)

- **DNS rebinding — accepted residual.** The connection is not pinned to the validated IP, so a host
  that re-resolves to a private address between the check and the connect is not fully closed. The
  URLs here are first-party (our own banned-source-filtered search results), and per-hop
  re-validation covers the practical redirect vector. Connection-pinning is a later hardening item.
- **Response-body memory — accepted residual.** `httpx.get` reads the full body before the size
  check, so the cap bounds what is hashed and analyzed downstream, not memory ingress. The actual
  body length is checked (so a chunked response with no `content-length` is still caught downstream),
  and the 30s timeout bounds a slow or huge transfer; a streaming byte-cap is a later hardening item.
- The caller `agent/run.py` now catches `FetchRefused` (skip the URL) and pops `text` before
  persisting (schema forbids `text` in `sources[]`); the receipt re-fetch fails closed on refusal.

## Consequences

- **Positive:** evidence is tamper-evident and re-checkable; the SSRF surface is closed at
  resolve-time and per redirect hop, each proven by a `@security`/unit test that asserts no
  connection opens; robots is honored.
- **Negative:** one new runtime dependency (`trafilatura`); two residuals (DNS rebinding, chunked
  size cap) are documented, not yet closed.
