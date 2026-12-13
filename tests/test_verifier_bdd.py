"""Executable Gherkin for the verifier's append-only check (pytest-bdd, strict).

Builds two real temporary Kuzu graphs (prior history vs working tree) via check_append_only_runs and
diffs their log nodes. No network, no committed graph, no git.
"""
from __future__ import annotations

import pytest
from pytest_bdd import given, scenarios, then, when

from verifier import verify as V

scenarios("../features/verifier/append_only.feature")


def _run(run_id, *, domain="ex.com", url="https://ex.com/news", excerpt="raised $5M Series A"):
    return {
        "run": {"run_id": run_id, "started_at": "2026-12-10T00:00:00+00:00",
                "model": "m", "config_hash": "h"},
        "queries": [{"query_id": "q1", "text": "series a us", "lane": "fintech",
                     "issued_at": "2026-12-10T00:00:00+00:00",
                     "results": [{"url": url, "pursued": True}]}],
        "sources": [{"url": url, "fetched_at": "2026-12-10T00:00:00+00:00",
                     "http_status": 200, "content_hash": "d" * 64, "excerpt": excerpt}],
        "considerations": [{
            "company": {"name": "Ex", "domain": domain, "country": "United States",
                        "org_type": "for-profit"},
            "decision": "ReviewedOut", "reason": "x", "evidence_state": "reported"}],
    }


@pytest.fixture
def ctx():
    return {"prior": [_run("rA")], "new": None}


@given("a prior run's records exist in the graph")
def _prior(ctx):
    ctx["prior"] = [_run("rA")]


@when("a new run adds its own records")
def _add(ctx):
    ctx["new"] = [*ctx["prior"], _run("rB", domain="two.com", url="https://two.com/news")]


@when("a new run changes a prior record")
def _change(ctx):
    ctx["new"] = [_run("rA", excerpt="raised $50M Series C")]   # same Source id, new excerpt


@when("a new run deletes a prior record")
def _delete(ctx):
    ctx["prior"] = [_run("rA"), _run("rB", domain="two.com", url="https://two.com/news")]
    ctx["new"] = [_run("rA")]


@then("the verifier passes")
def _passes(ctx):
    assert V.check_append_only_runs(ctx["prior"], ctx["new"]) == []


@then("the verifier fails the run")
def _fails(ctx):
    assert V.check_append_only_runs(ctx["prior"], ctx["new"]) != []
