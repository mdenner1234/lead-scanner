# ADR-0002: Executable Gherkin via pytest-bdd, wired into the CI gate

- Status: Accepted
- Date: 2026-12-11
- Deciders: Morgan Denner

## Context

ADR-0001 makes a deterministic verifier the fail-closed gate over run **output**. It does not
cover the **code**: the agent / builder / verifier Python itself needs behavioral tests that
run on every push, including security-relevant behaviors (banned-source filtering, URL
validation now; SSRF on fetch and prompt-injection handling later). The house standard is
executable Gherkin (Given/When/Then) committed in-repo and run as a blocking CI check, with
each security control carrying a `@security` scenario.

## Decision

Adopt **pytest-bdd** as the BDD runner (the repo is already pytest-based; no second runner).

- Feature files live under `features/<area>/<name>.feature`, tagged on the shared taxonomy
  (`@audience @usecase @category @quality @severity`).
- Step definitions live under `tests/`, bound to the real code. pytest-bdd raises on an
  undefined step (strict), so an unbound scenario fails rather than silently passes.
- `pytest -q` — already the CI gate in `ci.yml` — runs the scenarios alongside the unit
  tests on every push and PR. One pipeline, blocking.
- `features/INDEX.md` is the human-readable scenario registry; `features/bdd-coverage-log/`
  is an append-only log of behavioral changes.

## Considered options

- **Cucumber.js** — rejected: adds a Node toolchain to a pure-Python repo.
- **behave** — viable; pytest-bdd chosen so scenarios and unit tests share one runner, one
  config, and one CI step.
- **Unit tests only (no Gherkin)** — rejected: the house standard requires executable,
  audience-tagged behavioral scenarios and a `@security` scenario per control.

## Scope / limits

The enterprise Node gate suite (`check-bdd-coverage`, `check-security-coverage`,
`check-gherkin-valid`) is **not** ported to this Python repo here. The enforced gate is the
strict pytest-bdd run plus discriminating unit tests. Porting a coverage/surface gate (or a
Python equivalent) is a follow-up.

## Consequences

- **Positive:** security and behavioral contracts are executable and run on every push in the
  existing CI step; the pattern is set for every later increment.
- **Negative:** one new dev dependency (`pytest-bdd`); matrix completeness is author-enforced
  until a coverage gate is ported.
