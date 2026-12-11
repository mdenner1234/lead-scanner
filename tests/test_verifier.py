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
