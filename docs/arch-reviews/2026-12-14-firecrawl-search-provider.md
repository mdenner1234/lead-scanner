# Architecture review — Firecrawl search provider, search seam only (ADR-0018)

- Date: 2026-12-14
- Reviewer: fresh-context judge-arch (did not write the change). Findings only; no source edited.
- Scope: agent/tools/search.py, config.yaml, tests/test_search.py, docs/adr/0004-fetch-client-ssrf.md,
  docs/adr/0018-firecrawl-search-provider.md
- Standard: ADR-0001 §2 (Pattern B: code queries, model reasons) / §3 (swappable provider),
  ADR-0004 (the fetch seam owns SSRF/robots/content-hash), ADR-0018 (this change). No repo decisions.md;
  the four questions (boundary, ownership, dependency, error handling) come from the global engineering rules.
- Tests observed green this session: `python -m pytest -q` → 98 passed; `python -m ruff check
  agent/tools/search.py tests/test_search.py` → clean. (Offline: the provider call is stubbed; a live
  Firecrawl response shape is `not-assessed` until a keyed run — ADR-0018.)

## Matrix (changed CODE file x four questions)

| File | Q1 Boundary | Q2 Data ownership | Q3 Dependency | Q4 Error handling |
|---|---|---|---|---|
| agent/tools/search.py | cleared (leaf adapter: find+filter+cap; no fetch, no business logic beyond code-enforced source ban — search.py:29-56) | cleared / n-a (returns in-memory list, owns nothing persistent; `rank` = provenance captured once — search.py:35,39; no cross-module writes) | **cleared — load-bearing** (imports os/time/urllib/httpx only; the one `response` hit is `exc.response.status_code`, httpx; scrapeOptions NOT sent, no page body pulled — grep 1-5) | cleared (missing key raises; 4xx fail-fast; 5xx/transport retry then re-raise; only silent-empty path is a legit leaf-adapter 200, guarded by a discriminating test) |
| config.yaml | n/a (provider+endpoint only; SSRF deny-ranges kept in code; banned_domains unchanged) | n/a | n/a | n/a |
| tests/test_search.py | cleared (discriminating: banned exact-vs-substring, non-http, cap, Firecrawl-vs-Tavily shape, retry/fail-fast; provider stubbed) | n/a | cleared | cleared |
| docs/adr/0018, docs/adr/0004 | cleared (ADR-0018 MADR-complete; ADR-0004 re-points the SSRF URL source to Firecrawl without weakening a control) | n/a | n/a | n/a |

## Findings

None. (One non-blocking observation passed upstream — see below.)

## Non-blocking observation (not a search.py gate finding)

- @question:error-handling @severity:low @file:agent/run.py — There is no run-level alarm if every query
  returns zero candidates. If Firecrawl's live response shape drifts, `_shape_results` returns `[]` (correct
  for a leaf adapter — an empty 200 is legitimate), and `run.py:74-100` records empty results and moves on
  with no "all queries returned zero" invariant. This is an SRE/observability gap in the orchestrator, not a
  boundary/dependency defect in search.py. Smallest mitigation: a run-level invariant/alert in run.py or a
  weekly-run check. ADR-0018 already records the live-shape assumption as `not-assessed`.

## Grep battery (re-runnable from repo root C:/Users/morga/Documents/ls-fc)

1. `grep -niE "scrape|scrapeOptions|crawl|page.?body|resp\.text|readable|trafilatura|robots|sha256|content_hash|excerpt" agent/tools/search.py` → only comment lines + dict `.get()`; no code concern.
2. `grep -niE "request|response|session|cookie|render|flask|django|fastapi|jinja|template" agent/tools/search.py` → 1 hit: `exc.response.status_code` (httpx). Cleared.
3. `grep -nE "^import |^from " agent/tools/search.py` → os, time, urllib.parse.urlsplit, httpx. Cleared.
4. `grep -rniE "scrapeOptions|scrape_options" agent/` → 2 comment lines in search.py only; NONE in code. scrapeOptions confirmed not sent.
5. `grep -nE "resp\.text|resp\.content|\.read\(\)|stream" agent/tools/search.py` → NONE (only `resp.json()`). No page body pulled.

## Verdict

**Architecture gate: PASS.** Scoped to the Firecrawl search-seam swap. Every search.py cell cleared with
re-runnable evidence; non-code files carry a clean one-line verdict. The swap stayed inside the search seam
(no scrapeOptions, no page body), the fetch-seam boundary and Pattern B are intact, and fail-loud/fail-fast/
retry error handling is preserved. One non-blocking run.py observability observation passed upstream.
