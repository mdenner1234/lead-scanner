# ADR-0007: Append-only verifier check by prior-vs-working-tree graph diff

- Status: Accepted
- Date: 2026-12-13
- Deciders: Catalog operator
- Refines: ADR-0001 (decision 5, the verifier enforces "append-only (no silent deletion)"),
  ADR-0006 (the graph is a derived artifact rebuilt from the committed run JSON)

## Context

ADR-0001 made the log append-only and named the verifier as the thing that enforces it: a run that
mutates or deletes a prior record must red the build. That check was a stub (`verify.py` carried a
`TODO (needs prior graph)`) until the graph layer landed. The graph layer has now landed (ADR-0006),
but ADR-0006 also decided the Kuzu graph is a **derived, rebuildable artifact** that is gitignored —
the committed source of truth is `data/runs/*.json`, replayed into the graph. So there is no committed
"prior graph" binary to diff against. We still need to enforce, per the owner story (UC #9, "Keep the
record whole"): a run that changes or deletes a prior log node fails.

Kuzu's `MERGE ... ON CREATE SET` already makes log nodes immutable *within a single build*, and the
builder refuses a duplicate `run_id`. So the only way a prior log node can actually change or vanish is
if a **prior committed run file is edited or deleted** between builds. The verifier has to catch that.

## Decision

The append-only check reconstructs two graphs and diffs their log nodes:

1. **Prior graph** — built from `data/runs/*.json` as they stood at a base git ref
   (`--append-only <BASE_REF>`), read with `git show`. git is the tamper-evident history of the
   committed source of truth, so the base ref *is* the prior committed state.
2. **New graph** — built from the working-tree `data/runs/*.json`.
3. **Diff** — every log node (Run, SearchQuery, SearchResult, Source, Consideration) in the prior
   graph must still be present in the new graph with byte-identical properties. A changed property is a
   `mutated` violation; a missing node is a `deleted` violation. Both red the build. New log nodes
   (this week's records) and entity-node changes are allowed.

Both graphs are materialized by **reusing `builder.write_graph`** rather than reimplementing graph
construction, so the verifier and the builder share one definition of the graph schema and the
append-only node set (`builder.LOG_NODES`). The physical `_id` offset is excluded from the comparison
(it differs between two separately built graphs); nodes are matched on their deterministic primary key.

Edge cases are handled fail-closed, not by crashing: no prior history passes (nothing to protect), a
wiped history reports every prior log node as a deletion, and a history that will not replay (e.g. a
prior run edited so a `run_id` now collides) is reported as a violation rather than a raw traceback.

CI wiring, two places:
- The weekly `verify` job passes `--append-only HEAD^` (with `fetch-depth: 2`) against the commit
  before the week's run, so the bot's own commit is checked.
- `ci.yml` runs `--append-only origin/<base>` (with `fetch-depth: 0`) on any **pull request that
  changes `data/runs/`**, so a human or agent that edits or deletes a prior committed run is caught at
  PR time, before it can become the baseline.

The pure `check_append_only` / `check_append_only_runs` functions take run data, not git, so they are
exercised directly by discriminating pytest tests that run on every PR.

## Alternatives considered

- **Diff committed-run file hashes instead of graphs.** Simpler, but weaker in a different way: it
  would miss a builder regression that drops a node for unchanged input, and the owner story is stated
  in terms of the graph. The graph diff catches those, but note it is NOT a strict superset of a
  file-hash check — it compares log *nodes*, not relationships, so an edge-only edit (e.g. a dropped
  `CITES` provenance edge that leaves every node byte-identical) is not caught by this check. See the
  limits below.
- **Commit the graph binary and diff it.** Rejected by ADR-0006 — the graph is derived; committing it
  would create a second source of truth that can disagree with the run JSON.
- **Only compare the newest run against the rest.** Vacuous: the builder already refuses a duplicate
  `run_id` and writes log nodes `ON CREATE` only, so a new run cannot mutate a prior node during a
  build. The real risk is an edited *prior file*, which only a cross-ref diff catches.

## Consequences

- Positive: a mutated or deleted prior record fails the build, so the append-only guarantee is enforced,
  not just asserted by construction. The check reuses the builder's schema, so the two cannot drift.
- Negative / limits:
  - The verifier now depends on `builder` (one direction only; the builder does not import the
    verifier, so there is no cycle) and on `git` being present in the checkout. The weekly job needs
    `fetch-depth: 2` for `HEAD^` to resolve.
  - It rebuilds the full history into two temp graphs each run. Fine at the current scale (a handful of
    weekly runs); if the history grows large this becomes the slow part of CI and would want a cheaper
    incremental diff. The PR-time check is guarded to run only when `data/runs/` actually changed.
  - **Log nodes only, not edges.** The check diffs the append-only log *nodes*; it does not diff their
    relationships, so a dropped or re-pointed edge between unchanged nodes is not caught. Diffing log
    rel-triples is a tracked follow-up.
  - **Cross-run dedup** (a company not re-Accepted across weeks) and **run-log count reconciliation**
    remain separate `TODO`s in `verify.py`; this ADR covers only mutation/deletion of prior log nodes.

## Verification

- `tests/test_verifier.py`: a clean second run appends with no violation; mutating a prior log node is
  caught; deleting a prior run is caught; an entity-node (Company) merge is allowed. The mutation and
  deletion tests fail if `check_append_only` is neutralized (the discriminating-test requirement, AC4).
- `features/verifier/append_only.feature` binds UC #9 "Keep the record whole" as executable Gherkin.
