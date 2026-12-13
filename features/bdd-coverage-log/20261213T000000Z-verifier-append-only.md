# 2026-12-13 — Verifier append-only (no silent deletion) check

- change: feat/verifier-append-only (increment 5, ticket cc91)
- event: added
- use case: UC #9 "Keep the record whole" (UC3 — Verify the run)
- ADR: 0007 (append-only verifier check by prior-vs-working-tree graph diff); refines ADR-0001 §5, ADR-0006

## Scenarios added (features/verifier/append_only.feature)

| Scenario | audience | category | quality | severity |
|---|---|---|---|---|
| A clean second run appends without a violation | api-consumer | happy | reliability | critical |
| A run that changes a prior record fails | api-consumer | error | reliability | critical |
| A run that deletes a prior record fails | api-consumer | error | reliability | critical |

## Discriminating tests (tests/test_verifier.py)

- test_a_clean_second_run_appends_without_violation
- test_mutating_a_prior_log_node_is_caught — fails if check_append_only is neutralized (AC4)
- test_deleting_a_prior_run_is_caught — fails if check_append_only is neutralized (AC4)
- test_entity_node_merge_is_allowed — proves Company resolution does not trip the gate (AC3)

## Gate outcome

- ruff: clean
- pytest: all pass (verifier unit + BDD, plus the full suite)
- offline enterprise gates: PASS (arch-gate no violations, reference-links, owasp-lints)
- judge-arch: fresh-context review (docs/arch-reviews/2026-12-13-verifier-append-only.md) — NOT PASS, 8 findings. Dispositions:
  - F1 (HIGH, empty-history crash): FIXED — empty prior returns clean, empty new returns deletions; tests test_no_prior_history_is_vacuously_clean, test_all_prior_runs_deleted_is_caught.
  - F2 (MED, edges not diffed): FIXED by honesty — ADR-0007 corrected to drop the "strict superset" claim and record the edges-not-diffed limit + follow-up. Node-only is the ticket's scope ("prior log node").
  - F8 (MED, no PR-time check): FIXED — ci.yml runs --append-only origin/<base> (fetch-depth 0) on PRs touching data/runs/.
  - F3 (LOW, eager import / CODEOWNERS): PARTIAL — kuzu/builder now lazy-imported inside the append-only functions; CODEOWNERS left for the operator (needs a named owner).
  - F4 (LOW, argparse): FIXED — moved to module top.
  - F5 (LOW, private _rows cross-module): FIXED — read_log_nodes is now a public builder function (the builder owns the schema).
  - F6 (LOW, unreplayable history traceback / git encoding): FIXED — ValueError/RuntimeError reported as a violation; subprocess git calls pinned to encoding="utf-8"; test_unreplayable_history_is_reported_not_raised.
  - F7 (LOW, test-builder duplication): ACCEPTED — the _run builders have divergent signatures per layer; the unit tests assert "mutated"/"deleted" specifically (discriminating).
