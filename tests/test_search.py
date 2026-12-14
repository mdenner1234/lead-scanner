"""Discriminating unit tests for the search layer.

The banned-source and scheme tests are the real gate: if the filter is neutralized
(made to always allow), these go red. No network — the provider call is stubbed.
"""
from __future__ import annotations

import httpx
import pytest

from agent.tools import search


def test_is_banned_exact_and_subdomain_only():
    banned = {"glassdoor.com", "linkedin.com"}
    assert search._is_banned("glassdoor.com", banned)
    assert search._is_banned("www.glassdoor.com", banned)
    assert search._is_banned("fr.linkedin.com", banned)
    # registrable-domain match, NOT substring: look-alikes must stay allowed
    assert not search._is_banned("notglassdoor.com", banned)
    assert not search._is_banned("glassdoor.com.evil.example", banned)


def test_is_allowed_rejects_non_http_schemes():
    nob: set[str] = set()
    assert search._is_allowed("https://acme.com/x", nob)
    assert search._is_allowed("http://acme.com/x", nob)
    for bad in ["javascript:alert(1)", "file:///etc/passwd", "data:text/html,x",
                "ftp://h/x", "mailto:a@b.com", "", "::::", "https://"]:
        assert not search._is_allowed(bad, nob), bad


def test_run_filters_banned_and_nonhttp_and_caps(monkeypatch):
    raw = (
        [{"url": "https://glassdoor.com/Overview/x", "title": "g"}]
        + [{"url": "javascript:alert(1)", "title": "j"}]
        + [{"url": f"https://ex{i}.example/a", "title": f"e{i}"} for i in range(15)]
    )
    monkeypatch.setattr(search, "_provider_search", lambda q, **k: raw)
    cfg = {"endpoint": "https://s.invalid", "max_results_per_query": 10,
           "banned_domains": ["glassdoor.com"]}
    out = search.run("q", cfg)
    assert len(out) == 10                                       # capped
    assert all("glassdoor.com" not in r["url"] for r in out)    # banned dropped
    assert all(r["url"].startswith("https://") for r in out)    # non-http dropped
    assert all(isinstance(r["rank"], int) for r in out)


def test_run_empty_provider(monkeypatch):
    monkeypatch.setattr(search, "_provider_search", lambda q, **k: [])
    cfg = {"endpoint": "https://s.invalid", "max_results_per_query": 10, "banned_domains": []}
    assert search.run("q", cfg) == []


def test_plan_queries_formats_templates_per_lane():
    from agent import run as agent_run
    qs = agent_run._plan_queries("fintech")
    assert qs
    assert all("fintech" in q for q in qs)
    assert all(isinstance(q, str) for q in qs)


def test_shape_results_reads_firecrawl_web_and_tolerates_malformed():
    # normal: Firecrawl nests web results under data.web
    assert search._shape_results(
        {"success": True, "data": {"web": [{"url": "https://a.com", "title": "A"}]}}
    ) == [{"url": "https://a.com", "title": "A"}]
    # DISCRIMINATING: a flat `results` key (the old Tavily shape) must parse to empty, so a
    # regression to the wrong provider shape fails here instead of silently returning no leads.
    assert search._shape_results({"results": [{"url": "https://a.com", "title": "A"}]}) == []
    assert search._shape_results(["not", "a", "dict"]) == []        # non-dict root
    assert search._shape_results({"data": None}) == []             # data is null
    assert search._shape_results({"data": {"web": None}}) == []    # web is null
    assert search._shape_results({}) == []                         # no data key
    # non-dict items (string/None/int) are skipped; one good dict survives
    out = search._shape_results(
        {"data": {"web": ["junk", None, 42, {"url": "https://b.com", "title": "B"}]}}
    )
    assert out == [{"url": "https://b.com", "title": "B"}]


def test_post_with_retry_recovers_from_transient(monkeypatch):
    calls = {"n": 0}

    def _fake_post(endpoint, json, headers, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"data": {"web": []}}, request=httpx.Request("POST", endpoint))

    monkeypatch.setattr(search.httpx, "post", _fake_post)
    monkeypatch.setattr(search.time, "sleep", lambda _s: None)
    assert search._post_with_retry("https://x.invalid", {}, attempts=3) == {"data": {"web": []}}
    assert calls["n"] == 2                                      # retried once, then succeeded


def test_post_with_retry_fails_fast_on_4xx(monkeypatch):
    calls = {"n": 0}

    def _fake_post(endpoint, json, headers, timeout):
        calls["n"] += 1
        return httpx.Response(404, request=httpx.Request("POST", endpoint))

    monkeypatch.setattr(search.httpx, "post", _fake_post)
    monkeypatch.setattr(search.time, "sleep", lambda _s: None)
    with pytest.raises(httpx.HTTPStatusError):
        search._post_with_retry("https://x.invalid", {}, attempts=3)
    assert calls["n"] == 1                                      # no retry on a 4xx
