# Arch review — model layer (feat/agent-model-layer)

- Date: 2026-12-12
- Reviewer: fresh-context subagent (judge-arch), relayed by the authoring session
- Scope: agent/tools/openrouter.py, agent/run.py (`_to_consideration`, `_apply_scope_gates`, receipt
  gate), agent/prompts/{triage,extract,classify}.md, tests/test_model*.py,
  features/model/model_layer.feature, docs/adr/0005, features/INDEX.md + coverage log.
- Dependency grep battery: run (clean — no request/response/session/httpx in run.py's decision code;
  no cross-module private access in agent/). See the ADR-0005 security-decision record.

## Verdict

First pass: **10 findings (3 high, 4 medium, 3 low)**. After fixes in this same change: the 3 high and
4 medium are resolved with discriminating tests; the 3 low are documented residuals (ADR-0005
"Scope / limits"). Re-run: `ruff check .` clean, `pytest -q` 59 passed, offline gate suite + arch-gate
PASS.

## Findings and disposition

| ID | Sev | Question | Finding | Disposition |
|---|---|---|---|---|
| F-1 | high | ownership/security | Gates trusted model `amount_usd`/`country`/`org_type`; ADR overstated anti-injection | FIXED: `_parse_usd` parses amount in code from verbatim `amount_raw`; ADR reworded to "anti-hallucination strong, anti-injection bounded by what the page prints". Test `test_amount_usd_is_parsed_from_verbatim_not_the_model_number` |
| F-2 | high | error/boundary | `org_type` null/garbage defaulted to "for-profit", skipping the nonprofit gate | FIXED: undetermined org (not a grant stage) → ReviewedOut, never the permissive branch. Test `test_undetermined_org_type_cannot_be_accepted` |
| F-3 | high | ownership/security | Receipt regressed to a bare amount substring; `evidence_quote` unwired | FIXED: receipt gates on the verbatim `evidence_quote` sentence, written to Source `excerpt`. Test `test_consider_receipt_gate_downgrades_when_quote_absent` |
| F-4 | med | boundary | Code gate accepted a Seed for-profit (outside the Series A-D rubric) | FIXED: for-profit must be Series A-D; nonprofit must have a grant stage. Tests `test_seed_forprofit_is_reviewed_out` |
| F-5 | med | ownership | Enum sets duplicated/hand-typed, could drift from the schema | FIXED: enum sets derived from `SCHEMA` at import; `_US_ALIASES` seeded from `CONFIG` geography. Test `test_enum_sets_are_derived_from_the_schema` |
| F-6 | med | error | `_chat` had no retry (one 429/5xx aborts the weekly run) | FIXED: `openrouter._post_with_retry` mirrors search.py (retry transient/5xx, fail fast on 4xx) |
| F-7 | med | error | Model type confusion (non-str, NaN) raised late or untyped | FIXED: `_s` string coercion on all string fields; `_is_pos_number` (math.isfinite) rejects NaN/inf/bool; fit_score bounded 0–100 |
| F-8 | med | ownership | domain/website derived from publisher host → identity collapse | FIXED: domain/website come only from the extracted domain; unresolved → `(domain not resolved)`. Test `test_domain_and_website_never_use_the_publisher_host` |
| F-9 | low | boundary | Strict `country == "United States"` lost "US"/"USA" (fail-closed) | FIXED: `_US_ALIASES` normalization |
| F-10 | low | error | Pre-existing (ADR-0004): a refused pursued URL yields no Consideration | DOCUMENTED residual (ADR-0005); tracked separately, does not affect accept-path guarantees |
| F-11 | low | dependency | `<<<PAGE … PAGE>>>` delimiter not escaped | DOCUMENTED residual (ADR-0005); OWASP: delimiters raise attacker cost only, the out-of-model checks are the defense |

## Residual (not-assessed)

`country`/`org_type`/extracted-`domain` are model readings of the page, not pinned to a verbatim span,
so a hostile page that genuinely prints a US/nonprofit/large-grant claim can pass the hard gates (the
same-URL re-fetch cannot refute attacker-controlled text). Stated in ADR-0005; pinning these to a
verbatim span is a later hardening item. The guarantee held: no page can accept a fact it does not
print.
