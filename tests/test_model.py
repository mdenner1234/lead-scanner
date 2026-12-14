"""Discriminating unit tests for the model seam (triage, extract+classify, consideration mapping).

The model is never called: ``openrouter._chat`` is stubbed so these run offline and prove the
deterministic guarantees (verbatim enforcement + the hard scope gates), not the model's judgment.
"""
from __future__ import annotations

import pytest
from jsonschema import validate

from agent import considerations, run
from agent.tools import openrouter

CONS_SCHEMA = run.SCHEMA["properties"]["considerations"]["items"]
ONT = run.ONTOLOGY
URL = "https://acme-robotics.com/news"
PAGE = "Acme Robotics raised a $12 million Series A led by Example Ventures."


def _queue_chat(monkeypatch, responses):
    calls = iter(responses)
    monkeypatch.setattr(openrouter, "_chat", lambda system, user, temperature: next(calls))


def _analysis(extracted=None, classified=None):
    return {"extracted": extracted or {}, "classified": classified or {}}


# --- triage ------------------------------------------------------------------------------

def test_triage_marks_every_result_and_drops_invented(monkeypatch):
    results = [{"url": "https://a.com/x", "title": "A"}, {"url": "https://b.com/y", "title": "B"}]
    _queue_chat(monkeypatch, [{"pursue": ["https://a.com/x", "https://evil.invented/z"],
                               "skip": {"https://b.com/y": "directory"}}])
    out = openrouter.triage("fintech", results, ONT)
    assert out["pursue"] == ["https://a.com/x"]                      # invented URL dropped
    assert out["skip"]["https://b.com/y"] == "directory"
    assert set(out["pursue"]) | set(out["skip"]) == {r["url"] for r in results}


def test_triage_defaults_a_skip_reason(monkeypatch):
    results = [{"url": "https://a.com/x"}, {"url": "https://b.com/y"}]
    _queue_chat(monkeypatch, [{"pursue": ["https://a.com/x"], "skip": {}}])
    out = openrouter.triage("q", results, ONT)
    assert out["skip"]["https://b.com/y"] == "not prioritized"       # every skip carries a reason


def test_triage_malformed_response_raises(monkeypatch):
    _queue_chat(monkeypatch, [{"nope": 1}])
    with pytest.raises(RuntimeError):                                # not a silent "pursue everything"
        openrouter.triage("q", [{"url": "https://a.com"}], ONT)


def test_message_json_rejects_non_json():
    with pytest.raises(RuntimeError):
        openrouter._message_json({"choices": [{"message": {"content": "not json"}}]})


def test_message_json_rejects_non_object():
    with pytest.raises(RuntimeError):
        openrouter._message_json({"choices": [{"message": {"content": "[1, 2]"}}]})


# --- extract: verbatim enforcement -------------------------------------------------------

def test_extract_nulls_fabricated_amount_and_email(monkeypatch):
    _queue_chat(monkeypatch, [
        {"name": "Acme", "amount_raw": "$99,000,000", "evidence_quote": "fabricated",
         "contact_email": "ceo@acme.com", "stage": "Series A", "amount_usd": 99000000},
        {"decision": "ReviewedOut", "reason": "n/a"},
    ])
    out = openrouter.extract_and_classify(PAGE, ONT)
    assert out["extracted"]["amount_raw"] is None                    # not in the page -> nulled (UC#4)
    assert out["extracted"]["evidence_quote"] is None
    assert out["extracted"]["contact_email"] is None                # not printed -> nulled (UC#8)


def test_extract_keeps_verbatim_amount(monkeypatch):
    _queue_chat(monkeypatch, [
        {"name": "Acme", "amount_raw": "$12 million", "evidence_quote": PAGE,
         "stage": "Series A", "amount_usd": 12000000},
        {"decision": "Accepted", "reason": "fits"},
    ])
    out = openrouter.extract_and_classify(PAGE, ONT)
    assert out["extracted"]["amount_raw"] == "$12 million"
    assert out["extracted"]["evidence_quote"] == PAGE


# --- _to_consideration: mapping + hard scope gates ---------------------------------------

def test_consideration_is_schema_valid_and_cites_the_url():
    cons = run._to_consideration(_analysis(
        {"name": "Acme", "domain": "acme-robotics.com", "country": "United States",
         "org_type": "for-profit", "stage": "Series A", "amount_raw": "$12 million", "amount_usd": 12_000_000},
        {"decision": "Accepted", "reason": "US Series A", "evidence_state": "observed", "fit_score": 80}),
        "ai-saas", URL)
    validate(cons, CONS_SCHEMA)
    assert cons["decision"] == "Accepted"
    assert cons["cites"] == [URL]
    assert cons["round"]["evidence_url"] == URL


def test_non_us_company_is_reviewed_out(monkeypatch):
    cons = run._to_consideration(_analysis(
        {"name": "Maplesoft", "country": "Canada", "org_type": "for-profit", "stage": "Series A",
         "amount_raw": "$5M", "amount_usd": 5_000_000},
        {"decision": "Accepted", "reason": "looks good"}), "fintech", URL)
    validate(cons, CONS_SCHEMA)
    assert cons["decision"] == "ReviewedOut"
    assert "Canada" in cons["reason"]                               # UC#3


def test_below_threshold_nonprofit_is_reviewed_out():
    cons = run._to_consideration(_analysis(
        {"name": "Small Cause Org", "country": "United States", "org_type": "nonprofit", "stage": "Nonprofit (grant-funded)",
         "amount_raw": "$100,000", "amount_usd": 100_000},
        {"decision": "Accepted", "reason": "nice mission"}), "nonprofit-cybersecurity", URL)
    assert cons["decision"] == "ReviewedOut"
    assert "500,000" in cons["reason"]                             # UC#6


def test_qualifying_nonprofit_is_accepted():
    cons = run._to_consideration(_analysis(
        {"name": "Cyber Good Fund", "country": "United States", "org_type": "nonprofit", "stage": "Nonprofit (grant-funded)",
         "amount_raw": "$750,000", "amount_usd": 750_000},
        {"decision": "Accepted", "reason": "grant above threshold"}), "nonprofit-cybersecurity", URL)
    validate(cons, CONS_SCHEMA)
    assert cons["decision"] == "Accepted"                          # UC#2


def test_accepted_forprofit_without_receipt_is_reviewed_out():
    cons = run._to_consideration(_analysis(
        {"name": "No Receipt Inc", "country": "United States", "org_type": "for-profit"},
        {"decision": "Accepted", "reason": "seems fundable"}), "ai-saas", URL)
    assert cons["decision"] == "ReviewedOut"
    assert "Series A-D" in cons["reason"]                           # no round -> stage gate


def test_seed_forprofit_is_reviewed_out():
    cons = run._to_consideration(_analysis(
        {"name": "Seedling AI", "country": "United States", "org_type": "for-profit", "stage": "Seed",
         "amount_raw": "$2 million"},
        {"decision": "Accepted", "reason": "early but promising"}), "ai-saas", URL)
    assert cons["decision"] == "ReviewedOut"                        # Seed is not in the Accepted rubric
    assert "Series A-D" in cons["reason"]


def test_undetermined_org_type_cannot_be_accepted():
    cons = run._to_consideration(_analysis(
        {"country": "United States", "org_type": None, "stage": "Series A",
         "amount_raw": "$9 million"},
        {"decision": "Accepted", "reason": "looks fundable"}), "ai-saas", URL)
    assert cons["company"]["org_type"] in ("for-profit", "nonprofit")   # schema still valid
    # org_type None with a non-grant stage is undetermined -> must not accept on the permissive branch
    assert cons["decision"] == "ReviewedOut"


def test_amount_usd_is_parsed_from_verbatim_not_the_model_number():
    cons = run._to_consideration(_analysis(
        {"country": "United States", "org_type": "nonprofit", "stage": "Nonprofit (grant-funded)",
         "amount_raw": "$100,000", "amount_usd": 99_000_000},   # model number is a lie; must be ignored
        {"decision": "Accepted", "reason": "nice"}), "nonprofit-cybersecurity", URL)
    assert cons["round"]["amount_usd"] == 100_000             # parsed from "$100,000", not 99,000,000
    assert cons["decision"] == "ReviewedOut"                  # so the threshold gate still catches it


def test_unparseable_grant_amount_is_reviewed_out():
    cons = run._to_consideration(_analysis(
        {"country": "United States", "org_type": "nonprofit", "stage": "Nonprofit (grant-funded)",
         "amount_raw": "an undisclosed sum"},
        {"decision": "Accepted", "reason": "nice"}), "nonprofit-cybersecurity", URL)
    assert cons["round"]["amount_usd"] is None                # no number -> cannot clear the threshold
    assert cons["decision"] == "ReviewedOut"


def test_domain_and_website_never_use_the_publisher_host():
    cons = run._to_consideration(_analysis(
        {"name": "Acme", "country": "United States", "org_type": "for-profit"},
        {"decision": "ReviewedOut", "reason": "n/a"}), "ai-saas", "https://techcrunch.com/2026/x")
    assert cons["company"]["domain"] is None                  # no domain on the page -> null, never the publisher host
    assert cons["company"]["website"] is None


def test_enum_sets_are_derived_from_the_schema():
    cons = run.SCHEMA["properties"]["considerations"]["items"]["properties"]
    comp = cons["company"]["properties"]
    # Drift between run.py's coercion sets and the schema enums fails here (F-5).
    assert run._ORG_TYPES == set(comp["org_type"]["enum"])
    assert run._DECISIONS == set(cons["decision"]["enum"])
    assert run._EVIDENCE_STATES == set(cons["evidence_state"]["enum"])
    assert run._STAGES == set(cons["round"]["properties"]["stage"]["enum"])


# --- _consider: one record per company + the re-fetch receipt gate -----------------------

def _src(text):
    return {"url": URL, "fetched_at": "2026-12-12T00:00:00+00:00", "http_status": 200,
            "content_hash": "h", "text": text, "excerpt": ""}


def test_consider_records_exactly_one_consideration(monkeypatch):
    out = run.RunOutput(run={})
    monkeypatch.setattr(run.fetch, "get", lambda url: _src(PAGE))
    monkeypatch.setattr(run.openrouter, "extract_and_classify", lambda text, ont: _analysis(
        {"country": "United States", "org_type": "for-profit", "name": "Acme",
         "domain": "acme-robotics.com"},
        {"decision": "ReviewedOut", "reason": "passed on fit"}))
    run._consider(URL, "ai-saas", out)
    assert len(out.considerations) == 1                            # UC#5: one record even when passed
    assert len(out.sources) == 1
    assert out.considerations[0]["decision"] == "ReviewedOut"


def test_consider_returns_refusal_reason_on_a_blocked_fetch(monkeypatch):
    out = run.RunOutput(run={})
    def _refuse(url):
        raise run.fetch.FetchRefused("paywall", url)
    monkeypatch.setattr(run.fetch, "get", _refuse)
    reason = run._consider(URL, "ai-saas", out)
    assert reason == "paywall"                                     # caller records it so pursued != missing-Source
    assert out.considerations == [] and out.sources == []


# --- run-level dedup: one consideration per company per run (ADR-0021) --------------------

def _c(name, *, decision="ReviewedOut", cites, fit=None, country="United States"):
    c = {"company": {"name": name, "domain": None, "country": country, "org_type": "for-profit"},
         "decision": decision, "reason": "r", "evidence_state": "observed", "cites": list(cites)}
    if fit is not None:
        c["fit_score"] = fit
    return c


def test_dedup_folds_two_considerations_for_one_company_and_unions_cites():
    folded = considerations.fold([
        _c("Common Good Cyber Fund", cites=["https://a.com/x"]),
        _c("Common Good Cyber Fund", cites=["https://b.com/y"]),   # same key: two outlets, one company
    ])
    assert len(folded) == 1                                        # one record, not a double-count / graph collision
    assert folded[0]["cites"] == ["https://a.com/x", "https://b.com/y"]   # every source stays linked


def test_dedup_keeps_the_accepted_outcome_over_reviewed_out():
    folded = considerations.fold([
        _c("Acme", decision="ReviewedOut", cites=["u1"]),
        _c("Acme", decision="Accepted", cites=["u2"]),
    ])
    assert len(folded) == 1 and folded[0]["decision"] == "Accepted"   # the stronger outcome wins


def test_dedup_never_folds_unnamed_companies():
    folded = considerations.fold([
        _c("(name not found)", cites=["u1"]),
        _c("", cites=["u2"]),
    ])
    assert len(folded) == 2                                        # no identity -> never the same company


def test_dedup_keeps_two_genuinely_different_companies():
    folded = considerations.fold([_c("Avantos", cites=["u1"]), _c("Blue Origin", cites=["u2"])])
    assert len(folded) == 2


def test_consider_receipt_gate_downgrades_when_quote_absent(monkeypatch):
    out = run.RunOutput(run={})
    monkeypatch.setattr(run.fetch, "get", lambda url: _src("a page that no longer states the amount"))
    monkeypatch.setattr(run.openrouter, "extract_and_classify", lambda text, ont: _analysis(
        {"name": "Acme", "country": "United States", "org_type": "for-profit", "stage": "Series A",
         "amount_raw": "$12 million", "evidence_quote": "Acme raised a $12 million Series A."},
        {"decision": "Accepted", "reason": "fits"}))
    run._consider(URL, "ai-saas", out)
    assert out.considerations[0]["decision"] == "ReviewedOut"      # funding sentence absent on re-fetch
    assert "receipt" in out.considerations[0]["reason"].lower()
