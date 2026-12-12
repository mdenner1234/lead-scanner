# Architecture review — builder layer (increment 4)

- Date: 2026-12-12
- Change: feat/builder-graph-baserow (ADR-0006)
- Scope: builder/build.py, agent/tools/baserow.py, .github/workflows/weekly.yml, schema/lead.schema.json,
  .gitignore, tests/test_builder.py, tests/test_baserow.py, tests/test_builder_bdd.py, docs/adr/0006,
  features/builder/builder.feature, features/INDEX.md, features/bdd-coverage-log/*
- Method: two fresh-context judge-arch passes dispatched to independent subagents (every changed file
  × the four questions). Pass 1 returned 13 findings; pass 2 (adversarial, hunting the pass-1 fixes)
  returned 4 HIGH + 5 MED/LOW it had introduced or that pass 1 missed.
- Gate: ruff clean; `pytest -q` 59 passed; offline suite PASS (arch-gate: no violations).

## Matrix verdict (final)

| File | Boundary | Data ownership | Dependency | Error handling |
|---|---|---|---|---|
| builder/build.py | cleared (pure mapper) | cleared (dedup, append-only, atomic rebuild) | cleared (stdlib + kuzu + baserow only) | cleared (raises, no swallow) |
| agent/tools/baserow.py | cleared (gateway) | cleared (Domain key) | cleared (httpx/yaml) | cleared (retry/raise, POST not retried) |
| .github/workflows/weekly.yml | cleared | cleared | n/a | cleared (verify before project) |
| schema / .gitignore | n/a | cleared | n/a | n/a |
| tests/* | cleared | cleared | cleared | cleared |

## Findings and dispositions (all resolved in-change)

Pass 1: F1 run_id-reuse graft → refused + test. F2 domain not normalized → `_norm_domain` on key/_rid/row
+ tests. F3 ON MATCH blanks → read-overlay, never blank + test. F4 projected fields absent from graph →
stored on Company (+ deferred list in ADR). F5 dup composite key / Round docstring → guard + Round ON MATCH
+ docstring. F6 truncated sha1 → full digest. F7 no re-validation / lax `_num` → validate in build()/rebuild(),
strict `_num` + test. F8 Baserow key=name → key=Domain, empty-key guard + tests. F9 project-before-verify →
weekly.yml reordered (verify job before build job). F10 None clobber / no retract → drop None (and "") +
documented retraction limit. F11 no retry/context → retry + per-lead error context. F12 test gaps → added.
F13/U1 ADR drift + persistence model → graph is derived/rebuilt from runs (matches .gitignore).

Pass 2: B1 `shutil.rmtree` on a Kuzu single-FILE db → `_remove_graph` handles file+wal; atomic staging+swap;
rebuild test. B2 verify/build checkout the pre-push SHA + mtime-arbitrary latest → `ref: github.ref_name`
+ `sort | tail -1`. B3 search-node ids not run-scoped (history lost) → `_rid(run_id, …)` + test. B4 poison-pill
run breaks every rebuild + partial graph + empty-domain false-merge → validate-all-first, atomic swap, schema
`minLength:1`, `_norm_domain` rejects empty + tests. M1 Round blanks known amount → read-overlay + test.
M3 POST retried → not retried (duplicate-row safe) + test. M5 guard partly discriminating → scans all literals
for ON MATCH/DELETE/DETACH. M2 (dateless round collapse) accepted: stage is schema-enum-constrained and the
amount is no longer lost. M4/L1 documented in ADR. L2/L3 normalization + empty-string drop applied.

## Residual (stated, not hidden)

- The verifier's cross-run / normalized-domain identity check and the append-only graph-diff are increment 5
  (verify.py TODO). The builder is append-only by construction and guarded by a static test here.
- Baserow field names are asserted at the first live run (token is a GitHub secret); a mismatch fails loud.
