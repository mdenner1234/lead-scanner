# ADR-0019: Resolvable model routing + fail-closed run resilience

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Refines: ADR-0001 (decision 1, the model is a single swappable slug; decision 2, Pattern B),
  ADR-0018 (search-seam swap — this is the sibling fix at the model seam)

> Numbering note: lands on `main` (ADR-0001–0007 + ADR-0018). ADR-0008–0017 are reserved by the
> in-flight `feat/verifier-append-only` branch; this takes 0019 to avoid a merge-time collision.

## Context

The first live weekly run (GitHub Actions, run 49318175252, 2026-12-14) failed in ~12s. The research
job crashed with an unhandled traceback:

```
httpx.HTTPStatusError: Client error '404 Not Found' for url
'https://openrouter.ai/api/v1/chat/completions'   (openrouter.py _post_with_retry -> raise_for_status)
```

Root cause, verified against OpenRouter's live `/endpoints` API (retrieved 2026-12-14):

- `config.yaml` set `model.slug: deepseek/deepseek-chat-v3` (OpenRouter resolves it to
  `deepseek/deepseek-chat`) with `provider.only: ["together", "fireworks"]` and
  `allow_fallbacks: false`.
- That slug is served by **only DeepInfra and StreamLake**. **Neither Together nor Fireworks serves
  it.** With no fallbacks, the routing resolved to **zero eligible endpoints → 404 on every call**, so
  the first model call aborted the whole run. `observed`.

Two deeper problems the incident exposed:

1. **Thin US coverage for that slug.** Of its two providers, only DeepInfra is US-based (StreamLake is
   China-based `reported`), so under the US-only privacy scope the model had exactly one eligible host —
   a single point of failure no fallback setting can fix.
2. **A latent validation blocker.** `schema/lead.schema.json`'s `run` object is
   `additionalProperties: false` and never declared `counts`, yet `run.py` always writes
   `out.run["counts"]` before `validate()`. Any run that got *past* the model calls would have been
   rejected at validation. The 404 masked it; no run ever reached that line. `observed` (a healthy-run
   test now exercises it).

The operator's directive was to make the pipeline "structurally impossible to fail." Taken literally
that is unachievable — the run depends on OpenRouter, Firecrawl, Baserow, and the open web, and no code
guarantees a remote returns 200. The achievable, and intended, property is stronger and precise: **a
single external failure never crashes the whole run, a misconfiguration never reaches a live run
silently, and the pipeline never commits an empty or partial list as a success.** Worst case it produces
*no* list with a precise recorded reason — never a wrong one.

## Decision

1. **Route to a model with real US redundancy.** Switch `model.slug` to
   `deepseek/deepseek-v4-flash-0731` and pin `provider.only` to the five US hosts that actually serve it
   (`deepinfra, baseten, coreweave, digitalocean, parasail`, all `status=0` except DeepInfra currently
   deranked), with **`allow_fallbacks: true`** so one provider deranked or down reroutes instead of
   dead-ending. Operator chose this slug (over keeping `chat-v3` on its single US provider) for the
   redundancy.

2. **Preflight the routing before any work.** `openrouter.preflight()` makes one cheap chat call through
   the exact configured model+provider *before* the lanes loop. A dead-end config now fails in ~2s with
   a legible error naming the model, the routing, and the likely cause (404 = no matching provider;
   401 = key; 402 = credit), instead of a 404 traceback after the search budget is spent. This makes the
   exact incident above unreachable in a live run.

3. **Isolate per-item model failures (recover, don't crash).** `_triage` and `_consider` wrap their
   model calls: a failed triage skips that query's results with a recorded `"triage unavailable"` reason;
   a failed extract/classify records the fetched source and yields no consideration (same outcome as a
   fetch refusal) — **no company is invented from a failed analysis.** One bad call can no longer abort
   the weekly run.

4. **Fail closed on a total outage.** `run()` tracks `model_calls`/`model_failures`; if **every** model
   call failed, it raises instead of committing a near-empty run as success. A *partial* failure is
   tolerated — the pages that succeeded are recorded, the rest reviewed out, and the verifier still gates
   downstream. (Preflight prevents a total-down *start*; this backstops a mid-run outage.)

5. **Declare `run.counts` in the schema.** Add the `counts` object (the six existing tallies plus
   `model_calls`/`model_failures`) to `schema/lead.schema.json`, closing the latent validation blocker so
   a successful run validates.

## Privacy posture change (called out, not buried)

The previous routing also set `zdr: true` (zero data retention). The new routing keeps
`data_collection: "deny"` (no-training, OpenRouter-enforced) but **drops the `zdr` flag.** Rationale:
OpenRouter's `/endpoints` API does not expose per-endpoint ZDR for this slug, so a `zdr: true` pin on the
five providers cannot be verified from here and risks re-creating the same zero-eligible-endpoint 404.
The operator chose "no-training" as the required floor (not ZDR) when selecting this routing. The model
seam only ever sees **fetched public page text and search-result metadata** — never operator identity or
PII, which the prompts keep out — so this is a *retention* relaxation on public text, not a PII exposure.
If strict ZDR is later required, it is re-added as a separate decision once per-provider ZDR support is
confirmed. This supersedes the `zdr: true` portion of the earlier model-provider config only.

## Alternatives considered

- **Keep `deepseek-chat-v3` on DeepInfra only.** Rejected by the operator: one US provider is a single
  point of failure, which defeats the resilience goal.
- **Keep the `zdr: true` pin.** Rejected: unverifiable per-provider from the API and the likely cause of
  a repeat 404; the operator's stated floor is no-training.
- **Drop the provider `only` pin entirely (any no-training provider, global).** Rejected: it maximizes
  reachability but loses the US-only geographic control the scope requires.
- **Catch the 404 and continue with an empty list.** Rejected: that would silently ship empty results.
  Fail-closed (preflight + the all-failed alarm) is the correct direction for a total/config failure;
  per-item isolation is only for *partial* failures.

## Consequences

- Positive: the routing resolves to a healthy US host set with fallbacks; a misconfig fails in seconds
  with an actionable message; one provider/parse failure no longer zeroes the week; a total outage or a
  dead-end config can no longer commit a degraded run; the latent `counts` validation bug is fixed.
- Negative / limits:
  - **This does not make the run unfailable** — it makes it fail *loudly and closed*. A total provider
    outage, an exhausted account, or a network partition still *stops* the run (by design); they just
    produce a precise error instead of a crash or a bad list. `not-assessed`: behaviour under a provider
    returning 200 with malformed bodies at scale.
  - Weaker retention posture at the model seam than before (ZDR → no-training), scoped to public text.
  - `only` now encodes five provider slugs; if OpenRouter renames one, routing narrows silently until the
    next `/endpoints` check. Preflight would catch a *total* break, not a partial one.

## Verification

- `tests/test_run_resilience.py` (offline, stubbed) proves each guard with a discriminating test:
  preflight passes when the model resolves and raises a legible 404/402 error when it does not; a failed
  triage is isolated and skips with a reason; a failed analysis logs the source and invents no company; a
  **total** model outage makes `run()` raise; a **healthy empty** run does **not** raise and validates.
- `tests/test_model.py` / `test_model_bdd.py` (the existing verbatim-enforcement and scope-gate suite)
  stay green — the isolation wrapping did not change the decision logic.
- `not-assessed` until a live keyed run on GitHub Actions: that `deepseek-v4-flash-0731` authenticates
  and returns 200 through one of the five pinned providers under `data_collection: deny`. The re-triggered
  weekly run is the measurement that upgrades this; preflight makes a failure legible rather than cryptic.
