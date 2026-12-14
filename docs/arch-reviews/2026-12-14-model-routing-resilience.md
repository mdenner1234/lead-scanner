# Architecture review — model routing + run resilience (ADR-0019)

- Date: 2026-12-14
- Reviewer: fresh-context judge-arch (did not write the change). Findings only; no source edited by the reviewer.
- Scope: agent/run.py, agent/tools/openrouter.py, config.yaml, schema/lead.schema.json,
  tests/test_run_resilience.py, docs/adr/0019-model-routing-and-run-resilience.md
- Standard: ADR-0001 §1 (single swappable model slug) / §2 (Pattern B), ADR-0004 (fetch seam owns
  SSRF/robots), ADR-0005 (write-time verbatim receipt gate), ADR-0018 (sibling search-seam swap),
  ADR-0019 (this change). No repo decisions.md; the four questions (boundary, ownership, dependency,
  error handling) come from the global engineering rules.
- Tests observed green this session: `python -m pytest -q` → 106 passed (98 prior + 8 new resilience
  tests); `python -m ruff check .` → clean. Offline: the model call is stubbed; a live OpenRouter 200 for
  `deepseek-v4-flash-0731` through the five pinned US providers is `not-assessed` until a keyed run on
  GitHub Actions (ADR-0019).

## Matrix (changed CODE file x four questions)

| File | Q1 Boundary | Q2 Data ownership | Q3 Dependency | Q4 Error handling |
|---|---|---|---|---|
| agent/run.py | cleared (preflight + isolation + alarm live in the run driver, the right layer; decision logic unchanged below the wrapped call site — run.py:159+) | cleared (model-failure branch invents no company: appends the fetched source, never touches `out.considerations` — run.py:154-157; counts match schema exactly) | **Finding 2 — low** (`import httpx` to catch the transport type reaches past openrouter's interface; consistent with the existing search.py/openrouter.py convention, so a codebase-wide fix, not this change's burden) | cleared (both excepts recover+report; `RuntimeError` is openrouter's deliberate domain type, `KeyError`/`TypeError` still propagate; total-outage fails closed, partial tolerated — run.py:105) |
| agent/tools/openrouter.py | cleared (leaf model adapter; preflight is one probe call, no business logic) | n/a | cleared (specific `HTTPStatusError` before base `HTTPError`; no transport leak introduced) | cleared (preflight reports via actionable `RuntimeError` naming code+slug+routing — openrouter.py:61-74) |
| config.yaml | n/a | cleared (routing data only; US-only scope + no-training kept; privacy change documented in ADR-0019) | n/a | n/a |
| schema/lead.schema.json | n/a | cleared (run.counts declares exactly the 8 keys run.py writes, `additionalProperties:false`; closes the latent counts-undeclared validation bug) | n/a | n/a |
| tests/test_run_resilience.py | cleared (each test fails if its guard is removed; healthy-empty validated against the real SCHEMA) | n/a | n/a | cleared |
| docs/adr/0019 | cleared (MADR-complete; dedicated privacy-posture-change section; honest-limit section states the run is fail-closed, not unfailable) | n/a | n/a | n/a |

## Findings

**Finding 1 — Stale privacy/routing comments in the model seam. @question:documentation @severity:low
@file:agent/tools/openrouter.py.** The module docstring and the `_chat` provider comment still asserted
"ZDR + no-training, no fallbacks", which the new config contradicts (`zdr` dropped, `allow_fallbacks:
true`). A reader of the routing seam would believe zero-data-retention is enforced when it is not — drift
exactly on the privacy guarantee. **Resolved this session**: both comments updated to "US hosts +
no-training; fallbacks on (ADR-0019)".

**Finding 2 — Transport exception type leaks past the adapter boundary. @question:dependency
@severity:low @file:agent/run.py.** run.py imports `httpx` solely to catch `httpx.HTTPError` in its
isolation excepts, reaching past openrouter's public interface for a transport detail. Severity low
because it matches the established convention (both `openrouter._post_with_retry` and
`search._post_with_retry` let httpx exceptions propagate unwrapped), so per "match the surrounding code"
this change is consistent; the clean fix (a `ModelUnavailable(RuntimeError)` wrapper at the seam) is
codebase-wide. **Deferred** — tracked as a future refactor, not a blocker for this change.

## Non-blocking observations (not findings)

- @question:error-handling @severity:low @file:agent/run.py — The **search seam** (`search.run`,
  run.py:79) is still uncaught, so a search-provider error aborts the whole weekly run, asymmetric with
  the now-isolated model seam. ADR-0019 scopes itself to the model seam, so this is a pre-existing gap,
  not a regression. Worth a future ADR if "a single external failure never crashes the run" is meant to
  cover the search provider too.
- The `stats=None` default in `_consider` is a documented unit-test affordance; production always threads
  `stats`. Appropriately simple for this driver — no over-engineering.

## Verdict

PASS with 2 low findings: Finding 1 resolved in-session; Finding 2 deferred as a codebase-wide
convention. No architectural blocker. Pattern B, the ADR-0005 receipt/verbatim gate, the fail-closed and
isolation logic, and the schema-vs-code contract are all intact.
