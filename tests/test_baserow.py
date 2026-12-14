"""Baserow projection upsert tests against a mocked REST transport (no network, no real token)."""
from __future__ import annotations

import httpx
import pytest

from agent.tools import baserow


def _install(monkeypatch, handler):
    monkeypatch.setenv("BASEROW_API_TOKEN", "test-token")
    monkeypatch.setattr(baserow.time, "sleep", lambda *_: None)   # no real backoff in tests
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.baserow.io")
    monkeypatch.setattr(baserow, "_client", lambda: client)


def test_new_company_is_created(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"id": 1})

    _install(monkeypatch, handler)
    baserow.upsert_lead({"Domain": "newco.com", "Company": "NewCo"})
    assert "POST" in calls and "PATCH" not in calls


def test_existing_company_is_updated_not_duplicated(monkeypatch):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"results": [{"id": 42}]})
        return httpx.Response(200, json={"id": 42})

    _install(monkeypatch, handler)
    baserow.upsert_lead({"Domain": "acme.com", "Company": "Acme"})
    methods = [m for m, _ in calls]
    assert "PATCH" in methods and "POST" not in methods
    assert calls[-1][1].endswith("/42/")


def test_upsert_key_is_the_company_name(monkeypatch):
    seen = []

    def handler(request):
        if request.method == "GET":
            seen.append(dict(request.url.params))
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"id": 1})

    _install(monkeypatch, handler)
    baserow.upsert_lead({"Domain": "acme.com", "Company": "Acme"})
    assert seen[0].get("filter__Company__equal") == "Acme"          # keyed on Company name (ADR-0020)


def test_empty_key_fails_loud(monkeypatch):
    _install(monkeypatch, lambda r: httpx.Response(200, json={"results": []}))
    with pytest.raises(ValueError, match="upsert key"):             # never a silent create-every-run
        baserow.upsert_lead({"Domain": "no-name.com"})             # no Company -> no identity key


def test_table_id_comes_from_config(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"id": 1})

    _install(monkeypatch, handler)
    baserow.upsert_lead({"Company": "NewCo", "Domain": "newco.com"})
    assert f"/table/{baserow.CONFIG['baserow']['table_id']}/" in seen[0]


def test_transient_5xx_is_retried_then_succeeds(monkeypatch):
    attempts = {"GET": 0}

    def handler(request):
        if request.method == "GET":
            attempts["GET"] += 1
            if attempts["GET"] == 1:
                return httpx.Response(503, json={"error": "try later"})
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"id": 1})

    _install(monkeypatch, handler)
    baserow.upsert_lead({"Company": "NewCo", "Domain": "newco.com"})
    assert attempts["GET"] == 2                                     # retried the 503, then succeeded


def test_post_is_not_retried(monkeypatch):
    """A POST timeout/5xx may have created the row, so it must not be retried (no duplicate rows)."""
    posts = {"n": 0}

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"results": []})
        posts["n"] += 1
        return httpx.Response(503, json={"error": "boom"})

    _install(monkeypatch, handler)
    with pytest.raises(RuntimeError):
        baserow.upsert_lead({"Company": "NewCo", "Domain": "newco.com"})
    assert posts["n"] == 1                                           # attempted once, never retried


def test_hard_4xx_names_the_failing_lead(monkeypatch):
    _install(monkeypatch, lambda r: httpx.Response(400, json={"error": "bad field"}))
    with pytest.raises(RuntimeError, match="Acme"):               # error says which lead failed
        baserow.upsert_lead({"Domain": "acme.com", "Company": "Acme"})


def test_missing_token_fails_loud(monkeypatch):
    monkeypatch.delenv("BASEROW_API_TOKEN", raising=False)
    with pytest.raises(KeyError):                                   # never a silent no-op
        baserow.upsert_lead({"Company": "NewCo", "Domain": "newco.com"})


def test_projection_upserts_accepted_only(monkeypatch):
    """build._project_baserow projects Accepted leads only, keyed on the normalized Domain, with
    None-valued fields dropped so a re-run never blanks an operator's edit."""
    from builder import build

    rows = []
    monkeypatch.setattr(build.baserow, "upsert_lead", lambda row: rows.append(row))
    data = {"considerations": [
        {"company": {"name": "Acme", "domain": "Acme.com"}, "decision": "Accepted", "reason": "r", "cites": ["u"]},
        {"company": {"name": "Bad", "domain": "bad.com"}, "decision": "ReviewedOut", "reason": "r", "cites": []},
    ]}
    build._project_baserow(data)
    assert len(rows) == 1                                          # ReviewedOut is not projected
    assert rows[0]["Domain"] == "acme.com" and rows[0]["Company"] == "Acme"
    assert "Contact Email" not in rows[0]                          # absent fields dropped, not sent as None


def test_projection_folds_two_accepted_outlets_of_one_company_to_one_row(monkeypatch):
    """One company covered by two outlets in one run must project ONE row, the same folded record the graph
    is built from — the projection reads through considerations.fold, not the raw list (ADR-0021)."""
    from builder import build

    rows = []
    monkeypatch.setattr(build.baserow, "upsert_lead", lambda row: rows.append(row))
    data = {"considerations": [
        {"company": {"name": "Acme", "domain": "acme.com", "country": "United States"},
         "decision": "Accepted", "reason": "r", "cites": ["https://a/x"]},
        {"company": {"name": "Acme, Inc.", "domain": "acme.com", "country": "United States"},
         "decision": "Accepted", "reason": "r", "cites": ["https://b/y"]},   # same company, second outlet
    ]}
    build._project_baserow(data)
    assert len(rows) == 1 and rows[0]["Company"] == "Acme"         # folded to one, not two divergent rows
