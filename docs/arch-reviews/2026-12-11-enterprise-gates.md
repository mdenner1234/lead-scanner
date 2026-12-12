# Architecture review — chore/ci-enterprise-gates (2026-12-11)

- **Change ref:** `chore/ci-enterprise-gates` (branch)
- **Scope:** 32 files. **Authored (2):** `docs/adr/0003-enterprise-gates-ci-suite.md` (new),
  `docs/adr/0001-agent-verifier-property-graph.md` (one-word prose fix). **Generated/vendored (30):**
  `gate-manifest.json`, `scripts/ci/*.mjs` (11 gates + 2 machinery), `test/*.test.mjs` (11),
  `.github/workflows/enterprise-gates.yml`, `.github/rulesets/enterprise-gates.json`,
  `scripts/apply-ruleset.sh`, `.githooks/*` — all written by `esk-genesis` from the upstream manifest.
- **Standard:** the four architecture-gate questions (boundary, ownership, dependency, error
  handling); ADR-0001/0002/0003.
- **Reviewer note (stated judgment, not a silent skip):** a fresh-context subagent dispatch was
  judged disproportionate for this change. The 30 vendored/generated files carry no authored logic:
  the `manifest-provenance` gate binds every one to the published `techfleetworks/enterprise-software-AI-skills@v1.3.3`
  release by sha256 (verified: local manifest is identical per-gate to the release asset), and each
  gate ships a discrimination test that CI runs. So they are reviewed as upstream-proven external
  artifacts (`n/a`), and the four questions are applied to the authored surface and the integration
  decision. This is the review half; the mechanical half ran green (below).

## Matrix

| File | Boundary | Ownership | Dependency | Error handling |
|---|---|---|---|---|
| docs/adr/0003 (new ADR) | cleared (ADR in `docs/adr/`, correct home) | cleared (records the decision; `gate-manifest.json` named as the single source of truth) | **noted → accepted** (see finding) | n/a (prose) |
| docs/adr/0001 (1-word edit) | cleared (removed a dangling filename token from a historical sentence; no logic) | n/a | n/a | n/a |
| scripts/ci/*.mjs, test/*.test.mjs, gate-manifest.json, enterprise-gates.yml, ruleset, apply-ruleset.sh, .githooks/* | n/a — vendored | n/a — vendored | n/a — vendored | n/a — vendored |

Vendored `n/a` evidence: `gate-manifest.json` per-gate sha256 == published v1.3.3 release asset
(sha256:6eb8d758…), and the `enterprise-gates` workflow runs each gate's `test/<gate>.test.mjs`
discrimination test, so a hollowed gate is caught in CI, not here.

## Finding (noted, accepted)

**Dependency — consumer CI now depends on an external public release.** `@question:dependency`
`@severity:low` `@file:gate-manifest.json`
The `manifest-provenance` gate makes `mdenner1234/lead-scanner`'s CI download the pinned release
asset from `techfleetworks/enterprise-software-AI-skills@v1.3.3`. If that repo goes private or the
release is deleted, that one gate fails and reds the required check. **Accepted and documented**
(ADR-0003 Consequences): the repo is public today, and the binding is the mechanism that stops a
locally weakened gate from passing. What breaks if ignored: a future upstream deletion reds CI until
the pin is updated — recoverable, not data loss.

## Mechanical gate (observed this session)

- All 11 gates + their 11 discrimination tests run green on this repo, reproducing the CI invocation
  (`run-manifest-gates.mjs --only <gate>` + `node --test`, with `GATE_UPSTREAM_FILE` = the downloaded
  v1.3.3 release manifest). Summary: `pass=11 fail=0` after fixing the one `reference-links` dangling
  link (the ADR-0001 edit).
- Existing Python gate unaffected: `ruff check .` clean; `pytest -q` → 17 passed.

## Verdict

PASS — 1 low dependency finding, documented and accepted in ADR-0003. Authored surface clean;
vendored surface upstream-proven.
