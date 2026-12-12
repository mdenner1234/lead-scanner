# ADR-0006: Builder — append-only Kuzu graph (source of truth) + Baserow projection

- Status: Accepted
- Date: 2026-12-12
- Deciders: Morgan Denner

## Context

A validated run-output JSON (ADR-0001) must land in two places: a durable record that keeps the full
history and relationships across weeks, and a flat list the operator can browse. The ontology makes
the graph an **append-only log that is also the source of truth**, with the current-leads list a
**projection** over it. Companies recur week to week, so the same company must resolve to one node.

## Decision

Implement `builder/build.py` as a data mapper from the run-output dict to a Kuzu property graph, and
`agent/tools/baserow.py` as a REST gateway that projects accepted leads to a Baserow table. The graph
is the write model and source of truth; Baserow is a read projection (a CQRS split).

- **The graph is a derived artifact; runs are the source of truth.** `data/graph.kuzu` is gitignored;
  the committed truth is `data/runs/*.json`. `rebuild()` replays every committed run, in order, into a
  fresh graph, so cross-week append and dedup are real even though the binary graph is never committed.
- **Append-only by construction.** Log nodes (Run / SearchQuery / SearchResult / Source /
  Consideration) are written with `MERGE ... ON CREATE SET` and **no `ON MATCH` clause**, so a node a
  prior run created is matched and left byte-identical; Kuzu's `MERGE` cannot delete. A re-run with a
  tampered value for an existing log identity leaves the stored value unchanged (`test_prior_log_node_is_immutable`),
  and a duplicate `run_id` is refused outright, so a retried run can never graft onto an old one. A
  static guard (`test_log_node_merges_are_create_only`) fails if a log-node MERGE ever gains an `ON MATCH`.
- **Entity dedup keyed on the normalized domain.** Company is MERGEd on its domain, canonicalized
  (lowercase, no scheme / `www.` / trailing dot) so `acme.com`, `A.com` and `https://www.acme.com/`
  resolve to one node (`test_url_and_www_variants_resolve_to_one_node`); every name seen unions into
  `aliases`. On match, a blank incoming value never overwrites a known one (`test_on_match_never_blanks_a_known_value`).
  Round is an entity keyed on (domain, stage, announced_date) and updates its amount on a later
  correction; Investor on name.
- **Composite identities → a deterministic single-column key.** Kuzu node tables take one primary
  key, so SearchResult/Source/Consideration/Round use a full-sha1 `id` over their ontology identity
  tuple. A duplicate composite key within one run (two considerations for one domain) is refused, not
  silently merged.
- **Baserow upsert by Domain.** The projection keys on the Domain field (a company's identity, same as
  the graph), so a rename never creates a second row and two companies sharing a name never collide; an
  empty key fails loud. `upsert_lead` PATCHes the existing row or POSTs a new one, dropping None-valued
  fields so a re-run never blanks an operator's manual edit, and retries 429/5xx. The table id comes
  from config; the token comes from `BASEROW_API_TOKEN` in the environment, never a committed secret.
- **Verify gates the projection.** The weekly workflow runs the fail-closed verifier BEFORE the build
  job, so an Accepted lead whose receipt does not re-fetch never reaches Baserow or the graph (ADR-0001).

## Considered options

- **A relational table as the store** — rejected: the record is inherently a graph (companies,
  rounds, investors, sources, and the provenance chain), and the relationships are the point.
- **Overwrite entity + log each run** — rejected: it destroys the history the project exists to keep.
  Append-only log + entity projection keeps both the current view and the audit trail.
- **Upsert Baserow by a surrogate id** — rejected: the operator thinks in companies; keying the
  upsert on the Company field matches the ticket and keeps the projection human-legible.
- **Baserow as the source of truth** — rejected: Baserow is a convenience view; losing it must not
  lose the record, so the graph owns the truth and Baserow is rebuildable from it.

## Scope / limits (stated, not hidden)

- **Graph scope is the ticket's four entities, and the projection's fields are stored.** Company (with
  the fields the Baserow row needs: design_gap, ux_intensity, company_scale, business_phone,
  contact_email, so the projection is rebuildable FROM the graph), Round, Investor, and the full log
  chain are built. Deferred (not in this ticket's user story): Person/Industry/State nodes, and the
  Consideration-level extras fit_breakdown, revisit_trigger, founders, industry.
- **Baserow field names are asserted at the first live run.** The token is a GitHub secret, so the
  projection cannot run locally; the tests mock the REST transport and prove the upsert-by-Domain
  logic, not the exact column names. A wrong column name makes the first live POST fail loud
  (`raise_for_status`), after the graph is written but before nothing is committed (the graph is a
  rebuildable artifact), so it is recoverable, not corrupting. `_to_row` documents the mapping.
- **The projection does not retract.** Only this run's Accepted leads are upserted; a lead Accepted
  one week and ReviewedOut the next is not removed from Baserow (not in the ticket's scope). The graph
  keeps the full decision history, so a graph-derived, retracting projection is a possible later change.
- **The append-only VERIFIER check is a separate increment.** The builder is append-only by
  construction and tested here; the independent prior-vs-new graph diff (verifier) is increment 5.
- **Input is re-validated at the builder boundary.** `build()`/`rebuild()` validate each run file
  against `schema/lead.schema.json` before writing, so the builder trusts only validated JSON (invariant 3)
  rather than relying on the caller. `rebuild()` validates ALL runs before deleting anything and builds a
  staging graph it swaps in only on full success, so one bad committed run fails loud and leaves the prior
  good graph intact. Tests call `write_graph` directly with crafted dicts.
- **One projected field is not fully graph-derivable.** `_to_row`'s "Evidence URL" is the first cite; the
  graph stores cites as unordered CITES edges and drops a cite that is not among the run's Sources, so the
  exact first-cite ordering is not reconstructable from the graph alone (every other projected field is).
- **In CI the rebuilt graph is discarded.** The graph is gitignored and not uploaded, so the weekly build
  job's durable effects are the Baserow projection and a fail-loud validation of the full run history; the
  committed run JSONs remain the source of truth, and any consumer rebuilds the graph on demand.

## Consequences

- **Positive:** the record is a graph that grows every week without overwriting prior runs, dedups
  companies on their domain, and yields a one-row-per-lead Baserow view. Append-only is a structural
  guarantee proven by a discriminating test; the graph is the truth and Baserow is rebuildable.
- **Negative:** Kuzu adds an embedded-engine dependency and a binary graph directory the weekly job
  commits; composite-key nodes carry a derived `id` column alongside their natural identity.
