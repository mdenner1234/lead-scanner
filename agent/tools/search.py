"""Web search (code queries). Swappable provider; returns general web results only.

CODE issues the query to a fixed, configured endpoint (the model never searches). Results
are filtered before anything downstream can open them:

  * only http/https URLs with a hostname survive (drops javascript:/file:/data:/mailto:...),
  * banned-source domains are removed by registrable-domain match (NOT substring), so
    scraping-prohibited / behind-login sources (Glassdoor, Reddit, bulk LinkedIn) and
    low-signal aggregators never reach the fetch/triage stages,
  * the result count is capped (cost + DoS bound).

Provider: Firecrawl v2 /search (ADR-0018), used SEARCH-ONLY. We never pass scrapeOptions, so
Firecrawl returns result metadata (url, title, description) and never the page body. Page
fetching stays in agent/tools/fetch.py (SSRF-hardened, robots-respecting, content-hashed),
which the write-time receipt gate and the verifier re-fetch — so a single fetcher owns
provenance (Pattern B). Firecrawl is the "code searches" half only.
"""
from __future__ import annotations

import os
import time
from urllib.parse import urlsplit

import httpx

_ALLOWED_SCHEMES = {"http", "https"}


def run(query_text: str, search_config: dict) -> list[dict]:
    """Return [{'url','title','rank'}, ...] from the configured provider, filtered + capped."""
    cap = search_config["max_results_per_query"]
    raw = _provider_search(query_text, endpoint=search_config["endpoint"], max_results=cap)
    banned = {d.lower() for d in search_config.get("banned_domains", [])}
    results: list[dict] = []
    for rank, item in enumerate(raw, start=1):          # rank = provider position (provenance)
        url = (item.get("url") or "").strip()
        if not _is_allowed(url, banned):
            continue
        results.append({"url": url, "title": item.get("title"), "rank": rank})
        if len(results) >= cap:                         # cap even if the provider over-returns
            break
    return results


def _is_allowed(url: str, banned: set[str]) -> bool:
    """http/https + a hostname, and not a banned source."""
    parts = urlsplit(url)
    if parts.scheme not in _ALLOWED_SCHEMES or not parts.hostname:
        return False
    return not _is_banned(parts.hostname, banned)


def _is_banned(hostname: str, banned: set[str]) -> bool:
    """Registrable-domain match: exact host or a subdomain of a banned domain."""
    host = hostname.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in banned)


def _provider_search(query_text: str, *, endpoint: str, max_results: int) -> list[dict]:
    """HTTP call to the search provider (Firecrawl v2 /search). Isolated so tests stub it offline.

    The API key is read from the environment and sent as a Bearer header (Firecrawl's scheme); it
    is never placed in the URL or logged. The body stays search-only (no scrapeOptions), so the
    page body is never pulled here — fetch.py owns fetching. Transient faults are retried; a
    missing key and a 4xx fail fast and loud — never a silent empty result.
    """
    key = os.environ.get("SEARCH_API_KEY")
    if not key:
        raise RuntimeError("SEARCH_API_KEY is not set (configure the GitHub Actions secret)")
    headers = {"Authorization": f"Bearer {key}"}
    body = {"query": query_text, "limit": max_results, "sources": [{"type": "web"}]}
    return _shape_results(_post_with_retry(endpoint, body, headers=headers))


def _post_with_retry(endpoint: str, body: dict, *, headers: dict | None = None,
                     attempts: int = 3) -> object:
    """POST with a small backoff on transient faults (connect/timeout/5xx). A 4xx fails fast."""
    for attempt in range(1, attempts + 1):
        try:
            resp = httpx.post(endpoint, json=body, headers=headers, timeout=60)
            resp.raise_for_status()
            return resp.json()
        except httpx.TransportError:                     # connect/read timeouts, network errors
            if attempt == attempts:
                raise
        except httpx.HTTPStatusError as exc:             # 4xx is a real error; only retry 5xx
            if exc.response.status_code < 500 or attempt == attempts:
                raise
        time.sleep(0.5 * attempt)
    raise RuntimeError("unreachable: retry loop exhausted without return or raise")


def _shape_results(data: object) -> list[dict]:
    """Firecrawl nests web results under data.web (NOT a flat `results` array). A non-dict root,
    a missing/null data, or a missing/null web yields nothing here, never a crash. A regression to
    a flat `results` key (the old Tavily shape) parses to empty — the discriminating test catches
    it rather than letting a wrong-shape run silently return zero candidates."""
    web = None
    if isinstance(data, dict):
        inner = data.get("data")
        if isinstance(inner, dict):
            web = inner.get("web")
    return [
        {"url": r.get("url"), "title": r.get("title")}
        for r in (web or [])
        if isinstance(r, dict)
    ]
