# lead-scanner

Weekly research agent that finds funded US startups and grant-funded US nonprofits
that fit a fractional product-design/development agency (Catalog), records **every
company it considers — accepted or not — into an append-only knowledge graph**, and
gates the whole run so bad or unverifiable data cannot land.

## Principles

1. **The graph is the log *and* the source of truth.** Every search query, every page
   opened, and every company considered (with its decision and reason) is recorded.
   Nothing the agent looked at is discarded. "Current accepted leads" is a *projection*
   over the log, not a separate store. The log is **append-only** — runs append, never
   overwrite.
2. **Code queries; the model reasons.** Deterministic code issues searches, fetches
   pages, and writes data. The LLM only proposes candidates and extracts/classifies from
   text that code already fetched (Pattern B). The model never touches the web or the DB
   directly — which is what makes the gate and the cheap model safe.
3. **Evidence or it didn't happen.** A funding fact is written only if its verbatim quote
   is re-fetched from the cited URL and matched by code at write time. Hallucinated
   evidence is structurally caught, not trusted.

## Architecture

```
GitHub Actions (cron, Mon)  ──▶  research job (ephemeral VM)
                                   │  code: search API → fetch pages
                                   │  model (DeepSeek V3 via OpenRouter): propose + extract
                                   │  code: re-fetch + match receipt → write
                                   ▼
                        run-output/<date>.json  (validated entities + relationships + log)
                                   │
                   ┌───────────────┴────────────────┐
                   ▼                                 ▼
          knowledge graph (Kuzu)            Baserow projection
          append-only log + truth           (browsable current leads)
                   ▲                                 ▲
                   └────────── verify job ───────────┘
                     receipt re-fetch · append-only · graph integrity ·
                     entity resolution · reconciliation  → red build on any failure
```

Between runs, state lives in **git** (the graph is committed back each run) and in
Baserow — never on the ephemeral runner.

## Stack

- **Model:** DeepSeek V3 via OpenRouter (US-pinned providers, ZDR + no-training). Swappable via one env var.
- **Graph:** Kuzu (embedded property graph, Cypher), committed to the repo.
- **Projection:** Baserow table 1376362 (human-browsable lead list).
- **Orchestration:** GitHub Actions — `schedule` (weekly) + `workflow_dispatch` (manual).
- **Gate:** deterministic verifier; required status check; fail-closed.

## Layout

```
ontology.yaml           single source of truth (entities, log nodes, rubrics, invariants)
schema/                 JSON Schema for the agent hand-off, derived from the ontology
agent/                  Pattern-B driver + grounded prompts (code queries, model reasons)
builder/                run-output JSON → Kuzu graph + Baserow projection
verifier/               the gate (enforces ontology invariants)
docs/adr/               architecture decision records
.github/workflows/      weekly.yml (cron + verify)
```

See `docs/adr/0001-*.md` for the decisions behind this design.
