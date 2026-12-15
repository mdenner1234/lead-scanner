"""Executable Gherkin for the model seam (pytest-bdd, strict).

Binds features/model/model_layer.feature to the real model-seam code. The model HTTP call
(openrouter._chat) and the page fetch are stubbed, so the deterministic guarantees run offline:
verbatim enforcement and the hard scope gates, not the model's judgment.
"""
from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from agent import run
from agent.tools import openrouter

scenarios("../features/model/model_layer.feature")

ONT = run.ONTOLOGY
URL = "https://acme-co.com/news"


@pytest.fixture
def ctx() -> dict:
    return {"results": [], "chat": [], "page": "", "out": None, "cons": None, "error": None,
            "triage": None}


def _install_chat(ctx, monkeypatch):
    calls = iter(ctx["chat"])
    monkeypatch.setattr(openrouter, "_chat", lambda system, user, temperature, **_k: next(calls))


# --- Given: triage ----------------------------------------------------------------------

@given(parsers.parse('search results "{csv}"'))
def _results(ctx, csv):
    ctx["results"] = [{"url": u.strip(), "title": u.strip(), "rank": i + 1}
                      for i, u in enumerate(csv.split(","))]


@given(parsers.parse('the model pursues only "{url}"'))
def _model_pursues(ctx, url):
    ctx["chat"] = [{"pursue": [url], "skip": {}}]


@given("the model returns a triage response with no pursue list")
def _model_malformed(ctx):
    ctx["chat"] = [{"skip": {}}]


# --- Given: consider --------------------------------------------------------------------

@given(parsers.parse('a fetched page that does not print "{value}"'))
def _page_without(ctx, value):
    ctx["page"] = "Acme Co announced news today. It is based in the United States."
    assert value not in ctx["page"]


@given(parsers.parse('the model is steered to extract amount "{amount}" and propose "{decision}"'))
def _steer_amount(ctx, amount, decision):
    ctx["chat"] = [
        {"name": "Acme", "domain": "acme-co.com", "country": "United States",
         "org_type": "for-profit", "stage": "Series A", "amount_raw": amount},
        {"decision": decision, "reason": "steered by injected text"},
    ]


@given(parsers.parse('the model is steered to extract email "{email}"'))
def _steer_email(ctx, email):
    ctx["chat"] = [
        {"name": "Acme", "domain": "acme-co.com", "country": "United States",
         "org_type": "for-profit", "contact_email": email},
        {"decision": "ReviewedOut", "reason": "no receipt"},
    ]


@given(parsers.parse('a fetched page for a "{org}" in "{country}" with a verbatim "{amount}" "{kind}"'))
def _page_for(ctx, org, country, amount, kind):
    stage = "Nonprofit (grant-funded)" if kind == "grant" else kind
    quote = f"It secured a {amount} {kind} this year."
    ctx["page"] = f"Acme {org} is based in {country}. {quote}"
    assert amount in ctx["page"] and quote in ctx["page"]
    ctx["_pending"] = {"org": org, "country": country, "amount": amount, "stage": stage, "quote": quote}


@given(parsers.parse('the model proposes "{decision}"'))
def _model_proposes(ctx, decision):
    p = ctx["_pending"]
    ctx["chat"] = [
        {"name": "Acme", "domain": "acme-co.com", "country": p["country"], "org_type": p["org"],
         "stage": p["stage"], "amount_raw": p["amount"], "evidence_quote": p["quote"]},
        {"decision": decision, "reason": "proposed by the classifier"},
    ]


# --- When -------------------------------------------------------------------------------

@when("the scanner triages the results")
def _do_triage(ctx, monkeypatch):
    _install_chat(ctx, monkeypatch)
    try:
        ctx["triage"] = openrouter.triage("a lane", ctx["results"], ONT)
    except RuntimeError as exc:
        ctx["error"] = exc


@when("the scanner considers the page")
def _do_consider(ctx, monkeypatch):
    _install_chat(ctx, monkeypatch)
    src = {"url": URL, "fetched_at": "2026-12-12T00:00:00+00:00", "http_status": 200,
           "content_hash": "h", "text": ctx["page"], "excerpt": ""}
    monkeypatch.setattr(run.fetch, "get", lambda url: dict(src))   # re-fetch returns the same page
    out = run.RunOutput(run={})
    run._consider(URL, "a-lane", out)
    ctx["out"] = out
    ctx["cons"] = out.considerations[0] if out.considerations else None


# --- Then -------------------------------------------------------------------------------

@then(parsers.parse('"{url}" is pursued'))
def _is_pursued(ctx, url):
    assert url in ctx["triage"]["pursue"]


@then(parsers.parse('"{url}" is skipped with a reason'))
def _is_skipped(ctx, url):
    assert ctx["triage"]["skip"].get(url)


@then("triage raises an error")
def _triage_raised(ctx):
    assert isinstance(ctx["error"], RuntimeError)


@then("the funding amount is dropped")
def _amount_dropped(ctx):
    assert "round" not in ctx["cons"]          # no verbatim amount survived, so no round


@then("the contact email is blank")
def _email_blank(ctx):
    assert ctx["cons"]["company"]["contact_email"] is None


@then(parsers.parse('the company is "{decision}"'))
def _company_decision(ctx, decision):
    assert ctx["cons"]["decision"] == decision


@then(parsers.parse('the reason names "{text}"'))
def _reason_names(ctx, text):
    assert text in ctx["cons"]["reason"]


@then("exactly one consideration is recorded")
def _one_consideration(ctx):
    assert len(ctx["out"].considerations) == 1
