"""Executable Gherkin for the fetch layer (pytest-bdd, strict).

Binds features/fetch/fetch_client.feature to the real fetch code. Network and DNS are stubbed,
so the scenarios run offline and deterministically.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from agent.tools import fetch

scenarios("../features/fetch/fetch_client.feature")

FIXTURE = Path(__file__).parent / "fixtures" / "sample_funding.html"


def _resp(status: int = 200, text: str = "", headers: dict | None = None,
          url: str = "http://x/") -> httpx.Response:
    return httpx.Response(status, text=text, headers=headers or {},
                          request=httpx.Request("GET", url))


@pytest.fixture
def ctx() -> dict:
    return {"url": None, "records": [], "error": None, "page_fetched": False, "connections": 0}


@given("a reachable public page with a funding announcement")
def _public_page(ctx, monkeypatch):
    html = FIXTURE.read_text(encoding="utf-8")
    monkeypatch.setattr(fetch, "_resolve", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(fetch, "_robots_allows", lambda url, cfg: True)
    monkeypatch.setattr(fetch.httpx, "get", lambda url, **k: _resp(200, text=html, url=url))
    ctx["url"] = "http://example.com/news"
    ctx["html"] = html


@given("a public page whose site disallows it in robots.txt")
def _robots_disallowed(ctx, monkeypatch):
    monkeypatch.setattr(fetch, "_resolve", lambda host: ["93.184.216.34"])

    def _fake_get(url, **k):
        if url.endswith("/robots.txt"):
            return _resp(200, text="User-agent: *\nDisallow: /", url=url)
        ctx["page_fetched"] = True
        return _resp(200, text="<p>secret</p>", url=url)

    monkeypatch.setattr(fetch.httpx, "get", _fake_get)
    ctx["url"] = "http://example.com/secret"


@given(parsers.parse('a URL whose host is the cloud-metadata address "{ip}"'))
def _metadata_url(ctx, monkeypatch, ip):
    def _fake_get(*a, **k):
        ctx["connections"] += 1
        return _resp()

    monkeypatch.setattr(fetch.httpx, "get", _fake_get)
    ctx["url"] = f"http://{ip}/latest/meta-data/"


@when("the fetch layer opens it")
def _open_once(ctx):
    ctx["records"].append(fetch.get(ctx["url"]))


@when("the fetch layer opens it twice")
def _open_twice(ctx):
    ctx["records"].append(fetch.get(ctx["url"]))
    ctx["records"].append(fetch.get(ctx["url"]))


@when("the fetch layer tries to open it")
def _try_open(ctx):
    try:
        ctx["records"].append(fetch.get(ctx["url"]))
    except fetch.FetchRefused as exc:
        ctx["error"] = exc


@then("the Source record has readable text, a fetched-at time, an http status, and a content hash")
def _record_shape(ctx):
    rec = ctx["records"][0]
    assert rec["text"] and rec["fetched_at"] and rec["content_hash"]
    assert rec["http_status"] == 200


@then("the content hash is the SHA-256 of the extracted text")
def _hash_is_sha256(ctx):
    rec = ctx["records"][0]
    assert rec["content_hash"] == hashlib.sha256(rec["text"].encode("utf-8")).hexdigest()


@then("both Source records carry the same content hash")
def _same_hash(ctx):
    assert ctx["records"][0]["content_hash"] == ctx["records"][1]["content_hash"]


@then(parsers.parse('the fetch is refused for "{reason}"'))
def _refused_for(ctx, reason):
    assert isinstance(ctx["error"], fetch.FetchRefused)
    assert ctx["error"].reason == reason


@then("the page itself is never requested")
def _page_never_requested(ctx):
    assert ctx["page_fetched"] is False


@then("no connection is ever opened to that address")
def _no_connection(ctx):
    assert ctx["connections"] == 0
