# Architecture review — feat/agent-search-layer (2026-12-11)

- **Change ref:** `feat/agent-search-layer` (branch)
- **Scope (code files):** `agent/tools/search.py`, `agent/run.py`, `config.yaml`, `pyproject.toml`
- **Reviewer:** judge-arch, fresh-context subagent (did not write the code)
- **Standard:** ADR-0001 (Pattern B; deterministic code queries/filters; verifier gates output) + ADR-0002
- **Verdict:** PASS — 5 findings, **0 blocking**. 4 fixed in this change; 1 deferred to the verifier increment with a recorded reason.

This log is append-only: add new reviews as new files; never edit a past entry.

## Grep battery (empty = good; this is the evidence)

- `rg -ni '(request|response|session|cookie|window|document|localStorage)' agent/tools/search.py agent/run.py` → only a docstring word ("request body"). No transport/UI objects in domain code. CLEAN.
- `rg -n 'catch|except' agent/tools/search.py` → no matches. No swallowed excepts.
- `rg -n 'return None|return \[\]|pass$' agent/tools/search.py agent/run.py` → no matches. No silent-failure shapes.
- Bypass audit on `_is_banned`: `www.` / `fr.` subdomains, trailing dot, case, port, and `glassdoor.com@evil.com` userinfo all resolve correctly (ban holds; look-alikes allowed). Covered by `tests/test_search.py`.

## Matrix (4 files × 4 questions)

| File | Boundary | Ownership | Dependency | Error handling |
|---|---|---|---|---|
| agent/tools/search.py | cleared (filter logic in the adapter it governs; values from config) | cleared (config owns list/cap/endpoint; sole consumer) | cleared (os/urllib/httpx only; adapter layer may know HTTP) | **findings 1,2,4 → fixed** |
| agent/run.py | cleared (query planning is the orchestrator's job) | cleared (templates owned by config) | cleared (calls tools via public `run`/`get`) | cleared (format() on trusted config fails loud) |
| config.yaml | n/a (declarative) | cleared (correct owner of list/templates/cap) | n/a | n/a |
| pyproject.toml | n/a | n/a | cleared (dev-extra dep only) | **finding 3 → fixed** |

## Findings and resolution

1. **(medium, error-handling)** Malformed provider response aborts the whole weekly run. **Fixed:** `_shape_results` tolerates a non-dict root/item (`isinstance` guard + `or []`); proven by `test_shape_results_tolerates_malformed_provider`.
2. **(low, error-handling)** No retry on a transient provider fault. **Fixed:** `_post_with_retry` — bounded backoff on connect/timeout/5xx, 4xx fails fast; proven by `test_post_with_retry_recovers_from_transient` and `..._fails_fast_on_4xx`.
3. **(low, enforcement hygiene)** Blanket `filterwarnings` could mask a mistyped BDD tag. **Fixed:** narrowed to the controlled vocabulary prefixes, so a typo (`serverity:`) still warns.
4. **(low, ergonomics)** Missing `SEARCH_API_KEY` raised a bare `KeyError`. **Fixed:** named `RuntimeError`.
5. **(info, deferred)** When the verifier increment lands, it must share `_is_banned` + the single banned list rather than re-encode them (ADR-0001 says the verifier respects source bans). **No change now**; recorded as a constraint on the verifier PR.

## Mechanical gate

- `ruff check .` → clean. `pytest -q` → 17 passed. (The enterprise Node arch-gate suite is not ported to this Python repo; see ADR-0002 scope note.)
