# ADR-0023: The weekly run's commit-back rebases and retries instead of failing on a moved main

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0006/0007 (committed run JSON is the append-only source of truth), ADR-0019/0021/0022
  (the fail-closed, robust-to-benign-edge posture)

> Numbering note: follows ADR-0022 on `main`. ADR-0008–0017 remain reserved by the in-flight
> `feat/verifier-append-only` branch.

## Context

The weekly workflow's research job ends by committing its new `data/runs/<timestamp>.json` back to `main`
and `git push`-ing it. The push had no handling for a moved tip. `observed` (GitHub Actions run
49374051674, 2026-12-14): the agent run **succeeded** and produced `data/runs/20261214-193408.json`, but
the commit-back step failed —

```
create mode 100644 data/runs/20261214-193408.json
error: failed to push some refs to 'https://github.com/mdenner1234/lead-scanner'
##[error]Process completed with exit code 1.
```

— because `main` advanced (a developer pushed a fix) **while the run was executing**, so the run's push was
non-fast-forward and rejected. research was then marked failed and verify/build were skipped, even though
the run's actual work was fine. The run's output commit lived only on the ephemeral runner, so it was lost.

A scheduled weekly run with no concurrent pushing would not hit this. But "a human pushed during the run"
is exactly the benign edge the standing directive ("structurally impossible to break or fail or error")
says must not red the pipeline or drop a run's output.

## Decision

The commit-back step **rebases onto the moved tip and retries** (up to 5 times) instead of failing:

```
git commit -m "weekly run $(date -u +%F)" || { echo "nothing to commit"; exit 0; }
for attempt in 1 2 3 4 5; do
  if git push; then exit 0; fi
  git pull --rebase --no-edit origin "${GITHUB_REF_NAME}"
done
echo "::error::could not push run output after 5 rebase attempts"; exit 1
```

This is safe precisely because a run's output is **append-only**: it adds one new, uniquely-named file
(`data/runs/<timestamp>.json`), so it can never textually conflict with whatever moved `main` — a rebase
can only ever replay it cleanly on top. The retry loop handles several pushes landing in a row. If it still
cannot push after 5 attempts (a stuck or protected ref, not a race), it **fails loud** rather than silently
dropping the run's output.

## Why this is the right boundary (the four questions)

- **Boundary placement.** The concurrency handling lives in the one step that owns the push; no other job
  changes. verify/build still consume whatever is committed.
- **Data ownership.** The run JSON is still the single source of truth, committed by the one job that
  produces it. Rebase-and-retry does not create a second writer; it only lets the owner's write land when
  the tip moved.
- **Dependency direction.** No code dependency changes — this is workflow YAML. The rebase relies on the
  append-only, unique-filename property the graph design already guarantees (ADR-0006).
- **Error handling.** A moved tip is now **recovered** (rebase) and **retried**; a genuinely stuck push
  still **fails loud** (non-zero exit after 5 tries), so a run's output is never silently lost.

## Alternatives considered

- **Leave `git push` bare (the prior behavior).** Rejected: a concurrent push drops the run's output and
  reds the pipeline on a benign edge, the exact failure 49374051674 showed.
- **A `concurrency:` group that cancels overlapping runs.** Rejected as the primary fix: it prevents two
  *weekly runs* from overlapping but does nothing about a *developer's* push during a run, which is what bit
  here. (It is a reasonable complementary guard; not needed for this race.)
- **`git push --force` / force-with-lease.** Rejected: force-pushing `main` from CI could discard commits;
  rebase-then-fast-forward is the non-destructive way to land an append-only file on a moved tip.

## Consequences

- Positive: a developer pushing to `main` during a run no longer fails the run or loses its output; the
  weekly scheduled run (the normal case) is unaffected; a truly stuck push still fails loud.
- Negative / limits:
  - **5 attempts is a finite bound.** Under a pathological burst of >5 concurrent pushes the step still
    fails (loud). `documented`; unobserved in practice and preferable to an unbounded loop.
  - `not-assessed`: the rebase-retry path itself has not been exercised live yet — the next concurrent-push
    occurrence (or a deliberate test) is the measurement that upgrades this from reasoned to observed. The
    append-only-so-cannot-conflict argument is `inferred` from the filename-per-run design, not yet observed
    on a real rebase in CI.

## Verification

- `inferred` (by inspection): a run's output is a new uniquely-named `data/runs/<timestamp>.json`, so a
  rebase onto a moved `main` replays it without conflict; the loop retries, then fails loud.
- `not-assessed` until a live run actually rebases (a concurrent push during a run) and still lands its
  output. This ADR records the reasoning; the live rebase is the measurement that proves it.
