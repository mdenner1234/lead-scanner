"""Executable Gherkin for the builder (pytest-bdd, strict).

Graph scenarios run against a real temporary Kuzu graph; the projection scenario uses a mocked
Baserow transport. No network, no committed graph, no token.
"""
from __future__ import annotations

import httpx
import kuzu
import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from agent.tools import baserow
from builder import build

scenarios("../features/builder/builder.feature")


def _run(run_id, considerations=()):
    return {
        "run": {"run_id": run_id, "started_at": "2026-12-12T00:00:00+00:00", "model": "m",
                "config_hash": "h", "lane_set": ["ai-saas"]},
        "queries": [], "sources": [], "considerations": list(considerations),
    }


def _cons(domain="acme.com", name="Acme"):
    return {"company": {"name": name, "domain": domain, "country": "United States", "org_type": "for-profit"},
            "decision": "Accepted", "reason": "r", "evidence_state": "observed", "cites": []}


def _read(graph_dir, query, params=None):
    return build._rows(kuzu.Connection(kuzu.Database(str(graph_dir))), query, params)


@pytest.fixture
def ctx(tmp_path):
    return {"g": tmp_path / "g", "calls": []}


# --- graph scenarios --------------------------------------------------------------------

@given(parsers.parse('a graph built from run "{run_id}"'))
def _graph_run(ctx, run_id):
    build.write_graph(_run(run_id, [_cons()]), ctx["g"])


@when(parsers.parse('run "{run_id}" is built on top of it'))
def _build_on_top(ctx, run_id):
    build.write_graph(_run(run_id, [_cons(name="Acme Later")]), ctx["g"])


@then("both runs are still recorded in the graph")
def _both_runs(ctx):
    assert {row[0] for row in _read(ctx["g"], "MATCH (r:Run) RETURN r.run_id")} == {"r1", "r2"}


@given(parsers.parse('a graph built from run "{run_id}" for domain "{domain}" named "{name}"'))
def _graph_named(ctx, run_id, domain, name):
    build.write_graph(_run(run_id, [_cons(domain=domain, name=name)]), ctx["g"])


@when(parsers.parse('run "{run_id}" is built for domain "{domain}" named "{name}"'))
def _build_named(ctx, run_id, domain, name):
    build.write_graph(_run(run_id, [_cons(domain=domain, name=name)]), ctx["g"])


@then(parsers.parse('the graph holds exactly one company for "{domain}"'))
def _one_company(ctx, domain):
    rows = _read(ctx["g"], "MATCH (c:Company {domain:$d}) RETURN c.domain", {"d": domain})
    assert len(rows) == 1


@then("both names are kept as aliases")
def _two_aliases(ctx):
    aliases = set(_read(ctx["g"], "MATCH (c:Company) RETURN c.aliases")[0][0])
    assert {"Acme", "Acme, Inc."} <= aliases          # both spellings retained (domain also accrues)


# --- projection scenario ----------------------------------------------------------------

@given(parsers.parse('the projection table already has a row for "{company}"'))
def _existing_row(ctx, company, monkeypatch):
    def handler(request):
        ctx["calls"].append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"results": [{"id": 7}]})
        return httpx.Response(200, json={"id": 7})

    monkeypatch.setenv("BASEROW_API_TOKEN", "test-token")
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.baserow.io")
    monkeypatch.setattr(baserow, "_client", lambda: client)


@when(parsers.parse('the accepted lead "{company}" is projected'))
def _project(ctx, company):
    baserow.upsert_lead({"Domain": f"{company.lower()}.com", "Company": company})


@then("the existing row is updated and no duplicate row is created")
def _updated_not_duplicated(ctx):
    assert "PATCH" in ctx["calls"] and "POST" not in ctx["calls"]
