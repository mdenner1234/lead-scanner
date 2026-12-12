"""Discriminating unit tests for the fetch layer (text extraction, hashing, SSRF, robots).

Network and DNS are stubbed so these run offline and deterministically: ``_resolve`` controls
resolution and ``httpx.get`` controls responses.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from agent.tools import fetch

FIXTURE = Path(__file__).parent / "fixtures" / "sample_funding.html"


def _resp(status: int = 200, text: str = "", headers: dict | None = None,
          url: str = "http://x/") -> httpx.Response:
    return httpx.Response(status, text=text, headers=headers or {},
                          request=httpx.Request("GET", url))


def test_readable_text_extracts_and_is_deterministic():
    html = FIXTURE.read_text(encoding="utf-8")
    first = fetch._readable_text(html)
    second = fetch._readable_text(html)
    assert "Acme Robotics" in first and "Series A" in first   # main content kept
    assert "analytics" not in first                           # script boilerplate stripped
    assert first == second                                    # AC2: deterministic


def test_strip_tags_fallback_drops_script_and_style():
    out = fetch._strip_tags(
        "<html><style>x{}</style><script>bad()</script><p>Hello world</p></html>"
    )
    assert "Hello world" in out
    assert "bad()" not in out and "x{}" not in out


def test_get_returns_complete_source_record(monkeypatch):
    html = FIXTURE.read_text(encoding="utf-8")
    monkeypatch.setattr(fetch, "_resolve", lambda host: ["93.184.216.34"])   # public
    monkeypatch.setattr(fetch, "_robots_allows", lambda url, cfg: True)
    monkeypatch.setattr(fetch.httpx, "get", lambda url, **k: _resp(200, text=html, url=url))
    rec = fetch.get("http://example.com/news")
    assert set(rec) >= {"url", "fetched_at", "http_status", "content_hash", "excerpt"}  # AC3
    assert rec["http_status"] == 200
    expected = hashlib.sha256(fetch._readable_text(html).encode("utf-8")).hexdigest()
    assert rec["content_hash"] == expected                   # AC4: SHA-256 of extracted text
    assert rec["text"]                                       # in-process text present for analysis


def test_get_same_page_same_hash(monkeypatch):
    html = FIXTURE.read_text(encoding="utf-8")
    monkeypatch.setattr(fetch, "_resolve", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(fetch, "_robots_allows", lambda url, cfg: True)
    monkeypatch.setattr(fetch.httpx, "get", lambda url, **k: _resp(200, text=html, url=url))
    assert fetch.get("http://example.com/n")["content_hash"] == \
        fetch.get("http://example.com/n")["content_hash"]    # AC2


def test_non_http_scheme_refused_without_connecting(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(fetch.httpx, "get",
                        lambda *a, **k: calls.__setitem__("n", calls["n"] + 1))
    with pytest.raises(fetch.FetchRefused) as exc:
        fetch.get("file:///etc/passwd")
    assert exc.value.reason == "scheme"
    assert calls["n"] == 0


def test_ssrf_metadata_ip_refused_without_connecting(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(fetch.httpx, "get",
                        lambda *a, **k: calls.__setitem__("n", calls["n"] + 1))
    with pytest.raises(fetch.FetchRefused) as exc:
        fetch.get("http://169.254.169.254/latest/meta-data/")
    assert exc.value.reason == "ssrf"
    assert calls["n"] == 0                                   # @security: never opens the connection


def test_ssrf_private_dns_resolution_refused(monkeypatch):
    monkeypatch.setattr(fetch, "_resolve", lambda host: ["10.0.0.5"])   # host resolves to private
    monkeypatch.setattr(fetch.httpx, "get",
                        lambda *a, **k: pytest.fail("must not fetch a private target"))
    with pytest.raises(fetch.FetchRefused) as exc:
        fetch.get("http://intranet.example.com/")
    assert exc.value.reason == "ssrf"


def test_redirect_to_internal_host_refused(monkeypatch):
    monkeypatch.setattr(
        fetch, "_resolve",
        lambda host: ["93.184.216.34"] if host == "example.com" else ["169.254.169.254"],
    )
    monkeypatch.setattr(fetch, "_robots_allows", lambda url, cfg: True)

    def _fake_get(url, **k):
        if "example.com" in url:
            return _resp(302, headers={"location": "http://169.254.169.254/"}, url=url)
        pytest.fail("followed a redirect to an internal host")

    monkeypatch.setattr(fetch.httpx, "get", _fake_get)
    with pytest.raises(fetch.FetchRefused) as exc:
        fetch.get("http://example.com/go")
    assert exc.value.reason == "ssrf"


def test_robots_disallow_skips_the_page(monkeypatch):
    monkeypatch.setattr(fetch, "_resolve", lambda host: ["93.184.216.34"])

    def _fake_get(url, **k):
        if url.endswith("/robots.txt"):
            return _resp(200, text="User-agent: *\nDisallow: /", url=url)
        pytest.fail("fetched a page the site disallows")     # AC5: skipped, not forced

    monkeypatch.setattr(fetch.httpx, "get", _fake_get)
    with pytest.raises(fetch.FetchRefused) as exc:
        fetch.get("http://example.com/secret")
    assert exc.value.reason == "robots"
