# ADR-0021: One consideration per company per run, and a refused fetch is not an incompleteness

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0020 (name+country identity — this resolves the same-company-twice case ADR-0020
  predicted), ADR-0006/0007 (the append-only graph and its verifier), ADR-0005/0019 (the fail-closed,
  robust-to-external-failure posture)

> Numbering note: follows ADR-0020 on `main`. ADR-0008–0017 remain reserved by the in-flight
> `feat/verifier-append-only` branch.

## Context

After the name+country identity change (ADR-0020) shipped, the re-triggered weekly run (GitHub Actions,
run 49355095603, 2026-12-14) dropped from **20 verify violations to 2** — the identity/scope/receipt
noise was gone — but two *different*, genuine violations remained and still failed the build (research
success, verify failure, build skipped). `observed` (run log):

```
FAIL  completeness: pursued result has no Source:
      https://www.wsj.com/cio-journal/cyber-startup-method-raises-140-million-...
FAIL  append-only: history not replayable into a graph:
      two considerations for one company in a single run: common good cyber fund|unknown
2 violation(s)
```

Both are cases where the pipeline fails on a **benign** condition, not on a data-integrity problem:

1. **Pursued-but-refused fetch.** The model triaged a WSJ result worth opening, so the run marked it
   `pursued: true`. The fetch then hit WSJ's robots policy and `fetch.get` raised `FetchRefused`, so
   `_consider` returned with **no Source recorded**. `check_completeness` enforces "every pursued result
   has a Source" and flagged it. But there is nothing wrong with the lead pipeline here — a site refused
   an automated fetch. Failing the whole weekly build on one bot-hostile outlet is the same flaky-failure
   class ADR-0020 §5 fixed for the receipt re-fetch.
2. **Same company considered twice in one run.** Two different search results covered the same funding
   event for "Common Good Cyber Fund". Both produced a consideration, and under name+country keying both
   resolved to one key `common good cyber fund|unknown`. The append-only graph's Consideration id is one
   per `(run, company key)` (ADR-0006), so the builder's replay raised "two considerations for one
   company", and the verifier reported it as "history not replayable". **ADR-0020 explicitly predicted
   this** ("if two articles about one company both pass triage in a future run, that run fails loud and
   needs a run-level dedup"). It has now happened, so the deferred dedup is owed.

The operator's directive, restated: make it "structurally impossible to break or fail or error." As in
ADR-0019, the literal reading is unachievable (external sites, the model, and the network can always
fail). The achievable and intended property is precise and stronger than "never errors": **a benign edge
— a site that blocks a fetch, the same company covered by two outlets — must never crash the run or red
the build; a genuine data-integrity problem still fails loud and closed; and a wrong or double-counted
lead never ships.** These two fixes close the two benign edges the live run exposed.

## Decision

1. **One owner for the fold rule, called by BOTH the producer and the builder
   (`agent/considerations.py: fold()`).** Folding considerations that share a `company_key` (name +
   country) keeps the **stronger outcome** (Accepted > ReviewedOut, then higher `fit_score`, then
   first-seen) and **unions the cited URLs** so every source stays linked to the surviving record.
   **Unnamed companies (empty key) are never folded** — they are not known to be the same company, so each
   keeps its own record. The fold is deterministic and order-preserving, so a committed run always folds
   to the same graph (the append-only replay stays stable). One function, shared, so the producer and the
   builder can never disagree about what "the same company" folds to.

2. **The builder folds within-run duplicates during replay — this is the real guarantee, not just a
   cosmetic producer cleanup.** The weekly research job commits its run JSON **even when the downstream
   verify fails** (`observed`: run 49355095603 / commit b3644d7 landed a run whose verify was red, and it
   contains "Aevius" twice). The append-only verifier replays **every** committed run through
   `builder.write_graph` (`verify.py` `check_append_only_runs`), and `rebuild` replays the whole history —
   so a builder that *raised* on a within-run duplicate would brick **every future verify and rebuild** on
   history that is already committed and cannot be rewritten (append-only). Folding in `_write_run` (before
   the write loop) keeps any committed run replayable. The producer also folds, so new committed JSON is
   clean; the builder fold is what protects history that is already there. (`proven` on the real landmine:
   replaying b3644d7 now yields one "aevius|unknown" node instead of raising.)

3. **The builder's `(run, key)` collision raise is kept as a POST-FOLD invariant.** After the fold there
   are no named duplicates, so the raise can only fire on a fold regression (or a hand-crafted graph write
   that bypasses the fold) — it is a cheap guard that the fold held, not the primary duplicate handler.
   The builder still fails loud on genuine corruption it cannot resolve: a duplicate `run_id` ("written
   once") and a non-numeric round amount ("expected a number").

3. **Record WHY a pursued fetch produced no Source (`fetch_skipped`).** When `_consider`'s fetch is
   refused, it now returns the refusal **kind** (`robots` / `ssrf` / `scheme` / `too-large` / …, from
   `FetchRefused.reason`), and `run()` records it on the pursued search result as `fetch_skipped`. The
   completeness invariant becomes: **a pursued result has a Source OR a recorded `fetch_skipped` reason.**
   A pursued result with *neither* is still a real gap and still fails. (`schema`: `fetch_skipped` added to
   the query-result object, which is `additionalProperties: false`.)

4. **`check_completeness` tolerates a recorded refusal, not a blank one.** A pursued result with a
   non-empty `fetch_skipped` is no longer a violation; a blank/whitespace `fetch_skipped` does not excuse
   it (a non-reason must not launder a missing Source).

## Why this is the right boundary (the four questions)

- **Boundary placement.** The fold rule has one owner (`agent/considerations.py`), called by the producer
  (`run.py`, to keep committed JSON clean) and the builder (`build.py`, to keep committed history
  replayable). Completeness logic stays in the verifier. No layer re-implements the rule.
- **Data ownership.** One consideration per company per run is enforced by a single shared `fold()`, so the
  producer and the builder cannot disagree; the graph's one-node-per-company invariant is unchanged. The
  refusal reason is owned by the fetch layer (`FetchRefused.reason`) and recorded verbatim, not re-derived.
- **Dependency direction.** `agent/considerations.py` depends only on `identity.company_key`; `run.py` and
  `build.py` depend on it; it imports neither of them, so there is no cycle and no new dependency on HTTP,
  the graph, or the verifier. `_consider` surfaces the fetch layer's own reason.
- **Error handling.** A refused fetch is now **reported** (recorded on the result) instead of silently
  producing an unexplained gap; the dedup **recovers** from a benign double-coverage instead of letting it
  crash the build. Neither swallows a real failure: an unexplained missing Source and a genuine
  non-replayable history both still fail.

## Alternatives considered

- **Loosen `check_completeness` to ignore any pursued result with no Source.** Rejected: that hides a real
  bug (a result pursued, fetched, and silently dropped with no reason). Requiring a *recorded* reason keeps
  the gate honest — the refusal must be explained, not merely absent.
- **Don't mark a refused result as pursued.** Rejected: triage genuinely did pursue it (the decision to
  open it was made before the fetch); rewriting history to "not pursued" would misreport what the run did.
  Recording the fetch outcome is the truthful model.
- **Keep every consideration and make the Consideration id unique per (run, key, url).** Rejected: that
  would persist two Consideration log nodes for one company in one run — a double-count in the log and the
  projection, the very thing the one-per-company invariant exists to prevent. Folding to the stronger
  single record is the correct domain behavior (one company, one decision per week).
- **Fold unnamed companies too (by some fallback).** Rejected: two unnamed companies are not known to be
  the same; folding them would be a silent wrong merge, the mistake ADR-0020 refuses.

## Consequences

- Positive: the two remaining live violations are fixed at the root; a bot-blocked outlet or a company
  covered by two outlets no longer reds the weekly build; because the builder folds too, a run already
  committed with a duplicate (b3644d7) stays replayable, so the append-only verify and `rebuild` recover
  instead of being bricked by history that cannot be rewritten; the builder still fails loud on genuine
  corruption (duplicate run_id, non-numeric amount).
- Negative / limits:
  - **Dedup keeps one decision per company per run.** If two outlets genuinely disagreed (one says Seed,
    one says Series A), the stronger-outcome rule keeps the Accepted/higher-fit one and unions the cites;
    the discarded decision's *reasoning* is not separately retained (its Source and cite are). `documented`
    trade-off — one lead per company per week is the intended granularity.
  - **`fetch_skipped` records that a pursued page could not be read**, so that evidence is genuinely
    absent from this run (by the site's choice). The lead only ships if a *different*, fetchable source
    carries the receipt (the write-time gate, ADR-0005, still applies). A paywalled-only funding story
    therefore does not become a lead — correct, not a regression.
  - A company whose normalized name collides with a *different* company's in one run would be folded
    (the ADR-0020 conservative-key trade). `not-assessed`: real-world collision rate; unobserved so far.

## Verification

- `tests/test_model.py` (offline): `_dedup_considerations` folds two considerations for one company and
  unions their cites; keeps the Accepted outcome over ReviewedOut; never folds two unnamed companies;
  keeps two genuinely different companies. `_consider` returns the `FetchRefused.reason` on a blocked
  fetch and records no Source/consideration. Discriminating — each asserts the specific behavior.
- `tests/test_verifier.py` (offline): a pursued result with a recorded `fetch_skipped` is not a
  completeness violation; a blank `fetch_skipped` is still caught; a pursued result with no Source and no
  reason is still caught.
- Full suite: `python -m pytest -q` → **131 passed** (`observed`, 2026-12-14). `ruff check .` clean.
- `not-assessed` until the next re-triggered live run reaches **verify = success** and **build = success**
  with leads upserted to Baserow. That run is the measurement that upgrades this.
