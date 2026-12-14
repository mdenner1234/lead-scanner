# ADR-0025: A per-field population log (field attempted, action taken, result success/failure)

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0022/0024 (the Baserow projection and its real column mapping), ADR-0006 (committed run JSON
  is the append-only source of truth), ADR-0020 (name+country identity / upsert key)

> Numbering note: follows ADR-0024 on `main`.

## Context

A skeptical audit (this session) surfaced that when a lead landed in Baserow with many empty columns and a
garbled `lead_investor` ("TO VC"), there was no record of **why each field did or did not fill**. The run
JSON held the final values and the sources, but not a per-field account of what was attempted and whether it
succeeded. The operator's directive, refined across two messages, is precise:

> "we need a log permanently logging each and every step … the field being attempted to be populated should
> be logged, the action taken, the result whether success or failure."

So the unit of the log is the **field**: for every target column of every projected lead, record the field,
the action taken to populate it, and the result (success or failure, with the reason on failure).

## Decision

1. **One shared source for the row and the log: `_field_specs(consideration, run)`** (builder/build.py). It
   returns one tuple per target Baserow column — `(field_name, action, raw_value, final_value)` — where
   `action` names the mapping/validation (e.g. "select from Industry options", "validate ISO date",
   "map round.lead_investor") and `final_value` is what the column gets. **Both** `_to_row` (the projected
   row) and the log derive from this one list, so the audit log can never claim a field the row did not
   actually write.

2. **The per-field log, projected to the Baserow Log table (1384979).** For each accepted lead, one Log row
   per field: `Run ID`, `Step` (a 1-based index across the run), `Timestamp`, `Company`, `Field`, `Action`,
   `Result` (single-select `success`/`failure`), `Detail`. The result is:
   - **success** when the field populated — `Detail` is the value (so "why is Lead Investor 'TO VC'" is
     answerable at a glance);
   - **failure / "no value produced by the agent"** when the agent never produced a value (this is the
     "why did it skip so much" answer);
   - **failure / "<raw> rejected by <action>"** when the agent produced a value the mapping dropped as
     invalid (an off-list Industry option, a non-ISO date) — a visible drop, never a silent empty.

   `failure` means **not populated**, which includes an optional field the agent legitimately had no value
   for. The `Detail` distinguishes the two cases ("no value produced by the agent" vs "rejected by …"), so a
   real drop is never hidden among empty optionals — read `Detail`, not just the success/failure count. The
   **values of the two contact-PII fields** (`Business Phone`, `Company Contact Email`) are **never echoed**
   into the log — it records only whether they populated — so the Scanned Leads row stays the single store of
   that PII and the Log is **not** a second PII store that would need its own erasure path (judge-arch
   Finding 1).

3. **The log is a deterministic VIEW of the committed run JSON, not new stored data.** It is regenerated from
   the committed considerations at projection time, so **nothing new is written to git**. The write is
   append-only, **idempotent per run** (skips if the run is already logged; the dedup self-verifies the
   returned row's `Run ID` client-side, so a mis-applied filter degrades to append, never to skipping every
   later run — see Verification), and **non-fatal** (a log-write failure is reported to stderr and never reds
   the build; the run JSON remains the source of truth).

## Why a field-level projection log, not a run-time step log (the key decision)

An earlier draft of this ADR logged **every model call with its full prompt and output** at run time, into
the committed run JSON. A fresh-context review (judge-arch, this session) found that this writes the **full
fetched third-party page text** (the extract/classify prompt embeds `page_text`) and extracted
`contact_email`/`business_phone` into **permanent git history**, where right-to-erasure (GDPR/CCPA) is
effectively impossible — colliding with Catalog's standing external-erasure concern. The field-level log
**resolves that by construction**: it records field names, actions, and outcomes (plus values that already
live in the Scanned Leads row), and **no raw page text or model prompt is stored anywhere**. It is also a
closer match to what the operator asked for: an account of field population, not a transcript of model I/O.

## The four questions

- **Boundary placement.** The log lives in the projection layer (builder/build.py), the one place that
  populates Baserow fields; `_field_specs` is the single mapping source. No layer re-implements it, and
  run.py / the model seam stay free of logging concerns.
- **Data ownership.** The committed run JSON owns the facts; the Scanned Leads row and the Log are both
  **derived views**, and they derive from the *same* `_field_specs`, so they cannot disagree. The log never
  writes back to the leads table or the graph, and it does not duplicate the contact-PII *values* (it logs
  only whether those fields populated), so the Scanned Leads row remains their single store.
- **Dependency direction.** build → baserow (transport) only; baserow does not import build, and the log
  collector holds no run/HTTP state. No cycle.
- **Error handling.** The Baserow write **recovers and reports** (non-fatal, per-row isolation); the dedup
  **degrades safe** (append rather than silently skip). Nothing is swallowed into a wrong result — a failed
  field is logged *as* a failure with its reason, which is the point.

## Alternatives considered

- **Run-time step log of every model prompt + output** (the earlier draft). Rejected: PII and third-party
  page text in permanent git history (above), and more than the field-level audit requested.
- **Log straight to Baserow from run.py.** Rejected: run.py deliberately does not write to Baserow
  (CI-headless; the projection seam owns Baserow writes — ADR-0022).
- **Store the field-log in the run JSON too.** Rejected as redundant: the log is a pure deterministic
  function of the committed considerations, so it is regenerable and does not need to be persisted in git.

## Consequences

- Positive: every field of every projected lead now has a `field / action / result` record; "why is this
  empty" and "why is Lead Investor 'TO VC'" are answerable from the Log; no new PII or page text enters git.
  `proven` (tests): the log records success / "no value produced" / "produced-but-dropped-invalid" per field;
  the row and log share one source and cannot drift; the Baserow write is non-fatal and the dedup self-checks.
- Negative / limits:
  - **The log mirrors the projection set (accepted leads only).** A reviewed-out lead's fields are not logged;
    its decision and reason are in the committed run JSON. `documented`.
  - **Build-time derived.** A manual `rebuild()` regenerates the log; idempotency-per-run prevents duplicate
    rows. The Baserow Log is best-effort; the run JSON is authoritative if the two ever differ. `documented`.
  - **A partial log write is not self-healing.** Per-row isolation means a mid-batch failure can leave a run
    partly logged; because dedup keys on the run existing *at all*, a later rebuild skips it, so the gap is
    not backfilled. Tolerable because the run JSON is authoritative and regenerable; noted, not repaired.
    `documented`.
  - **Four columns created earlier (Lane, URL, Model, Status) are now unused** on the Log table (no
    delete-field tool was available); they stay empty and harmless. `documented`.
  - `not-assessed` until a live build writes the field-log to table 1384979 — the next weekly build is the
    measurement.

## Verification

- `tests/test_builder.py`: `test_field_log_records_field_action_and_result_per_field` (success,
  "no value produced", and produced-but-dropped-invalid with its reason; ReviewedOut excluded; Step is a
  1-based monotonic index), `test_field_log_and_projected_row_share_one_source_so_they_cannot_drift`, and
  `test_field_log_never_echoes_contact_pii_values`.
- `tests/test_baserow.py`: `test_log_dedup_rejects_a_row_whose_run_id_does_not_match` /
  `_accepts_a_matching_run_id` (the self-verifying dedup), `test_append_log_rows_is_non_fatal_when_the_write_fails`,
  and `test_project_log_sends_per_field_rows`.
- Full suite + ruff: recorded in the commit (144 passed).
- `not-assessed`: a live weekly build populating the Baserow Log (table 1384979) — the next run upgrades this.
