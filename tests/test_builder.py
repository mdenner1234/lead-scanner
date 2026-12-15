"""Builder tests over a REAL temporary Kuzu graph (append-only log + name+country dedup).

No network and no committed graph: each test builds into tmp_path, so the append-only and identity
guarantees are exercised against the actual graph engine, not a mock.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import kuzu
import pytest

from builder import build


def _valid(run_id, considerations):
    """A schema-valid run-output dict (for the rebuild path, which validates every file)."""
    return {"run": {"run_id": run_id, "started_at": "2026-12-12T00:00:00+00:00", "model": "m", "config_hash": "h"},
            "queries": [], "sources": [], "considerations": considerations}


def _vcons(domain, name="Acme", decision="ReviewedOut"):
    return {"company": {"name": name, "domain": domain, "country": "United States", "org_type": "for-profit"},
            "decision": decision, "reason": "r", "evidence_state": "observed", "cites": []}


def _run(run_id, considerations=(), sources=(), queries=()):
    return {
        "run": {"run_id": run_id, "started_at": "2026-12-12T00:00:00+00:00", "model": "m",
                "config_hash": "h", "lane_set": ["ai-saas"]},
        "queries": list(queries), "sources": list(sources), "considerations": list(considerations),
    }


def _cons(domain="acme.com", name="Acme", decision="Accepted", cites=(), round=None, fit_score=None, **company):
    co = {"name": name, "domain": domain, "country": "United States", "org_type": "for-profit", **company}
    c = {"company": co, "decision": decision, "reason": "r", "evidence_state": "observed", "cites": list(cites)}
    if round is not None:
        c["round"] = round
    if fit_score is not None:
        c["fit_score"] = fit_score
    return c


def _read(graph_dir, query, params=None):
    return build._rows(kuzu.Connection(kuzu.Database(str(graph_dir))), query, params)


def test_second_run_keeps_the_first_runs_log_nodes(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons()]), g)
    build.write_graph(_run("r2", [_cons(name="Acme Inc")]), g)
    assert {row[0] for row in _read(g, "MATCH (r:Run) RETURN r.run_id")} == {"r1", "r2"}
    assert {row[0] for row in _read(g, "MATCH (x:Consideration) RETURN x.run_id")} == {"r1", "r2"}


def test_consideration_node_stores_fit_breakdown_and_industry(tmp_path):
    """The graph keeps a COMPLETE record of each consideration: fit_breakdown and industry (both projected to
    Baserow) are stored on the Consideration node, so the projection is rebuildable from the graph (ADR-0024,
    Finding 3). A write that dropped them would leave the graph less complete than Baserow."""
    g = tmp_path / "g"
    c = {**_cons(name="Applied Carbon"), "fit_breakdown": "weak UX surface", "industry": "Energy / Climate"}
    build.write_graph(_run("r1", [c]), g)
    rows = _read(g, "MATCH (x:Consideration) RETURN x.fit_breakdown, x.industry")
    assert rows == [["weak UX surface", "Energy / Climate"]]


def test_prior_log_node_is_immutable(tmp_path):
    g = tmp_path / "g"
    src = {"url": "https://acme.com/news", "fetched_at": "2026-12-12T00:00:00+00:00",
           "http_status": 200, "content_hash": "HASH_ONE", "excerpt": "first"}
    build.write_graph(_run("r1", sources=[src]), g)
    tampered = {**src, "content_hash": "HASH_TWO", "excerpt": "mutated"}
    build.write_graph(_run("r2", sources=[tampered]), g)       # same (url, fetched_at) identity
    assert {row[0] for row in _read(g, "MATCH (s:Source) RETURN s.content_hash")} == {"HASH_ONE"}


def test_duplicate_run_id_is_refused(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons()]), g)
    with pytest.raises(ValueError, match="written once"):      # a retried run cannot graft onto an old one
        build.write_graph(_run("r1", [_cons(name="different")]), g)


def test_name_variants_resolve_to_one_company_node(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons(name="Acme", domain="acme.com")]), g)
    build.write_graph(_run("r2", [_cons(name="Acme, Inc.", domain=None)]), g)   # same name, legal suffix, no domain
    companies = _read(g, "MATCH (c:Company) RETURN c.key, c.aliases")
    assert len(companies) == 1 and companies[0][0] == "acme|united states"  # keyed on normalized name + country
    assert set(companies[0][1]) == {"Acme", "Acme, Inc.", "acme.com"}   # name spellings + domain accumulate as aliases


def test_url_and_www_variants_resolve_to_one_node(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons(domain="https://www.acme.com/")]), g)
    build.write_graph(_run("r2", [_cons(domain="acme.com")]), g)
    assert [row[0] for row in _read(g, "MATCH (c:Company) RETURN c.domain")] == ["acme.com"]


def test_on_match_never_blanks_a_known_value(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons(website="https://acme.com", business_phone="+1-555-0100")]), g)
    build.write_graph(_run("r2", [_cons(website=None)]), g)            # same company (name "Acme"), later run missing those fields
    row = _read(g, "MATCH (c:Company) RETURN c.name, c.website, c.business_phone")[0]
    assert row == ["Acme", "https://acme.com", "+1-555-0100"]          # known values retained


def test_round_amount_updates_on_a_later_correction(tmp_path):
    g = tmp_path / "g"
    rnd = {"stage": "Series A", "amount_raw": "$10M", "announced_date": "2026-12-01", "evidence_url": None}
    build.write_graph(_run("r1", [_cons(round={**rnd, "amount_usd": 10_000_000})]), g)
    build.write_graph(_run("r2", [_cons(round={**rnd, "amount_usd": 12_000_000, "amount_raw": "$12M"})]), g)
    rounds = _read(g, "MATCH (x:Round) RETURN x.amount_usd, x.amount_raw")
    assert len(rounds) == 1 and rounds[0] == [12_000_000.0, "$12M"]    # one round, corrected amount


def test_two_considerations_for_one_company_in_a_run_fold_to_one_node(tmp_path):
    g = tmp_path / "g"
    # Two outlets cover one company in one run. The builder FOLDS them (ADR-0021) instead of crashing, so
    # a committed run that already contains the duplicate (the research job commits before verify) stays
    # replayable. One Company node, one Consideration node, both cites retained.
    build.write_graph(_run("r1", [_cons(name="Acme", cites=["https://a/x"]),
                                  _cons(name="Acme, Inc.", cites=["https://b/y"])]), g)
    assert [r[0] for r in _read(g, "MATCH (c:Company) RETURN c.key")] == ["acme|united states"]
    assert len(_read(g, "MATCH (x:Consideration) RETURN x.id")) == 1   # no (run, key) collision


def test_graph_links_consideration_company_round_and_investor(tmp_path):
    g = tmp_path / "g"
    src = {"url": "https://acme.com/news", "fetched_at": "2026-12-12T00:00:00+00:00",
           "http_status": 200, "content_hash": "h", "excerpt": "Acme raised $12M"}
    rnd = {"stage": "Series A", "amount_usd": 12_000_000, "amount_raw": "$12 million",
           "announced_date": "2026-12-01", "lead_investor": "Example Ventures", "participants": [],
           "evidence_url": "https://acme.com/news"}
    data = _run("r1", [_cons(cites=["https://acme.com/news"], round=rnd, fit_score=80)], sources=[src])
    build.write_graph(data, g)
    assert _read(g, "MATCH (:Consideration)-[:ABOUT]->(c:Company) RETURN c.domain")[0][0] == "acme.com"
    assert _read(g, "MATCH (:Company)-[:RAISED]->(r:Round) RETURN r.stage")[0][0] == "Series A"
    assert _read(g, "MATCH (:Round)-[:LED_BY]->(i:Investor) RETURN i.name")[0][0] == "Example Ventures"
    assert _read(g, "MATCH (:Consideration)-[:CITES]->(s:Source) RETURN s.content_hash")[0][0] == "h"


def test_consideration_without_fit_score_or_round_builds(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons(decision="ReviewedOut")]), g)
    assert _read(g, "MATCH (x:Consideration) RETURN x.decision")[0][0] == "ReviewedOut"


def test_non_numeric_amount_is_rejected_not_silently_nulled(tmp_path):
    g = tmp_path / "g"
    bad = {"stage": "Series A", "amount_usd": "lots", "amount_raw": "$x", "announced_date": "2026-12-01"}
    with pytest.raises(ValueError, match="expected a number"):
        build.write_graph(_run("r1", [_cons(round=bad)]), g)


def test_unnamed_companies_do_not_merge_or_crash(tmp_path):
    g = tmp_path / "g"
    # domain is optional now (ADR-0020). Two unidentifiable (unnamed) companies must each get a distinct
    # per-consideration key, so they neither false-merge into one node nor collide and crash the build.
    build.write_graph(_run("r1", [_cons(name="(name not found)", domain=None, decision="ReviewedOut"),
                                   _cons(name="", domain=None, decision="ReviewedOut")]), g)
    keys = sorted(r[0] for r in _read(g, "MATCH (c:Company) RETURN c.key"))
    assert len(keys) == 2 and all(k.startswith("unnamed:") for k in keys)


def test_search_nodes_are_scoped_per_run(tmp_path):
    g = tmp_path / "g"
    q = {"query_id": "Q1", "text": "ai", "lane": "ai-saas", "issued_at": "t1",
         "results": [{"url": "https://x.com", "rank": 1, "pursued": True}]}
    build.write_graph(_run("r1", queries=[q]), g)
    # same stable query_id (sha1 of lane+text) next week, but different rank/pursued
    q2 = {**q, "issued_at": "t2", "results": [{"url": "https://x.com", "rank": 9, "pursued": False}]}
    build.write_graph(_run("r2", queries=[q2]), g)
    assert len(_read(g, "MATCH (x:SearchQuery) RETURN x.id")) == 2         # one node per run, not merged
    assert sorted(r[0] for r in _read(g, "MATCH (x:SearchResult) RETURN x.rank")) == [1, 9]  # both kept


def test_round_amount_is_not_blanked_by_a_later_unknown(tmp_path):
    g = tmp_path / "g"
    build.write_graph(_run("r1", [_cons(round={"stage": "Series A", "announced_date": "2026-12-01",
                                               "amount_usd": 10_000_000, "amount_raw": "$10M"})]), g)
    build.write_graph(_run("r2", [_cons(round={"stage": "Series A", "announced_date": "2026-12-01"})]), g)
    assert _read(g, "MATCH (x:Round) RETURN x.amount_usd, x.amount_raw")[0] == [10_000_000.0, "$10M"]


def test_rebuild_is_repeatable_and_atomic(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    g = tmp_path / "g.kuzu"
    (runs / "20260101.json").write_text(json.dumps(_valid("r1", [_vcons("acme.com")])), encoding="utf-8")
    (runs / "20260108.json").write_text(json.dumps(_valid("r2", [_vcons("beta.com")])), encoding="utf-8")
    build.rebuild(runs_dir=runs, graph_dir=g, project_latest=False)
    build.rebuild(runs_dir=runs, graph_dir=g, project_latest=False)       # B1: a second rebuild must not crash
    assert {r[0] for r in _read(g, "MATCH (x:Consideration) RETURN x.run_id")} == {"r1", "r2"}

    # A poison-pill committed run (a duplicate run_id, which can never be a legitimate append) fails loud
    # and leaves the good graph intact. (Within-run same-company duplicates are NOT poison anymore — the
    # builder folds them, ADR-0021 — so the fail-loud/atomicity guarantee is tested with a run_id clash.)
    (runs / "20260115.json").write_text(
        json.dumps(_valid("r2", [_vcons("dup.com")])), encoding="utf-8")   # run_id r2 is already in history
    with pytest.raises(ValueError, match="written once"):
        build.rebuild(runs_dir=runs, graph_dir=g, project_latest=False)
    assert {r[0] for r in _read(g, "MATCH (x:Consideration) RETURN x.run_id")} == {"r1", "r2"}  # unchanged


def test_field_log_records_field_action_and_result_per_field(tmp_path):
    """The per-field population log (ADR-0025): for each accepted lead's target field, the field, the action,
    and the result — success (populated), or failure with WHY (no value, or produced-but-dropped-invalid)."""
    cons = _cons(name="Acme", decision="Accepted",
                 round={"stage": "Series A", "amount_raw": "$5M", "announced_date": "not-a-date",
                        "lead_investor": "TO VC"})
    cons["industry"] = "No Such Industry"                      # consideration-level, and not a valid option
    data = _run("20261212-000000", [cons, _cons(name="Beta", decision="ReviewedOut")])
    rows = build._to_log_rows(data)
    by = {(r["Company"], r["Field"]): r for r in rows}

    assert {r["Company"] for r in rows} == {"Acme"}            # ReviewedOut lead is not projected, so not logged
    assert by[("Acme", "Company")]["Result"] == "success" and by[("Acme", "Company")]["Detail"] == "Acme"
    assert by[("Acme", "Lead Investor / Top Funder")]["Detail"] == "TO VC"   # the value is visible for audit
    # a field the agent never produced -> failure, said plainly
    assert by[("Acme", "Website")]["Result"] == "failure"
    assert by[("Acme", "Website")]["Detail"] == "no value produced by the agent"
    # produced but dropped as invalid -> failure WITH the drop reason, never a silent empty
    assert by[("Acme", "Funding Round Date")]["Result"] == "failure"
    assert "rejected by validate ISO date" in by[("Acme", "Funding Round Date")]["Detail"]
    assert "rejected by select from Industry options" in by[("Acme", "Industry")]["Detail"]
    assert [r["Step"] for r in rows] == list(range(1, len(rows) + 1))   # 1-based monotonic index


def test_field_log_carries_the_source_step_tying_each_field_to_its_pipeline_step():
    """Each logged field carries the numbered pipeline step that PRODUCED it, so a blank field joins to the
    model-call log by Company + Run + Source Step (ADR-0026): extract=11, classify=13, run-id=4, projection=26."""
    cons = {"company": {"name": "Acme", "country": "United States", "design_gap": "High gap"},
            "decision": "Accepted", "reason": "r", "cites": ["https://a/x"]}
    rows = build._to_log_rows({"run": {"run_id": "r1", "started_at": "2026-12-14T00:00:00+00:00"},
                               "considerations": [cons]})
    step = {r["Field"]: r["Source Step"] for r in rows}
    assert step["Company"] == 11                 # produced at extract
    assert step["Design Gap Signal"] == 13       # produced at classify
    assert step["Scan ID"] == 4                  # stamped when the run opens
    assert step["Source Links"] == 26            # assembled at projection time


def test_field_log_source_steps_match_steps_the_model_seam_actually_records():
    """A field a MODEL produced must point at a step the seam records a call at, so the join reaches a real AI
    Model Call row. The verbatim gate (12) runs NO model call, so no field may use it; the verbatim-gated
    fields point at their extract call instead (judge-arch F2/F3)."""
    from agent import modelcalls

    assert {build._EXTRACT, build._CLASSIFY} <= modelcalls.MODEL_CALL_STEPS   # single-owner constants agree
    assert 12 not in build._FIELD_SOURCE_STEP.values()        # the verbatim gate is never a join target
    for f in ("Funding Amount", "Funding Evidence (Receipt)",
              "Business Phone (verified, no cell)", "Company Contact Email"):
        assert build._FIELD_SOURCE_STEP[f] == modelcalls.STEP_EXTRACT   # join hits the extract call that made it


def test_field_log_never_echoes_contact_pii_values(tmp_path):
    """The log records only whether contact PII populated, never the value — so the Scanned Leads row stays
    the single PII store and the Log is not a second one needing its own erasure path (ADR-0025 Finding 1)."""
    cons = _cons(name="Acme", decision="Accepted",
                 business_phone="+1-512-555-0100", contact_email="ceo@acme.com")
    rows = build._to_log_rows(_run("r1", [cons]))
    by = {r["Field"]: r for r in rows}
    assert by["Business Phone (verified, no cell)"]["Result"] == "success"
    assert by["Business Phone (verified, no cell)"]["Detail"] == "populated"   # value NOT echoed
    assert by["Company Contact Email"]["Detail"] == "populated"
    assert not any("555-0100" in (r["Detail"] or "") or "ceo@acme.com" in (r["Detail"] or "") for r in rows)


def test_field_log_and_projected_row_share_one_source_so_they_cannot_drift():
    """Every field the log marks success is exactly a key in the projected row — _field_specs is the one
    source for both, so the audit log can never claim a field the row did not actually write (ADR-0025)."""
    cons = _cons(name="Acme", decision="Accepted", round={"stage": "Series A", "lead_investor": "TO VC"})
    run = {"run_id": "r1", "started_at": "2026-12-12T00:00:00+00:00"}
    row = build._to_row(cons, run)
    log = build._to_log_rows({"run": run, "considerations": [cons]})
    assert {r["Field"] for r in log if r["Result"] == "success"} == set(row.keys())


def test_log_nodes_are_never_mutated():
    """Static mutation guard: no string literal that names a log node may carry a mutating clause
    (ON MATCH / DELETE / DETACH), and every log node has a create-only MERGE. Discriminating: adding
    an ON MATCH to a log-node MERGE makes this fail."""
    tree = ast.parse(Path(build.__file__).read_text(encoding="utf-8"))
    frags = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    writes = 0
    for q in frags:
        for label in build.LOG_NODES:
            if f":{label} {{" in q:
                if "MERGE (" in q and "ON CREATE" in q:
                    writes += 1
                for kw in ("ON MATCH", "DETACH", "DELETE"):
                    assert kw not in q, f"{label} log node must never be mutated ({kw}): {q!r}"
    assert writes >= len(build.LOG_NODES), "every log node must have a create-only MERGE write"
