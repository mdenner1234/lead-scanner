# ADR-0003: Adopt the enterprise-gates CI suite via esk-genesis

- Status: Accepted
- Date: 2026-12-11
- Deciders: Morgan Denner

## Context

ADR-0001 and ADR-0002 set the architecture and the pytest/pytest-bdd gate. Enforcement of the
house engineering standards (the architecture, secure-coding, migration-safety, and evidence
rules) still rested on the agent applying skills by hand on each change. ADR-0002's scope note
said the enterprise Node gate suite was "not ported to this Python repo." The repo needs those
gates wired as blocking CI so a change cannot merge unless it passes them, independent of
whether anyone remembered to run a skill.

The enterprise skills ship their own installer, `esk-genesis`, which copies the gate scripts
from the upstream manifest into a consumer repo and scaffolds one required CI check. Using it is
preferred over hand-porting: the scripts are the upstream-proven originals (each with its own
discrimination test), and the install stays reconcilable to a pinned upstream version.

## Decision

Run `esk-genesis --source <enterprise-software-AI-skills> --target .` to install the
bootstrap-v2 gate suite, pinned to upstream **v1.3.3**:

- 11 gate scripts + 2 machinery scripts under `scripts/ci/`, each with its discrimination test
  under `test/`, listed in `gate-manifest.json` (the single source of truth).
- `.github/workflows/enterprise-gates.yml`: one matrix job per gate plus a single required
  summary check, **`enterprise-gates`**, green only when every gate and its discrimination test
  pass. Runs on every PR and on push to `main`, on Node 24.
- A pre-push hook (`.githooks/`) that runs the offline gates locally before each push (it skips
  the network-only provenance gate).
- `.github/rulesets/enterprise-gates.json` + `scripts/apply-ruleset.sh`: the one admin command
  that makes `enterprise-gates` a **required** status check so it blocks merges.

The gates coexist with the existing `ci.yml` (`ruff` + `pytest`); they are a separate workflow,
and the Python gate is unchanged.

## Considered options

- **Hand-port a subset of gates as Python** — rejected: re-implements proven scripts, loses the
  discrimination tests and the provenance binding, and drifts from upstream.
- **Install only the content gates, skip the meta-gates** (parity, provenance, bootstrap-presence)
  — rejected: `esk-genesis` installs what the manifest lists as one coherent, reconcilable set,
  and the meta-gates are what keep the install itself honest (a hollowed or drifted gate is caught).
- **Also wire the `consumerRequiredGates`** (bdd-coverage, bdd-tags, gherkin-valid,
  security-coverage, claims-grounded, …) now — deferred: each needs a per-repo config (audience
  vocabulary, findings-doc surface, security-surface map). A follow-up increment, not this one.

## Scope / limits

- This installs the 11 manifest `gates` + machinery + the `enterprise-gates` required check. The
  16 `consumerRequiredGates` (BDD, security-coverage, claims-grounded, readability, secret-leak,
  test-shape, arch-review-coverage, …) are **not** wired here; they need repo-specific config and
  are a follow-up. This partially supersedes ADR-0002's "not ported" note.
- Applying the ruleset (making the check blocking) needs repo-admin and a GitHub plan that
  includes rulesets, or a public repo. Until then the gates **run** on every PR but do not
  **block** merge. That admin step is the user's.

## Consequences

- **Positive:** the architecture (`arch-gate`), secret/secure-coding lints (`owasp-lints`),
  migration-safety, alert-hygiene, and the gate-system integrity checks run on every PR as one
  required check; the install is reconcilable to a pinned upstream version via `esk-genesis`.
- **Negative / new dependency:** the `manifest-provenance` gate makes the consumer's CI depend on
  the **public** upstream release `techfleetworks/enterprise-software-AI-skills@v1.3.3` being
  fetchable (the workflow downloads its `gate-manifest.json`). If that repo goes private or the
  release is deleted, that one gate fails and reds the check. Accepted: the repo is public today
  and the binding is what prevents a silently weakened local gate from passing.
- CI now needs Node (the workflow sets up Node 24); no `package.json` or `npm install` is added.
