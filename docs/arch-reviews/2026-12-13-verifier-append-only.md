# Architecture review — verifier append-only check (ADR-0007)

- Date: 2026-12-13
- Reviewer: fresh-context judge-arch (did not write the change). Findings only; no source edited.
- Scope: verifier/verify.py, tests/test_verifier.py, tests/test_verifier_bdd.py,
  features/verifier/append_only.feature, features/INDEX.md, features/bdd-coverage-log/20261213T000000Z-verifier-append-only.md,
  docs/adr/0007-verifier-append-only-graph-diff.md, .github/workflows/weekly.yml
- Scope note: `git diff origin/main...feat/verifier-append-only` is EMPTY (the branch tip == origin/main
  f91fac1; the change is uncommitted working-tree state). Reviewed via `git diff origin/main` + untracked files.
  The change must be committed before the gate can be re-run against a three-dot diff.
- Limitation: `pytest tests/test_verifier*.py` timed out at 120s in this box (known Kuzu/fork slowness), so I did
  NOT observe the suite green. I ran targeted probes instead (below). Intended architecture is documented in
  ADR-0001/0006/0007; there is no repo decisions.md.

## Matrix (changed CODE files x four questions)

| File | Q1 Boundary | Q2 Data ownership | Q3 Dependency | Q4 Error handling |
|---|---|---|---|---|
| verifier/verify.py | cleared w/ F4: pure diff fns take run data, git isolated in `_runs_at_ref` (verify.py:162-173); `_rows` private reach F5 | F2 (edges not compared); LOG_NODES reuse cleared (builder.LOG_NODES, verify.py:126) | F3 (verifier now imports builder -> baserow/httpx at import); no cycle (grep 1); no web leakage (grep 2) | **F1 HIGH** (empty side raises); F6 (dup run_id raises) ; subprocess check=True cleared (grep 4); gc/TemporaryDirectory cleared |
| tests/test_verifier.py | cleared | n/a | cleared | F7 (duplicated `_run` builder) |
| tests/test_verifier_bdd.py | cleared | n/a | cleared | F7 (dup builder; weak `!= []` assertion) |
| .github/workflows/weekly.yml | F8 (gate only on bot commit, not PRs) | n/a | cleared (fetch-depth 2 gives HEAD^ for a single bot commit) | **F1 HIGH** manifests here: first scheduled run goes red |
| features/*, INDEX.md, coverage log, ADR-0007 | cleared (matches scenarios; 3 rows = 3 scenarios) | cleared | n/a | n/a (ADR claims "strict superset" is wrong, see F2) |

## Findings

### F1  @question:error-handling @severity:high @file:verifier/verify.py, .github/workflows/weekly.yml — MUST FIX
- Where: `check_append_only_runs` (verify.py:~146-160) with `_runs_at_ref` returning `[]`.
- What breaks: when either side has zero runs, `write_graph` is never called for that side, so
  `kuzu.Database(path)` opens an EMPTY DB and `MATCH (n:Run)` raises `RuntimeError: Binder exception: Table Run does not exist`.
  `data/runs/` has NO committed files on main today (`git ls-files | grep -c data/runs` -> 0; `ls data/runs` -> no such dir).
  So the very first scheduled run commits its first run file, HEAD^ has no runs, and the `verify` job crashes with a
  traceback. A legitimate first week is a red build; the traceback is not a reported violation. Also "all prior runs
  deleted" (new_runs == []) crashes instead of reporting N deletions, so the worst deletion case is reported as a crash.
- Evidence (observed, re-runnable): probe in scratchpad `probe.py` (imports tests/test_verifier._run):
  `check_append_only_runs([], [a])` -> RAISED RuntimeError Binder exception: Table Run does not exist.
  `check_append_only_runs([a], [])` -> same. `([], [])` -> same.
- Smallest fix: short-circuit in `check_append_only_runs`: `if not prior_runs: return []`; `if not new_runs:` return one
  deletion violation per prior log node (or a single "all prior runs deleted" violation). Add tests for both
  (first-week passes; deleting every run fails with a violation, not an exception).

### F2  @question:data-ownership/under-engineering @severity:med @file:verifier/verify.py
- Where: `_read_log_nodes` compares nodes only, never relationships.
- What breaks: the log's edges (ISSUED, RETURNED, POINTS_TO, PRODUCED, CITES) are part of the append-only record but
  are not diffed. Editing a prior run so a Consideration drops/re-points a citation passes the gate.
  ADR-0007's claim that the graph diff is "a strict superset of the file-hash check" is therefore false for edge-only edits.
- Evidence (observed): probe `CITES edge dropped` (prior cites=[url], new cites=[]) -> `[]` (no violation).
  Contrast: `pursued` flip and `http_status` 200->None are caught (node property changes).
- Smallest fix: also read and compare log rel triples (`MATCH (a)-[r]->(b) WHERE label(a) IN LOG_NODES` -> set of
  (rel, from-key, to-key)) with the same prior-subset-of-new rule; or soften the ADR claim and record the gap as a known limit.
- Cleared sub-question: excluding `_id`/`_label` is correct and complete for node properties: Kuzu node dicts carry only
  `_id`, `_label` as underscore keys (builder DDL has no `_`-prefixed columns, build.py:42-52); the property-mutation probes
  above were caught; the unicode self-compare produced no false positive; entity nodes correctly excluded (test_entity_node_merge).

### F3  @question:dependency-direction @severity:low @file:verifier/verify.py
- Where: `from builder import build as builder` at module top.
- What breaks (only if ignored): importing the verifier (even structural-only, no `--append-only`) now loads builder ->
  `agent.tools.baserow` -> httpx/yaml and kuzu. The verifier is the fail-closed gate "the agent cannot edit"; it now also trusts
  agent-editable builder code (`write_graph`) to construct the comparison graphs, so a lenient builder change weakens the gate.
  No cycle (grep 1 empty). No CODEOWNERS file exists to protect verifier/ or builder/ (`.github` has only workflows).
- Does it matter now? Marginal. The single-source reuse is the right direction (verifier -> builder; builder never imports verifier).
- Smallest fix: lazy-import builder/kuzu inside `check_append_only_runs`/`_read_log_nodes`, and add CODEOWNERS for verifier/ + builder/.

### F4  @question:boundary-placement @severity:low @file:verifier/verify.py
- Where: `main()` appends append-only violations after `verify(...)` and imports argparse inside the function; git IO lives in
  `_runs_at_ref` in the same module as the pure checks.
- Verdict: acceptable. Pure functions (`check_append_only`, `check_append_only_runs`) take data, not git; git is isolated in
  `_runs_at_ref`. Style nit only: move `import argparse` to module top. Not blocking.

### F5  @question:dependency-direction @severity:low @file:verifier/verify.py
- Where: `builder._rows(...)` (verify.py:~124) calls a private underscore function of another module.
- What breaks if ignored: a builder refactor of `_rows` silently breaks the gate. Evidence: grep 5 below.
- Smallest fix: make a public `builder.rows` (or `read_log_nodes` in builder, where the schema/LOG_NODES live) and have verify call it.

### F6  @question:error-handling @severity:low @file:verifier/verify.py
- Where: duplicate `run_id` among new_runs (or prior_runs) makes `write_graph` raise ValueError instead of a violation.
- Evidence (observed): `check_append_only_runs([a],[a,a])` -> RAISED ValueError "run_id already in graph (a run is written once)".
- Verdict: acceptable fail-closed (a duplicate run_id in committed history is itself illegal and the builder refuses it), but it
  surfaces as a traceback not `FAIL ...`. Smallest fix: catch ValueError/RuntimeError around the build step and return
  `append-only: history is not replayable: <msg>` as a violation (report, not hide). Same try covers F1 if preferred.
- Also noted, not verified: `_runs_at_ref` uses `text=True` with no `encoding="utf-8"`; on a non-UTF-8 locale (Windows
  cp1252) non-ASCII blobs would decode differently from the UTF-8 working tree read in `_load_all_runs` and could yield false
  "mutated". Linux CI is unaffected (inferred, not run). Fix: `encoding="utf-8"`.

### F7  @question:over/under-engineering @severity:low @file:tests/test_verifier.py, tests/test_verifier_bdd.py
- Where: the run-dict builder `_run` is copied (test_verifier.py:71, test_verifier_bdd.py:16), and a third in test_builder.py:29
  and test_builder_bdd.py:19 (grep 6). The BDD "fails the run" step asserts only `!= []`, so the deletion scenario would stay green
  if deletion were mis-reported as a mutation; the pytest tests assert "mutated"/"deleted" substrings (discriminating, cleared).
- Smallest fix: move one builder to `tests/conftest.py` or a shared helper; tighten BDD then-step per scenario. Not blocking.

### F8  @question:boundary-placement @severity:med @file:.github/workflows/weekly.yml, .github/workflows/ci.yml
- Where: `--append-only HEAD^` runs only in the weekly verify job.
- What breaks: it only diffs the BOT's commit. A human PR that edits or deletes a committed prior run file is not checked
  at PR time (ci.yml runs only `pytest -q`, ci.yml:22) and, once merged, the next weekly HEAD^ is that merge, so the edit is
  already in the baseline and is never flagged. Cleared sub-questions: if research commits nothing ("nothing to commit"),
  HEAD^ is simply the previous commit and the check compares an unrelated pair (benign, noisy, not wrong); fetch-depth:2 is
  sufficient for one bot commit but not if research pushes several commits or a merge commit (HEAD^ is first parent only).
- Smallest fix: run `--append-only origin/main` in ci.yml on PRs touching data/runs/ (fetch-depth: 0), and in weekly use the
  pre-research SHA from the research job instead of HEAD^.

## Grep battery (re-runnable from repo root)

1. Cycle: `grep -rnE "import verifier|from verifier|verifier\." builder/ agent/` -> (no output) = no cycle.
2. Web leakage: `grep -rniE "request|response|session|cookie|flask|fastapi|http" verifier/verify.py builder/build.py` -> only
   build.py DDL `http_status` column and `removeprefix("https://")` URL normalization; verify.py: none. No web concern leaks.
3. Swallowed errors: `grep -nE "except|pass$|return None|return False|contextlib.suppress" verifier/verify.py builder/build.py`
   -> build.py:91 `except BaseException:` (cleans staging then `raise`, pre-existing, re-raises) and build.py:184 `return None`
   (`_num`, legitimate absent value). verify.py: no matches. No new swallow.
4. subprocess: `grep -n "subprocess\|check=True" verifier/verify.py` -> verify.py:166-171 both `run(..., check=True)`; a bad ref
   raises CalledProcessError (observed: `_runs_at_ref("HEAD^^^^^^^^^^^^")` -> CalledProcessError), nonzero exit = fail-closed.
5. Private reach: `grep -n "builder\._" verifier/verify.py` -> `builder._rows` (F5).
6. Test duplication: `grep -n "def _run" tests/*.py` -> test_builder.py:29, test_builder_bdd.py:19, test_verifier.py:71, test_verifier_bdd.py:16.
7. Committed runs: `git ls-files | grep -c data/runs` -> 0 (basis of F1).
8. Diff scope: `git diff origin/main...feat/verifier-append-only` -> empty (uncommitted); `git diff origin/main --stat` -> 4 files, 142+/11-.

## Cleared (with evidence)
- gc/TemporaryDirectory: `del pconn, nconn; gc.collect()` in `finally` before TemporaryDirectory exit (verify.py:~154-159); probes
  ran repeatedly on Windows without file-lock errors (observed).
- json.loads on git blobs: parse error propagates (nonzero, fail-closed), not swallowed.
- LOG_NODES single-sourced from builder (verify.py:126); builder docs/guard test own the set. Right direction.
- Entity-node merge allowed: probe `test_entity_node_merge` logic matches builder ON MATCH design (build.py:100-115 region of ADR-0006).
- Mutation/deletion detection discriminating: probes returned "mutated" for pursued/http_status edits.
- Feature/INDEX/coverage log/ADR consistent with 3 scenarios (grep `Scenario:` count 3, INDEX +3 rows).

## Verdict

**8 findings: 1 HIGH (F1, must fix), 2 MED (F2, F8), 5 LOW (F3-F7).** Not PASS until F1 is fixed (and F2/F8 fixed or explicitly
waived by the user). Cannot claim the pytest suite green (not observed).
