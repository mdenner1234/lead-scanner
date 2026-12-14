# ADR-0022: The Baserow projection maps the table's real schema, and tolerates one rejected lead

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0006 (the Baserow projection is derived from the graph), ADR-0020 (Company name is the
  upsert key), ADR-0021 (the projection reads the same folded list the graph is built from), ADR-0005/0019
  (the fail-closed, robust-to-external-failure posture)

> Numbering note: follows ADR-0021 on `main`. ADR-0008–0017 remain reserved by the in-flight
> `feat/verifier-append-only` branch.

## Context

After ADR-0021 shipped, the re-triggered weekly run (GitHub Actions, run 49366841322, 2026-12-14) reached
**research = success, verify = success** for the first time — the data-quality work was done. The **build**
job then failed, live, on its first real exercise (every prior run had `verify` red, so `build` was
skipped and the projection code had never actually run against the table). `observed` (run log):

```
RuntimeError: Baserow upsert failed for Company='Applied Carbon':
  Client error '400 Bad Request' for url '.../api/database/rows/table/1376362/?user_field_names=true'
```

Root cause (`observed`, via `get_table_schema` on table 1376362 "Scanned Leads"): `_to_row` was written
against an **assumed** schema that does not match the real table. Almost every field name it sent is not a
column in the table — it sent `Stage` (the column is `Funding Stage`), `Amount (USD)` / `Amount (raw)` (no
such columns; the amount column is the text `Funding Amount`), `HQ State` (the column is `State (US — HQ)`),
`Lead Investor` (`Lead Investor / Top Funder`), `Design Gap` (`Design Gap Signal`), `UX Intensity`
(`Product UX Intensity`), `Business Phone` (`Business Phone (verified, no cell)`), `Contact Email`
(`Company Contact Email`), `Evidence URL`, `Reason`, `Announced` — none exist. It also sent
`"Org Type": "for-profit"` to a single-select whose only options are `For-profit` / `Nonprofit` (a value a
single-select rejects with 400), and it wrote `Fit Score`, which is a **formula** column Baserow computes
and refuses to accept on write. The mapping had never been checked against the live table.

The operator's standing directive — make it "structurally impossible to break or fail or error" — reads
here, as in ADR-0019/0021, as two concrete properties: **the projection must not red the build on one odd
lead, and a lead that genuinely cannot be mapped must be visible, never silently dropped while the build
reports success.**

## Decision

1. **`_to_row` maps to the table's ACTUAL field names and single-select option text** (verified against
   `get_table_schema` for table 1376362). Company → `Company`, decision → `Status` (`Accepted` /
   `Reviewed Out`), stage → `Funding Stage`, verbatim amount → `Funding Amount`, announced date →
   `Funding Round Date`, lead investor → `Lead Investor / Top Funder`, the receipt sentence →
   `Funding Evidence (Receipt)`, evidence state → `Evidence State`, cited URLs (newline-joined) →
   `Source Links`, the three design signals → `Design Gap Signal` / `Product UX Intensity` /
   `Company Scale`, phone/email → `Business Phone (verified, no cell)` / `Company Contact Email`.

2. **Two single-selects whose stored text differs from our schema's enum are mapped explicitly.** Our
   schema emits `org_type: "for-profit"`; the option is `For-profit` (`_ORG_TYPE_TO_SELECT`). Our decision
   is `ReviewedOut`; the option is `Reviewed Out` (`_DECISION_TO_STATUS`). Every other single-select
   (Country, Funding Stage, Evidence State, Design Gap Signal, Product UX Intensity, Company Scale) already
   uses the exact option text our schema enums produce, so it maps straight through.

3. **Formula columns are never written.** `Unique ID`, `Fit Score`, `Fit Score %`, and `Fit Score
   Calculation` are Baserow formulas — the projection must not send them (a write to a formula column is a
   400). `Fit Score` in particular is computed by the table from Funding Stage, recency, and the design
   signals, so sending our own number would both 400 and duplicate an owned derivation.

4. **HQ state is deliberately not projected.** The table's `State (US — HQ)` is a 50-option single-select;
   the model's free-form state value would 400 whenever it did not match an option exactly. Rather than ship
   a value that can break the row, it is dropped. (A future change can normalize to the option set.)

4b. **A non-ISO funding date is dropped, not sent (type-strict column guard).** `announced_date` carries
   `"format": "date"` in the schema, but validation is built as `Draft202012Validator(SCHEMA)` with **no
   format_checker** (`verify.py`, `build.py`), so `format` is annotation-only and a committed run can hold a
   free-form date (`"late 2026"`). A Baserow date column 400s on that. `_to_row` sends `Funding Round Date`
   only when the value is a bare ISO date (`_iso_date_or_none`); otherwise it drops it (the date still lives
   in the graph and in `Funding Evidence (Receipt)`). This closes the last type-strict 400 vector I could
   identify by inspection. `observed`: the current accepted lead has `announced_date: null` (dropped), so the
   date column is not the live failure — this guard is for the latent case a future non-ISO date would hit.

5. **The projection is resilient per row, and fails loud only on a systemic break.** `_project_baserow`
   upserts each Accepted lead in its own `try`; a `RuntimeError` from one lead (a 4xx/5xx on a single
   value) is logged to stderr and skipped, so one odd lead never aborts the projection of the rest. A
   config failure (`BASEROW_API_TOKEN` missing → `KeyError`) or an empty key (`ValueError`) still
   propagates. If **every** Accepted lead fails, that is systemic (bad mapping, auth, outage), so the whole
   projection raises — it can never silently land zero leads and report success.

## Why this is the right boundary (the four questions)

- **Boundary placement.** The field mapping lives in one place (`_to_row`), the per-row resilience in one
  place (`_project_baserow`); `baserow.upsert_lead` still owns the HTTP. No layer re-implements the row shape.
- **Data ownership.** `Fit Score` and the other formula columns are **owned by the table** (Baserow computes
  them); the projection reads nothing back and writes none of them, so there is no second writer of a
  derived value. The Company-name upsert key (ADR-0020) is unchanged.
- **Dependency direction.** `_to_row` depends only on the consideration dict and `_norm_domain`; it does not
  reach into Baserow internals. The projection calls `baserow.upsert_lead` (the module's front door), never
  the HTTP client directly.
- **Error handling.** A single rejected lead is **reported** (stderr) and the projection **recovers** to
  finish the rest; a total failure **fails loud** (raise). No `catch` swallows a failure into a silent
  no-op: the all-failed case raises, and a config error is never caught.

## Alternatives considered

- **Fetch the table schema at build time and map dynamically.** Rejected for now: it couples every build to
  a schema read and adds a failure mode (schema fetch down → no projection). The field names are stable; a
  discriminating test (below) pins the mapping, and a schema change that breaks it fails that test. If the
  table churns often, revisit.
- **Make every per-row failure fatal (the old behavior).** Rejected: one bot-rejected or oddly-valued lead
  would lose the whole week's projection — the exact brittle-on-a-benign-edge failure ADR-0019/0021 remove.
- **Swallow all projection failures and always exit 0.** Rejected: that hides a systemic break (wrong token,
  renamed table, outage) and would report success while landing nothing. The all-failed raise is the floor.
- **Project HQ state anyway.** Rejected: an unmatched option 400s the row; dropping it keeps the lead landing
  and loses one non-critical attribute, which is the right trade until the value is normalized.

## Consequences

- Positive: the live `build` 400 is fixed at the mapping root; the real accepted lead (Applied Carbon) now
  maps to 13 valid fields (`observed`, offline validation against the live schema); one odd lead can no
  longer red the build, while a systemic break still fails loud.
- Negative / limits:
  - **The mapping is pinned by a test, not by a live schema read** — if an operator renames a column or
    changes a single-select's options in Baserow, the next build's affected rows will 400 (and, if all of
    them, fail loud). `documented` trade-off; the discriminating test catches a mapping/enum drift in CI,
    not a table edit made in Baserow.
  - **HQ state is not projected.** `documented`; a known, intentional gap.
  - **Per-row skip logs to stderr only.** A skipped lead is visible in the build log but is not itself
    surfaced as a tracked artifact. `not-assessed`: whether a skipped-lead count should also be recorded in
    the graph; unobserved demand so far.

## Verification

- `tests/test_baserow.py` (offline, discriminating):
  - `test_to_row_uses_the_real_table_field_names_and_option_values` — a for-profit Series A lead maps to
    `Org Type == "For-profit"`, `Funding Stage` (not `Stage`), `Lead Investor / Top Funder`, newline-joined
    `Source Links`, and asserts `Fit Score` / `Evidence URL` / `Amount (USD)` are **absent** (the exact
    400 triggers). This test fails against the old mapping.
  - `test_projection_isolates_one_rejected_lead_but_still_projects_the_rest` — one lead raises, the other
    two still upsert, no abort.
  - `test_projection_fails_loud_when_every_lead_is_rejected` — all fail → `RuntimeError` (match "ALL").
- Offline schema validation (`observed`, 2026-12-14): a script built the writable-field and single-select
  option sets from `get_table_schema(1376362)` and ran `_to_row` over the real latest run's accepted lead →
  "ALL ROWS VALID against the live schema", 13 fields, every name a real column and every select value a
  real option.
- Full suite: `python -m pytest -q` → all passed (`observed`, 2026-12-14). `ruff check .` clean.
- `proven` upgrade path: a committed CI test pins the field names and option values; a mapping or enum
  regression fails it. `not-assessed` until the next live run reaches **build = success** with leads
  upserted to the Baserow table — that run is the measurement that upgrades this ADR's central claim.
