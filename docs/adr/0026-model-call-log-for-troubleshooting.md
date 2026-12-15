# ADR-0026: A run-time model-call log (request + raw response), Baserow-only, for troubleshooting blank/failed AI output

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator (explicit decision, this session)
- Refines / amends: ADR-0025 (per-field population log), ADR-0022 (projection seam owns Baserow writes),
  ADR-0019 (model seam), ADR-0006 (committed run JSON is the append-only source of truth)

> Numbering note: follows ADR-0025 on `main`.

## Context

The per-field log (ADR-0025) answers "did field X populate, and if not, was it never produced or produced
and dropped?" — but only for **accepted** leads, and only down to `no value produced by the agent`. It does
**not** show *what the model actually returned*. The operator's use case is explicit:

> "we need to be able to meet the use case of evaluating the ai output and troubleshooting errors or failures
> or blank responses from the agent."

To meet that, you need the **actual model request and raw response** for each call — not a field-level
summary. When a field is blank you must be able to see whether the model returned null, returned a value the
verbatim/enum gate then dropped, or the call failed outright (HTTP / parse). The per-field log cannot show
this, and it skips reviewed-out companies entirely — which is exactly where "why did this produce nothing"
questions live.

## The storage decision (the crux)

Raw model I/O embeds the **full fetched third-party page text** (the extract/classify prompt) and any
extracted contact email/phone. ADR-0025 rejected logging this **into the committed run JSON** because it would
put page text + PII into **permanent git history**, where right-to-erasure is effectively impossible. That
reasoning still holds. So this log is **Baserow-only**:

- The operator was given the trade-off and chose **"Baserow only"**: capture at run time, write to a Baserow
  table, and **never** serialize into the committed run JSON. Baserow rows are **deletable**, so erasure stays
  possible — the compliance surface moves out of immutable git into a prunable store. This is the deliberate,
  recorded reversal of ADR-0025's "no run-time model-I/O log": the objection was *git permanence*, not the
  log itself, and Baserow-only removes the permanence.

## Decision

1. **Capture at the single model seam.** `openrouter._chat` is the one chokepoint for every model call
   (preflight, triage, extract, classify). It takes an optional `log` (a `ModelCallLog`), `call_type`, `step`,
   and `context`, and records one entry per call: the request (system+user messages, capped), the raw response
   string (even when unparseable), a `status` (`ok` / `empty` / `parse_error` / `http_error` /
   `transport_error`), and the error detail. It records on success **and** on every failure path, then
   re-raises — so a failed call is logged, not lost. The seam gains **no Baserow dependency**: it only appends
   dicts to the passed-in log.

2. **`agent/modelcalls.py` — `ModelCallLog`.** An in-process collector (a list of call dicts) with
   `record(...)`, `mark()`, and `tag_since(start, **fields)`. It is **never** serialized into the run JSON
   (not part of `RunOutput.as_dict()`). `run.py` creates one, threads it through `preflight` / `_triage` /
   `_consider`, and — because the company name is only known *after* extraction — uses
   `mark()`/`tag_since()` to back-fill the resolved company onto that page's entries. The model seam stays
   ignorant of company identity; run.py owns the correlation.

3. **Flush from the composition root only.** `run()` stays pure (writes nothing to Baserow, so its unit tests
   remain offline). Only `agent/run.py`'s `__main__` block — the research-job entry point, `python -m
   agent.run`, which already has `BASEROW_API_TOKEN`/`BASEROW_URL` in its env (weekly.yml) — flushes the log
   via `baserow.append_model_calls(...)`. The flush is wrapped so it can **never** fail the run.

4. **`baserow.append_model_calls(rows)`** mirrors `append_log_rows`: append-only to the AI Model Calls table
   (`model_calls_table_id` in config), idempotent per run (skip if the run is already logged, with the same
   client-side self-verifying dedup as ADR-0025), per-row isolated, and **non-fatal** (a logging failure is
   reported to stderr and never reds the run). Request/response are **capped** (`_CALL_CAP`) to bound row size
   and exposure.

5. **Logged for every call, accepted or not, pass or fail.** Unlike the field-log, this covers reviewed-out
   companies and failed calls — the troubleshooting gap ADR-0025 left open. It is written in the research job
   (before verify), on purpose: model-call debug data is most needed exactly when a run later fails verify.

6. **Tie the field-log to the pipeline step (`Source Step`).** The per-field log (ADR-0025) gains a
   `Source Step` column: for a field a model produced, the step at which the seam actually records that call
   (**11 extract**, **13 classify**), so the join resolves to a real Model Call row. A verbatim-gated field
   (amount, evidence, phone, email) points at its **extract** call (11), not the verbatim gate — the gate runs
   no model call, and the field-log `Detail` already records "rejected by verbatim" when the gate nulled a
   value, so that distinction is not lost. Deterministic, code-only fields map to their non-model step
   (4 run-id, 18 decision, 26 projection). The step numbers come from one owner (`modelcalls.MODEL_CALL_STEPS`
   / the `_STEP_*` constants), so the seam and the field-log cannot drift (judge-arch F2/F3). The join:
   **blank field → its Source Step → the Model Call for that Company + Run + Step → the raw response that did
   or did not produce it.**

## The four questions

- **Boundary placement.** Capture lives at the model seam (the one place every call passes); correlation and
  flush live in run.py's orchestrator/composition-root; the Baserow write lives in the transport layer
  (baserow.py). No layer re-implements another's job.
- **Data ownership.** The AI Model Calls table is a **new, standalone store** of raw model I/O. It is the
  **only** store of that I/O (the run JSON deliberately holds none), so it duplicates nothing — no two
  writers, no sync. It references leads by `Run ID` + `Company` + `Step` (read-only join), never writes back
  to the leads table, the Log table, or the graph.
- **Dependency direction.** openrouter → modelcalls (plain data append), **no** openrouter→baserow edge.
  run.py's pure `run()` → no baserow; only `__main__` → baserow (composition root). No cycle.
- **Error handling.** Every failure path **records then re-raises** (so the failure is both isolated upstream
  and logged here); the flush **recovers + reports** (non-fatal); the dedup **degrades safe** (append rather
  than silently skip). Nothing is swallowed into a wrong result.

## Compliance (compliance-data-lifecycle)

- **Classification.** The AI Model Calls table is **restricted** (may contain third-party page text + contact
  PII in request/response). It is NOT in git; it lives only in Baserow.
- **Retention / deletion.** Because it is Baserow-only, erasure is possible: rows are deletable, and the table
  is **prunable** (recommend a periodic purge — e.g. keep the last N runs — as a follow-up; the run JSON, which
  holds no raw I/O, remains the permanent source of truth). This is the whole reason the operator chose
  Baserow over git. `documented` — an automated purge is not built here.
- **Minimization.** Request/response are **capped** (`_CALL_CAP`), not stored unbounded.

## Alternatives considered

- **Raw I/O into the committed run JSON, projected via build** (one clean data path). **Rejected**: page text
  + PII in permanent git history — the ADR-0025 objection. Baserow-only is chosen precisely to avoid it.
- **Raw response only (not the request).** Considered; lighter and lower-exposure, but the operator asked for
  "the request and the response … the raw input and output," and the request (the page the model read) is
  often what explains a blank. Kept both, capped.
- **A global mutable log in openrouter.** Rejected: global mutable state breaks test isolation and would be
  unsafe under any future concurrency. The log is threaded explicitly instead.
- **Put raw I/O on the existing per-field Log rows.** Rejected: wrong grain (one model call feeds ~11 fields),
  so a 20 KB page would be duplicated across every field row. A separate per-call table joins by
  Run ID + Company + Step instead.

## Consequences

- Positive: "evaluate the AI output / why is this blank / why did this fail" is answerable from Baserow for
  **every** model call, accepted or reviewed-out, pass or fail — with the actual request and raw response. No
  page text or PII enters git. The field-log's `Source Step` makes the join explicit.
- Negative / limits:
  - **A new Baserow write from the research job** (ADR-0022 said the projection seam owns Baserow writes). This
    ADR narrows that to: *leads* projection stays in build; the *model-call debug log* flushes from run's
    composition root. `documented`.
  - **Restricted data in Baserow with no automated purge yet.** Deletable and capped, but retention is manual
    until a purge job is added. `documented`.
  - **Capped request/response.** A pathological page is truncated in the log (the cap is noted in the row).
    `documented`.
  - `not-assessed` until a live run writes the AI Model Calls table — the next run is the measurement.

## Verification

- `tests/test_model.py` / `test_model_bdd.py`: `_chat` records an entry on success (status `ok`, raw response
  captured) and on each failure path (http/parse → status + error, then re-raises); no log passed ⇒ no capture
  (back-compat).
- `tests/test_run_resilience.py`: the log is threaded through a run, entries are tagged with the resolved
  company, and the model-call log is **never** in `RunOutput.as_dict()` (stays out of git).
- `tests/test_baserow.py`: `append_model_calls` is append-only, idempotent per run (self-verifying dedup), and
  non-fatal when the write fails.
- `tests/test_builder.py`: the field-log carries the correct `Source Step` per field.
- Full suite + ruff + the repo gates (arch-gate, untagged-pii, retention-basis): recorded in the commit
  (158 passed; arch-gate PASS — no architecture violations).
- A fresh-context judge-arch review raised 4 findings (0 high); all fixed in this change: F1 — capture the
  error envelope when a response has no message content (`openrouter._chat` + `modelcalls.raw_envelope`);
  F2 — verbatim-gated fields point at their extract call (11), not the gate (12), so the join resolves;
  F3 — one owner for the step numbers (`modelcalls.MODEL_CALL_STEPS` / `_STEP_*`) with a test tying them;
  F4 — a 200 with a non-JSON body is raised as a RuntimeError and captured, so callers isolate it instead of
  crashing the run. The privacy/git invariant (no raw I/O in `as_dict()`) and the seam's no-Baserow-dependency
  were reviewed `proven` clean.
- `not-assessed`: a live run populating the AI Model Calls table — the next run upgrades this.
