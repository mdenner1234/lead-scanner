"""Discriminating tests for the gate: each proves a check actually fires when its
invariant is broken. If a check is neutralized (made to always pass), these fail.
"""
from __future__ import annotations

import copy

from verifier import verify as V


def _valid_run() -> dict:
    return {
        "run": {"run_id": "20261210-000000", "started_at": "2026-12-10T00:00:00+00:00",
                "model": "deepseek/deepseek-chat-v3", "config_hash": "abc123"},
        "queries": [{"query_id": "q1", "text": "series a us", "lane": "fintech",
                     "issued_at": "2026-12-10T00:00:00+00:00",
                     "results": [{"url": "https://ex.com/news", "pursued": True}]}],
        "sources": [{"url": "https://ex.com/news", "fetched_at": "2026-12-10T00:00:00+00:00",
                     "http_status": 200, "content_hash": "d" * 64,
                     "excerpt": "raised $12M Series A"}],
        "considerations": [{
            "company": {"name": "Ex", "domain": "ex.com", "country": "United States",
                        "org_type": "for-profit"},
            "decision": "Accepted", "reason": "fits", "evidence_state": "observed",
            "round": {"stage": "Series A", "amount_usd": 12_000_000,
                      "amount_raw": "raised $12M Series A", "evidence_url": "https://ex.com/news"},
            "cites": ["https://ex.com/news"],
        }],
    }


def test_valid_run_has_no_violations():
    assert V.verify(_valid_run()) == []


def test_accepted_non_us_is_caught():
    d = copy.deepcopy(_valid_run())
    d["considerations"][0]["company"]["country"] = "United Kingdom"
    assert any("non-US" in m for m in V.check_scope(d))


def test_empty_reason_is_caught():
    d = copy.deepcopy(_valid_run())
    d["considerations"][0]["reason"] = "  "
    assert any("empty reason" in m for m in V.check_completeness(d))


def test_pursued_result_without_source_is_caught():
    d = copy.deepcopy(_valid_run())
    d["sources"] = []
    assert any("no Source" in m for m in V.check_completeness(d))


def test_accepted_without_cited_evidence_is_caught():
    d = copy.deepcopy(_valid_run())
    d["considerations"][0]["cites"] = []
    assert any("no cited sources" in m or "not cited" in m for m in V.check_evidence(d))


def test_nonprofit_under_threshold_is_caught():
    d = copy.deepcopy(_valid_run())
    d["considerations"][0]["company"]["org_type"] = "nonprofit"
    d["considerations"][0]["round"]["amount_usd"] = 100_000
    assert any("nonprofit grant" in m for m in V.check_scope(d))


# --- Append-only (no silent deletion), UC #9 "Keep the record whole" (ADR-0007) --------------------
# These are the discriminating tests for check_append_only: each breaks the invariant and asserts the
# check fires. If check_append_only is neutralized to return [], test_mutation and test_deletion fail.

def _run(run_id: str, *, domain: str = "ex.com", url: str = "https://ex.com/news",
         phone: str = "", excerpt: str = "raised $5M Series A") -> dict:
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
                        "org_type": "for-profit", "business_phone": phone},
            "decision": "ReviewedOut", "reason": "x", "evidence_state": "reported"}],
    }


def test_a_clean_second_run_appends_without_violation():
    a = _run("rA")
    b = _run("rB", domain="two.com", url="https://two.com/news")
    assert V.check_append_only_runs([a], [a, b]) == []


def test_mutating_a_prior_log_node_is_caught():
    a = _run("rA", excerpt="raised $5M Series A")
    a_mut = _run("rA", excerpt="raised $50M Series C")   # same Source id (url+fetched_at), new excerpt
    assert any("mutated" in m for m in V.check_append_only_runs([a], [a_mut]))


def test_deleting_a_prior_run_is_caught():
    a = _run("rA")
    b = _run("rB", domain="two.com", url="https://two.com/news")
    assert any("deleted" in m for m in V.check_append_only_runs([a, b], [a]))


def test_entity_node_merge_is_allowed():
    # A later week resolving the Company's phone must NOT trip the append-only gate: Company is an
    # entity node, not a log node. Every log node is byte-identical, so there is no violation.
    a = _run("rA", phone="")
    a_resolved = _run("rA", phone="+1-415-555-0100")
    assert V.check_append_only_runs([a], [a_resolved]) == []


def test_no_prior_history_is_vacuously_clean():
    # The first-ever run has no prior committed history: the check must pass, not crash on an empty
    # graph (regression for the empty-side build).
    assert V.check_append_only_runs([], [_run("rA")]) == []


def test_all_prior_runs_deleted_is_caught():
    # Wiping the whole history is the extreme deletion case: every prior log node is a deletion.
    a = _run("rA")
    violations = V.check_append_only_runs([a], [])
    assert violations and all("deleted" in m for m in violations)


def test_unreplayable_history_is_reported_not_raised():
    # A prior run file edited so a run_id now collides must be REPORTED as a violation, not a traceback.
    a = _run("rA")
    a_dup = _run("rA", domain="other.com", url="https://other.com/x")
    violations = V.check_append_only_runs([a], [a, a_dup])   # duplicate run_id in the new history
    assert any("not replayable" in m for m in violations)
