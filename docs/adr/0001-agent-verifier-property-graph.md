# ADR-0001: Gated weekly lead-scanner — Pattern-B agent, append-only property graph, CI verifier

- Status: Accepted
- Date: 2026-12-10
- Deciders: Morgan Denner

## Context

A weekly research task finds funded US startups and grant-funded US nonprofits that fit a
fractional product-design/dev agency, and records them with evidence. It currently runs as a
**local Claude Code scheduled task** writing to a Baserow table, driven by a prose skill file.

Two problems forced a redesign:

1. **Skippability.** A prose skill is advisory; an agent can (and did) silently skip steps —
   e.g. recording only accepted leads and dropping the companies it reviewed out, despite the
   skill requiring every considered company be recorded.
2. **Survivability.** Spec, schedule, and run all live on one laptop. If it is off or wiped,
   the pipeline is gone.

Requirements that emerged:
- The store must be an **append-only log and the source of truth** — every query, page, and
  considered company (accepted or not) recorded, with provenance.
- Steps must be **structurally enforced**, not trusted to the agent.
- It must **survive the laptop**.
- Cost should be modest; the operator wants provider independence from a single LLM vendor.

## Decision drivers

- Enforcement that does not depend on the agent's cooperation.
- Full auditability + cross-week memory (dedup, revisit).
- Low operating cost and maintenance for a once-weekly job.
- Reproducibility.

## Considered options & decisions

### 1. Execution host — **GitHub Actions (scheduled workflow)**
Over: local scheduler (dies with the laptop), cloud VM/cron (self-managed), Claude cloud
scheduled task (connector availability headless unproven). Actions gives a cron trigger, a
manual button, secrets, and — decisively — a **verifier that runs on GitHub's servers where
the agent cannot edit it.** Ephemeral runners mean state must be persisted externally (git +
Baserow), which we treat as a feature (reproducibility).

### 2. Data-retrieval pattern — **Pattern B: code queries, the model reasons**
Over Pattern A (LLM-driven tool loop). Deterministic code issues searches, fetches pages, and
writes; the LLM only proposes candidates and extracts/classifies from text code already
fetched. This makes the gate possible (code re-fetches receipts at write time), bounds cost,
and is reliable with a cheaper model.

### 3. Model — **DeepSeek V3 via OpenRouter, US-pinned, swappable**
Pinned to US providers (Together/Fireworks) with ZDR + no-training. NOTE: current pricing
makes Claude Haiku 5.5 ($0.10/$0.50) actually cheaper than DeepSeek; DeepSeek was chosen for
**provider independence**, not cost. The model is a single swappable env var so Haiku / Kimi /
Sonnet can be A/B'd without code change. The receipt gate backstops cheap-model hallucination.

### 4. Knowledge store — **append-only property graph (Kuzu), git-native**
Over RDF/OWL (formal semantics + reasoning we do not need) and over a flat table (no
traversal, weak provenance). The domain is edge-property-heavy (rounds have amounts; an
investment edge is lead vs participant) and the valuable queries are traversals
(investor-overlap, warm-intro paths, cross-week identity) — classic property-graph work.
Kuzu is embedded (no external service), committed to the repo (survives the laptop,
diffable). **Built now, not deferred**, because entity resolution (alias dedup) and the
append-only audit log pay off immediately.

Log nodes (`Run`, `SearchQuery`, `SearchResult`, `Source`, `Consideration`) are append-only;
entity nodes (`Company`, `Investor`, ...) are a projection reconstructable from the log.
`Baserow` remains a human-browsable projection of current leads, not the source of truth.

### 5. Enforcement — **deterministic verifier as a required CI check, fail-closed**
Over self-audit by the agent (skippable; grades its own work). The verifier reads
`ontology.yaml` and enforces its invariants: receipt re-fetch + verbatim match, append-only
(no silent deletion — this exact incident occurred before), completeness (every considered
company has a decision + reason), scope (US-only; nonprofit > $500k), entity resolution.
Any failure reds the build. `ontology.yaml` is the single source of truth for prompts,
graph schema, and verifier.

## Consequences

- **Positive:** steps are enforced off the agent's path; the full audit trail is first-class;
  it survives the laptop; cost is a few $/month; the model is swappable.
- **Negative / costs:** more moving parts than a local script (agent + builder + verifier +
  graph); a web search/fetch layer must be added and must respect source bans (no
  Glassdoor/Reddit/LinkedIn bulk); cron is UTC and can be delayed; "revert" of a bad row is
  limited, so the verifier flags rather than deletes.
- **Follow-ups:** each subsequent PR that adds real logic (agent, builder, verifier bodies)
  runs through the architecture gate (`judge-arch`) before "done." A headless-connector test
  decides whether Baserow writes go via REST token (assumed) as planned.
