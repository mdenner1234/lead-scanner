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
    """build._project_baserow projects Accepted leads only, keyed on the Company name (ADR-0020), with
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
    assert rows[0]["Status"] == "Accepted"                        # decision -> the table's Status option
    assert "Company Contact Email" not in rows[0]                  # the REAL column; absent field dropped, not None


def test_to_row_uses_the_real_table_field_names_and_option_values():
    """A for-profit Series A lead maps to the actual 'Scanned Leads' column names and single-select option
    text, and never writes a formula column — the exact failure the first live build hit (ADR-0022)."""
    from builder import build

    row = build._to_row({
        "decision": "Accepted", "fit_score": 9, "cites": ["https://x/1", "https://x/2"],
        "evidence_state": "observed", "reason": "strong",
        "round": {"stage": "Series A", "amount_raw": "$12M", "amount_usd": 12_000_000,
                  "announced_date": "2026-12-01", "lead_investor": "Acme VC", "evidence_quote": "raised $12M"},
        "company": {"name": "Applied Carbon", "org_type": "for-profit", "country": "United States",
                    "design_gap": "High gap", "ux_intensity": "High", "company_scale": "ICP"},
    })
    assert row["Org Type"] == "For-profit"                        # schema "for-profit" -> option "For-profit"
    assert row["Funding Stage"] == "Series A" and "Stage" not in row       # real column name, not the old one
    assert row["Lead Investor / Top Funder"] == "Acme VC" and "Lead Investor" not in row
    assert row["Funding Evidence (Receipt)"] == "raised $12M"
    assert row["Source Links"] == "https://x/1\nhttps://x/2"      # cites unioned into the one text column
    assert "Fit Score" not in row                                 # a formula column is never written (400)
    assert "Evidence URL" not in row and "Amount (USD)" not in row          # old phantom columns are gone


def test_to_row_maps_run_context_state_industry_and_rationale(monkeypatch):
    """The projection fills the columns the agent already produces but the first mapping skipped (ADR-0024):
    run date -> Week Of, run id -> Scan ID, hq_state -> State, industry -> Industry, reason -> Notes,
    fit_breakdown -> Limitations. Wide selects are option-guarded so an off-list value drops, never 400s."""
    from builder import build

    row = build._to_row(
        {"decision": "Accepted", "cites": [], "reason": "why accepted", "fit_breakdown": "weak UX surface",
         "industry": "Energy / Climate",                      # industry is CONSIDERATION-level, not company (schema)
         "company": {"name": "Applied Carbon", "country": "United States", "hq_state": "Texas"}},
        {"run_id": "20261214-185921", "started_at": "2026-12-14T18:59:21Z"},
    )
    assert row["Week Of"] == "2026-12-14" and row["Scan ID"] == "20261214-185921"
    assert row["State (US — HQ)"] == "Texas"                   # a real option, projected
    assert row["Industry"] == "Energy / Climate"
    assert row["Notes"] == "why accepted" and row["Limitations / Not Verified"] == "weak UX surface"


def _log_client(results):
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"results": results})),
                        base_url="https://api.baserow.io")


def test_log_dedup_rejects_a_row_whose_run_id_does_not_match():
    """If Baserow ignores the space-containing 'Run ID' filter and returns an unrelated row, dedup must
    return False (append, not skip every later run's log) — judge-arch Finding 2."""
    assert baserow._log_has_run(_log_client([{"Run ID": "OTHER-RUN"}]), 1384979, "20261214-185921") is False


def test_log_dedup_accepts_a_matching_run_id():
    assert baserow._log_has_run(_log_client([{"Run ID": "r1"}]), 1384979, "r1") is True


def test_append_log_rows_is_non_fatal_when_the_write_fails(monkeypatch):
    """Losing the browsable field-log must never red the build — the committed run JSON is the source of
    truth (ADR-0025). Every POST here fails, yet append_log_rows returns without raising."""
    monkeypatch.setitem(baserow.CONFIG["baserow"], "log_table_id", 1384979)

    def handler(r):
        if r.method == "GET":
            return httpx.Response(200, json={"results": []})     # not yet logged for this run
        return httpx.Response(500, json={"error": "log table down"})   # every append fails

    _install(monkeypatch, handler)
    baserow.append_log_rows([{"Run ID": "r1", "Step": 1, "Field": "Company", "Result": "success"}])  # no raise


def test_project_log_sends_per_field_rows(monkeypatch):
    """build._project_log hands append_log_rows one row per accepted lead's field, carrying Field/Action/Result."""
    from builder import build

    captured: list = []
    monkeypatch.setattr(build.baserow, "append_log_rows", lambda rows: captured.extend(rows))
    cons = {"company": {"name": "Acme", "country": "United States"}, "decision": "Accepted", "reason": "r", "cites": []}
    build._project_log({"run": {"run_id": "r1", "started_at": "2026-12-12T00:00:00+00:00"}, "considerations": [cons]})
    assert captured and all(r["Company"] == "Acme" for r in captured)
    assert {"Field", "Action", "Result"} <= set(captured[0])

    # An off-list state / industry is DROPPED (safe degradation), not sent (which would 400 the row).
    off = build._to_row({"decision": "Accepted", "cites": [], "industry": "Underwater Basket Weaving",
                         "company": {"name": "X", "hq_state": "Puerto Rico"}})
    assert "State (US — HQ)" not in off and "Industry" not in off

    # The run's own fit_score is a different scale and is NOT written (Baserow owns the Fit Score formula).
    assert "Fit Score" not in build._to_row(
        {"decision": "Accepted", "fit_score": 70, "cites": [], "company": {"name": "Y"}})


def test_append_model_calls_posts_one_row_per_call(monkeypatch):
    """append_model_calls posts each captured model call to the AI Model Calls table (ADR-0026)."""
    posts = []

    def handler(r):
        if r.method == "GET":
            return httpx.Response(200, json={"results": []})         # this run not yet logged
        posts.append(r.url.path)
        return httpx.Response(200, json={"id": 1})

    _install(monkeypatch, handler)
    baserow.append_model_calls([
        {"Run ID": "r1", "Step": 11, "Call Type": "extract", "Status": "ok"},
        {"Run ID": "r1", "Step": 13, "Call Type": "classify", "Status": "parse_error"},
    ])
    table = baserow.CONFIG["baserow"]["model_calls_table_id"]
    assert len(posts) == 2 and all(f"/table/{table}/" in p for p in posts)


def test_append_model_calls_is_idempotent_per_run(monkeypatch):
    """A re-dispatch of the same run must not duplicate its model-call log (same dedup as the field-log)."""
    posts = []

    def handler(r):
        if r.method == "GET":
            return httpx.Response(200, json={"results": [{"Run ID": "r1"}]})   # already logged this run
        posts.append(r.method)
        return httpx.Response(200, json={"id": 1})

    _install(monkeypatch, handler)
    baserow.append_model_calls([{"Run ID": "r1", "Step": 11, "Call Type": "extract", "Status": "ok"}])
    assert posts == []                                               # skipped: no duplicate rows


def test_append_model_calls_is_non_fatal_when_the_write_fails(monkeypatch):
    """The model-call debug log must NEVER fail the research run (ADR-0026): every POST fails, no raise."""
    def handler(r):
        if r.method == "GET":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(500, json={"error": "calls table down"})

    _install(monkeypatch, handler)
    baserow.append_model_calls([{"Run ID": "r1", "Step": 11, "Call Type": "extract", "Status": "ok"}])  # no raise


def test_to_row_drops_a_non_iso_funding_date_instead_of_400ing_the_date_column():
    """announced_date's "format": date is annotation-only (not asserted in validation), so a committed run
    can carry a free-form date. A Baserow date column 400s on that, so _to_row sends it only when it is a
    bare ISO date and otherwise drops it, keeping the row valid (ADR-0022)."""
    from builder import build

    base = {"decision": "Accepted", "cites": [], "company": {"name": "X", "country": "United States"}}
    assert build._to_row({**base, "round": {"announced_date": "2026-12-01"}})["Funding Round Date"] == "2026-12-01"
    assert "Funding Round Date" not in build._to_row({**base, "round": {"announced_date": "late 2026"}})
    assert "Funding Round Date" not in build._to_row({**base, "round": {"announced_date": "2026-12"}})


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


def test_projection_isolates_one_rejected_lead_but_still_projects_the_rest(monkeypatch):
    """One lead whose upsert is rejected is skipped, not fatal: the other leads still reach Baserow and the
    build does not abort (ADR-0022). A single odd row never costs the whole week's projection."""
    from builder import build

    done = []

    def fake_upsert(row):
        if row["Company"] == "Bad":
            raise RuntimeError("400 Bad Request")                 # one lead the API rejects
        done.append(row["Company"])

    monkeypatch.setattr(build.baserow, "upsert_lead", fake_upsert)
    data = {"considerations": [
        {"company": {"name": "Good1", "country": "United States"}, "decision": "Accepted", "cites": []},
        {"company": {"name": "Bad", "country": "United States"}, "decision": "Accepted", "cites": []},
        {"company": {"name": "Good2", "country": "United States"}, "decision": "Accepted", "cites": []},
    ]}
    build._project_baserow(data)                                  # does not raise
    assert done == ["Good1", "Good2"]                             # the good leads still landed


def test_projection_fails_loud_when_every_lead_is_rejected(monkeypatch):
    """If EVERY lead's upsert fails, that is a systemic break (bad mapping, auth, outage), not one odd row —
    the projection raises so it can never silently land zero leads and report success (ADR-0022)."""
    from builder import build

    monkeypatch.setattr(build.baserow, "upsert_lead",
                        lambda row: (_ for _ in ()).throw(RuntimeError("400")))
    data = {"considerations": [
        {"company": {"name": "A", "country": "United States"}, "decision": "Accepted", "cites": []},
        {"company": {"name": "B", "country": "United States"}, "decision": "Accepted", "cites": []},
    ]}
    with pytest.raises(RuntimeError, match="ALL"):
        build._project_baserow(data)
