# ADR-0024: The projection maps every field the agent produces, with option-guarded wide selects

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0022 (the real-schema projection), ADR-0006/0020 (graph source of truth, Company-name key)
- Supersedes: ADR-0022 §4 (which dropped HQ state entirely) — HQ state is now projected, option-guarded.

> Numbering note: follows ADR-0023 on `main`.

## Context

After ADR-0022 the projection landed, but the operator observed (live, Baserow row 114) that it filled only
**13 of ~58** table columns. Two distinct causes, `observed`:

1. **My mapping skipped fields the agent already produces.** The run carried `company.hq_state = "Texas"`
   (a valid "State (US — HQ)" option), `consideration.industry`, `consideration.reason`, and
   `consideration.fit_breakdown`, and the run itself carries `run_id` and `started_at` — none were projected.
   (`industry` is a property of the *consideration*, not of the sealed `company` object — an early draft
   read it from `company` and would have silently never filled the column; caught in review, fixed.)
   ADR-0022 §4 deliberately dropped HQ state to avoid a 400 on an off-list value, which also dropped the
   common case where it *does* match.
2. **~38 columns the agent cannot produce at all** (hiring summaries, role counts, decision-makers, LinkedIn,
   job openings, why-now, suggested approach, salary). The output schema has no field for them. That is an
   agent-scope gap, out of scope for this ADR (it is the separate "agent rigor" program).

This ADR closes cause 1.

## Decision

1. **Project every field the agent already produces that has a column:** `started_at` → `Week Of` (the
   run's date, so leads sort by week), `run_id` → `Scan ID` (ties each lead to its run and its step-log),
   `hq_state` → `State (US — HQ)`, `industry` → `Industry`, `reason` → `Notes` (the accept/review
   rationale), `fit_breakdown` → `Limitations / Not Verified` (the agent's fit caveats). `_to_row` now takes
   the `run` dict for the run-level fields. This widens the row from 13 to up to ~20 columns.

2. **Wide, model-filled single-selects are option-guarded (`_select_or_none`).** `State (US — HQ)` (51
   options) and `Industry` (24 options) are projected **only** when the value is in the known option set;
   otherwise the value is dropped (it stays in the graph), never sent. This keeps ADR-0022's "a single odd
   value never 400s the row" guarantee while still projecting the common, matching case — strictly better
   than ADR-0022 §4's blanket drop. The option sets mirror the live table (`get_table_schema`, table
   1376362, 2026-12-14).

3. **The run's own `fit_score` is still not written.** Baserow owns the `Fit Score` formula (a 0–13 scale
   computed from stage/recency/design signals); the run's `fit_score` is a different 0–100 scale. Writing it
   would be a second writer of a derived value (ADR-0006) and the two scales disagree (`observed`: run 70 vs
   table 4/13). The agent's fit *reasoning* (`fit_breakdown`) is preserved in `Limitations` instead, so the
   operator sees the rationale next to the table's own score. Aligning the two rubrics is a separate decision
   (which rubric is canonical), not made here.

## Why this is the right boundary (the four questions)

- **Boundary placement.** All mapping stays in `_to_row`; the option-guard is one shared helper. No new layer.
- **Data ownership.** The `Fit Score` formula stays owned by the table (not written). Everything projected is
  a fact the committed run JSON owns (the primary append-only source of truth); the projection only reads it.
  `fit_breakdown` and `industry` are now also stored on the graph's Consideration node (DDL + `_write_run`
  updated), so the graph stays a complete record and the "Baserow is rebuildable from the graph" invariant
  holds — not just from the run JSON.
- **Dependency direction.** `_to_row` still depends only on the consideration + run dicts and local helpers;
  no transport, no Baserow internals. The option sets are local constants, not a live read (ADR-0022's
  rejected-alternative reasoning still holds).
- **Error handling.** An off-list select value is dropped (recover) with the fact retained in the graph; a
  genuinely broken row is still isolated/failed-loud by `_project_baserow` (ADR-0022). Nothing is swallowed.

## Alternatives considered

- **Keep dropping HQ state (ADR-0022 §4).** Rejected: it loses the common matching case; the option guard is
  strictly safer-and-richer.
- **Fetch the live option sets at build time to validate selects.** Rejected for now (same as ADR-0022):
  couples build to a schema read. The local sets degrade safely (drop, not 400) if the table adds an option;
  a test pins them. Revisit if the taxonomy churns.
- **Shoe-horn `reason`/`fit_breakdown` into the outreach columns (`Why Now`, `Suggested Approach`).**
  Rejected: those columns mean richer researched content the agent does not yet produce; filling them with the
  decision rationale would misrepresent them. `Notes` / `Limitations` are the honest homes.

## Consequences

- Positive: the row widens 13 → ~20 columns; HQ state, industry, week, scan id, and the agent's rationale now
  project; `observed` live — Baserow row 114 accepted `State=Texas`, `Week Of`, `Scan ID`, `Notes`,
  `Limitations` via the connector.
- Negative / limits:
  - **~38 columns remain blank** because the agent does not produce them. `documented`; the agent-rigor
    program (investor entity-resolution, hiring/roles/decision-maker research) is where those get filled.
  - **Option sets are pinned in code**, so a Baserow-side option addition is dropped until the set is updated
    (safe, not a 400). `documented`.
  - The two fit-score rubrics still differ; only the rationale is reconciled, not the number. `documented`.

## Verification

- `tests/test_baserow.py::test_to_row_maps_run_context_state_industry_and_rationale` (discriminating): run
  date/id, state, industry, notes, limitations all map; an off-list state/industry is dropped; the run's
  `fit_score` is not written.
- `observed` (live, 2026-12-14): Baserow row 114 updated with `State (US — HQ)=Texas` (option id 9727959),
  `Week Of=2026-12-14`, `Scan ID`, `Notes`, `Limitations` — all accepted.
- Full suite + ruff: recorded in the commit.
