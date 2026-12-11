"""Executable Gherkin for the search layer (pytest-bdd, strict).

Binds features/search/banned_sources.feature to the real search code. An unbound step
raises (StepDefinitionNotFoundError), so a scenario with no implementation fails.
"""
from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from agent.tools import search

scenarios("../features/search/banned_sources.feature")


@pytest.fixture
def ctx() -> dict:
    return {"raw": [], "out": [], "max": 10, "scheme": None}


@given(parsers.parse('the search provider returns a result from "{domain}"'))
def _from_domain(ctx, domain):
    ctx["raw"].append({"url": f"https://{domain}/article", "title": domain})


@given("the search provider returns a result from a company's own site")
def _from_company(ctx):
    ctx["raw"].append({"url": "https://acme-robotics.com/news/series-a", "title": "Acme"})


@given(parsers.parse('the search provider returns a result with a "{scheme}" scheme URL'))
def _bad_scheme(ctx, scheme):
    ctx["scheme"] = scheme
    ctx["raw"].append({"url": f"{scheme}:alert(1)", "title": "bad"})


@given(parsers.parse("the search provider returns {n:d} allowed results"))
def _n_allowed(ctx, n):
    ctx["raw"] = [{"url": f"https://ex{i}.example/a", "title": f"ex{i}"} for i in range(n)]


@given(parsers.parse("the configured maximum per query is {n:d}"))
def _set_max(ctx, n):
    ctx["max"] = n


@when("the search layer runs a lane query")
def _run(ctx, monkeypatch):
    monkeypatch.setattr(search, "_provider_search", lambda q, **k: list(ctx["raw"]))
    cfg = {
        "endpoint": "https://search.invalid",
        "max_results_per_query": ctx["max"],
        "banned_domains": ["glassdoor.com", "reddit.com", "linkedin.com"],
    }
    ctx["out"] = search.run("fintech startup series a united states", cfg)


@then(parsers.parse('the "{domain}" result is not in the output'))
def _domain_absent(ctx, domain):
    assert all(domain not in r["url"] for r in ctx["out"])


@then("the company's own result is in the output")
def _company_present(ctx):
    assert any("acme-robotics.com" in r["url"] for r in ctx["out"])


@then("no result with that scheme is in the output")
def _scheme_absent(ctx):
    assert all(not r["url"].startswith(f"{ctx['scheme']}:") for r in ctx["out"])


@then(parsers.parse("at most {n:d} results are returned"))
def _at_most(ctx, n):
    assert len(ctx["out"]) <= n
