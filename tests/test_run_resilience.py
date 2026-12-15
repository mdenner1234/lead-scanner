"""Discriminating tests for the run-driver resilience seam (ADR-0019).

Three guarantees, each proved by a test that FAILS if the guard is removed:
  * preflight() turns a dead-end model/provider routing config into an immediate, legible error
    (naming the model + routing) instead of a mid-run 404 traceback;
  * a single model failure is ISOLATED — the run records what it can and keeps going, never aborts;
  * a TOTAL model outage fails CLOSED — the run raises instead of committing an empty, degraded success.

The model is never called: openrouter._chat / triage / extract_and_classify and search.run / fetch.get
are stubbed so these run offline and prove the deterministic control flow, not the model's judgment.
"""
from __future__ import annotations

import httpx
import pytest
from jsonschema import validate

from agent import modelcalls, run
from agent.tools import openrouter


def _http_status_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.HTTPStatusError("err", request=req, response=httpx.Response(code, request=req))


def _fresh_stats() -> dict:
    return {"model_calls": 0, "model_fail": 0}


# --- preflight: a dead-end routing config fails fast and legibly -----------------------------

def test_preflight_passes_when_the_model_resolves(monkeypatch):
    monkeypatch.setattr(openrouter, "_chat", lambda system, user, temperature, **_k: {"ok": True})
    assert openrouter.preflight() is None                       # no raise => routing is reachable


def test_preflight_turns_a_404_into_a_legible_config_error(monkeypatch):
    def _raise(*_a, **_k):
        raise _http_status_error(404)
    monkeypatch.setattr(openrouter, "_chat", _raise)
    with pytest.raises(RuntimeError) as exc:
        openrouter.preflight()
    msg = str(exc.value)
    assert "404" in msg and "provider" in msg                   # says WHAT failed
    assert openrouter.CONFIG["model"]["slug"] in msg            # ...and for which model, so it is actionable


def test_preflight_reports_a_missing_key_or_credit(monkeypatch):
    def _raise(*_a, **_k):
        raise _http_status_error(402)                           # out of credit
    monkeypatch.setattr(openrouter, "_chat", _raise)
    with pytest.raises(RuntimeError, match="402"):
        openrouter.preflight()


# --- per-query isolation: one bad triage call cannot abort the run --------------------------

def test_triage_failure_is_isolated_and_skips_with_a_reason(monkeypatch):
    def _raise(*_a, **_k):
        raise _http_status_error(500)
    monkeypatch.setattr(openrouter, "triage", _raise)
    stats = _fresh_stats()
    results = [{"url": "https://a.com/x"}, {"url": "https://b.com/y"}]
    triage = run._triage("q", results, stats)                   # does NOT raise
    assert triage["pursue"] == []                               # nothing pursued on a failed call
    assert set(triage["skip"]) == {"https://a.com/x", "https://b.com/y"}
    assert all("triage unavailable" in r for r in triage["skip"].values())
    assert stats == {"model_calls": 1, "model_fail": 1}         # the failure is counted


def test_triage_success_is_passed_through(monkeypatch):
    monkeypatch.setattr(openrouter, "triage",
                        lambda q, results, ont, **_k: {"pursue": ["https://a.com/x"], "skip": {}})
    stats = _fresh_stats()
    triage = run._triage("q", [{"url": "https://a.com/x"}], stats)
    assert triage["pursue"] == ["https://a.com/x"]
    assert stats == {"model_calls": 1, "model_fail": 0}         # a success is NOT counted as a failure


# --- per-URL isolation: a failed analysis logs the source and invents no company -------------

def test_consider_isolates_a_model_failure(monkeypatch):
    src = {"url": "https://acme.com", "fetched_at": "2026-12-14T00:00:00+00:00",
           "http_status": 200, "content_hash": "h", "text": "page text", "excerpt": ""}
    monkeypatch.setattr(run.fetch, "get", lambda url: dict(src))
    def _raise(*_a, **_k):
        raise _http_status_error(503)
    monkeypatch.setattr(openrouter, "extract_and_classify", _raise)
    out = run.RunOutput(run={})
    stats = _fresh_stats()
    run._consider("https://acme.com", "a-lane", out, stats)     # does NOT raise
    assert len(out.sources) == 1                                # the fetched source IS recorded
    assert out.considerations == []                             # ...but no company is invented
    assert stats == {"model_calls": 1, "model_fail": 1}


# --- whole-run behaviour: partial tolerated, total failure fails closed ----------------------

def _stub_run_env(monkeypatch, *, triage):
    """Minimal offline environment for run.run(): one result per query, no real network."""
    monkeypatch.setattr(openrouter, "preflight", lambda *a, **k: None)
    monkeypatch.setattr(run.search, "run",
                        lambda query_text, cfg: [{"url": "https://a.com", "title": "t", "rank": 1}])
    monkeypatch.setattr(openrouter, "triage", triage)


def test_run_fails_closed_when_every_model_call_fails(monkeypatch):
    def _raise(*_a, **_k):
        raise _http_status_error(404)
    _stub_run_env(monkeypatch, triage=_raise)
    with pytest.raises(RuntimeError, match="model unavailable for the entire run"):
        run.run()                                               # a total outage must NOT commit a run


def test_run_tolerates_a_healthy_empty_result(monkeypatch):
    # Model is up (triage succeeds) but nothing is pursued: a legitimate empty run, NOT a failure.
    _stub_run_env(monkeypatch, triage=lambda q, results, ont, **_k: {"pursue": [], "skip": {}})
    out = run.run()                                             # does NOT raise
    validate(out.as_dict(), run.SCHEMA)
    assert out.run["counts"]["considered"] == 0
    assert out.run["counts"]["model_failures"] == 0
    assert out.run["counts"]["model_calls"] > 0                 # calls happened; none failed


# --- model-call log (ADR-0026): captured in memory, NEVER serialized into the run JSON -------

def test_model_call_log_is_captured_but_never_in_the_serialized_run(monkeypatch):
    _stub_run_env(monkeypatch, triage=lambda q, results, ont, **_k: {"pursue": [], "skip": {}})
    out = run.run()
    assert out.model_call_log is not None                       # held in memory for the composition root to flush
    assert "model_call_log" not in out.as_dict()               # ...but raw model I/O never enters the run JSON/git


def test_consider_back_fills_the_resolved_company_onto_its_model_calls(monkeypatch):
    """The model seam cannot know the company at call time; run._consider tags this page's calls once
    extraction resolves it, so a troubleshooter can filter the model-call log by company (ADR-0026)."""
    src = {"url": "https://acme.com", "fetched_at": "2026-12-14T00:00:00+00:00",
           "http_status": 200, "content_hash": "h", "text": "page", "excerpt": ""}
    monkeypatch.setattr(run.fetch, "get", lambda url: dict(src))

    def _extract(text, ont, *, log=None, context=None):
        if log is not None:                                     # the real seam records here; the stub stands in
            log.record(call_type="extract", step=11, context=context,
                       request="r", response="x", status="ok")
        return {"extracted": {"name": "Acme Corp", "country": "United States", "org_type": "for-profit"},
                "classified": {"decision": "ReviewedOut", "reason": "fit"}}

    monkeypatch.setattr(openrouter, "extract_and_classify", _extract)
    out = run.RunOutput(run={})
    log = modelcalls.ModelCallLog()
    run._consider("https://acme.com", "a-lane", out, _fresh_stats(), log)
    assert log.calls[0]["company"] == "Acme Corp"              # back-filled by tag_since after extraction
