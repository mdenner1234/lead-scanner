# ADR-0020: Identify a company by name + country, not domain

- Status: Accepted
- Date: 2026-12-14
- Deciders: Catalog operator
- Supersedes: the domain-as-identity decision in ADR-0006 (the append-only graph keyed Company on the
  normalized domain; the Baserow projection upserted on Domain)
- Refines: ADR-0005 (the write-time receipt gate; the verifier now re-checks the same verbatim sentence),
  ADR-0007 (the verifier's identity and scope checks)

> Numbering note: follows ADR-0019 on `main`. ADR-0008–0017 are reserved by the in-flight
> `feat/verifier-append-only` branch; this continues at 0020 to avoid a merge-time collision.

## Context

The second live weekly run (GitHub Actions, run 49326791847, 2026-12-14) had a healthy research job
(success: 52 model calls, 28 queries, 24 fetched, 21 considered, 2 accepted) but the **verify** job
failed on **20 data-quality violations**, so **build** was skipped and no lead reached Baserow. Decoded
from the run output (`observed`):

- **17 identity violations.** `check_identity` keyed each company on its domain and flagged a domain that
  mapped to two names. 20 of the 21 considered companies had `domain = "(domain not resolved)"` — the
  model's placeholder — so they all collided on that one placeholder and every pair tripped the check.
- **2 scope violations.** `check_scope` compared `company.country` for exact equality with the configured
  geography `"United States"`. The two accepted companies had `"US"` (Avantos) and `"U.S."` (Blue Origin),
  so both were flagged non-US though both are US.
- **1 receipt violation.** `check_receipts_network` re-fetched Avantos's evidence URL and the funding text
  was absent. A local probe (`observed`, 2026-12-14) showed that URL returns **HTTP 403, 460 bytes** to
  the verify job (a bot-block / rate-limit on re-fetch), while the research job's original fetch succeeded.

Root cause of the identity and scope failures is the same: **the identity model assumed a fact the
evidence rarely carries.** The evidence page is a funding news article. It names the company but almost
never prints the company's own web domain, so domain is absent far more often than present. Only **one**
real domain appeared in the whole run (`isocfoundation.org`, a nonprofit). An identity key that is usually
a placeholder is not an identity. The operator's decision, in their words: *"resolve with the name. name
is more reliable."* Availability (name is almost always present; domain almost never) is the deciding
force; domain is still the better key *when present*, but it is not present.

## Decision

1. **A company's identity is its normalized name + normalized country.** One shared owner,
   `agent/identity.py`, defines it so `run.py`, `builder/build.py`, and `verifier/verify.py` cannot drift:
   - `norm_name` lowercases, turns punctuation to spaces, and strips **trailing legal suffixes** (`Inc`,
     `LLC`, `Ltd`, `Corp`, `Co`, …) so `"Avantos"` and `"Avantos, Inc."` fold to one key. It does **not**
     strip meaningful tokens like `AI` / `Labs` / `Technologies` (they may mark a different company), and
     it returns `""` for a blank or a `"(name not found)"` placeholder — an **unidentifiable** company.
   - `company_key(name, country)` is `"<normalized-name>|<normalized-country>"`, or `""` when the name is
     unresolved. It is deliberately **conservative**: it folds spelling/suffix variants of one name, but
     never folds two different names. A duplicate row is possible; a silent merge of two real companies is
     not. (The cheaper mistake is chosen on purpose.)

2. **Domain becomes an optional attribute, never the key.** Stored and shown when the page gives it (one
   real domain did appear), normalized by `_norm_domain` (now non-raising, `""` when absent), and accrued
   into the Company's `aliases`. The graph `Company` primary key moves from `domain` to `key`; the Baserow
   upsert key moves from `Domain` to `Company` (name). Within Baserow the name alone is an equivalent key
   because every accepted lead is US-scope, so country is constant for accepts.

3. **Canonicalize US aliases at one gate.** `is_us` / `norm_country` fold `US`, `U.S.`, `USA`, `America`,
   `United States of America` to the configured geography. `run.py`'s accept gate writes the canonical
   country; the verifier's `check_scope` uses the same `is_us`. Exact-string compares are gone, so the
   `"US"` / `"U.S."` false positives cannot recur. An unrecognized value stays non-US (fail-closed —
   never guessed into the US).

4. **The verifier's identity check becomes a shipping invariant.** The old domain-collision check is moot
   (identity derives from the name, so folding `"Avantos"` and `"Avantos, Inc."` is correct dedup, not a
   clash). `check_identity` now asserts the real invariant: **every Accepted lead has a resolvable
   identity** (a non-empty name key). An unnamed company can be considered and reviewed out, but never
   shipped. The builder's own one-company-per-run guard (now keyed on name) catches a genuine
   same-company double-count at write time, failing loud rather than silently dropping a consideration.

5. **Receipt re-fetch checks the sentence, and a blocked re-fetch is not a contradiction.**
   `check_receipts_network` now matches the **verbatim funding sentence** (`round.evidence_quote`, the same
   receipt the write-time gate checks per ADR-0005) rather than the bare amount, which could match
   anywhere on a page. A re-fetch that is **refused** (robots/SSRF) or returns a **non-200** (403/429/5xx)
   is treated as *"unverifiable here; the write-time gate already vouched"* and is **not** a violation —
   otherwise one bot-hostile evidence site fails the whole weekly build (exactly the Avantos 403). Only a
   **reachable (HTTP 200) page whose sentence is gone** is a real integrity violation, and an Accepted
   round that carries **no** quote at all is a violation (a shipped receipt must exist).

6. **Schema: `company.domain` becomes optional/nullable; `round.evidence_quote` is added** (optional). The
   `company.required` set drops `domain`.

## Why this is the right boundary (the four questions)

- **Boundary placement.** Normalization and identity logic lived inline in three modules and disagreed
  (run.py accepted `"US"`; the verifier did not). It now lives in one owner, `agent/identity.py`, that all
  three import. If a fourth caller needs it tomorrow, it is there.
- **Data ownership.** The company's identity has one definition (`company_key`), one graph key, one Baserow
  key, all derived from it. Domain is one attribute with one normalizer. No fact is keyed two ways.
- **Dependency direction.** `identity.py` depends only on `config.yaml` and `re`/`yaml` — no request,
  response, HTTP, or graph types. The verifier and builder depend on it, not the reverse.
- **Error handling.** `_norm_domain` no longer raises on an absent domain (the common case); unnamed
  companies get a distinct per-consideration key instead of colliding; a blocked receipt re-fetch is
  reported as unverifiable, never swallowed into a false pass or a false failure.

## Alternatives considered

- **Keep domain as identity, make the model try harder to find domains.** Rejected: the model cannot
  invent a domain the page does not print, and guessing one (e.g. from the company name) would fabricate
  an identity — the opposite of the Pattern-B discipline. Name is what the evidence actually carries.
- **Name only (no country) as the key.** Rejected for the graph: a US company and a reviewed-out non-US
  namesake would merge. Country is kept in the graph key; in Baserow (accepts only, all US) the name alone
  is equivalent.
- **Also strip `AI` / `Labs` / `Technologies`.** Rejected: those can distinguish real companies; folding
  them risks a silent merge, the one mistake this design refuses. Legal suffixes only.
- **Treat a 403 on re-fetch as a receipt violation (strict).** Rejected: it fails the build on a site's
  bot policy, not on a bad lead. The write-time gate already matched the sentence on the original fetch;
  the re-fetch is belt-and-suspenders and must not be stricter than reachability allows.
- **Keep checking the bare amount on re-fetch.** Rejected: `"$12 million"` can appear anywhere on a page;
  the sentence is the receipt (ADR-0005), so both gates now check the same sentence.

## Consequences

- Positive: the 20 violations from run 49326791847 are addressed at the root — companies are keyed on the
  fact the evidence carries, US aliases pass, and a bot-blocked evidence site no longer fails the build. A
  shipped lead is still provably identifiable and still carries a verbatim, re-checkable receipt.
- Negative / limits:
  - **Duplicate rows are now possible** where domain-keying would have merged: two genuinely different
    spellings that do not share a normalized name (e.g. an acquisition rename) produce two rows. This is
    the chosen trade (a visible duplicate over a silent wrong merge). `not-assessed`: duplicate rate in
    practice across weeks.
  - **The Baserow projection keys on the RAW display name, not the normalized key.** The graph folds
    legal-suffix variants ("Acme" / "Acme, Inc.") to one node, but the projection upserts by the
    `Company` field's literal value, so the *same* company accepted across different weeks under variant
    spellings can appear as **two Baserow rows that the graph folds to one**. The graph stays the deduped
    source of truth; Baserow is a view (ADR-0006). Note this is *not* an incremental-vs-rebuild
    divergence: both `build()` and `rebuild()` project the latest run's raw names (`build.py:130` and
    `:100`), so the two paths agree. `observed` (code, 2026-12-14). Upgrade path if strict projection
    dedup is wanted: key Baserow on a stable normalized-key column (a Baserow schema change) or read each
    accept's canonical name from the graph node at projection time. Deferred pending the operator's call,
    because the trigger (one company accepted in multiple weeks under variant spellings) is uncommon and
    the fix touches the operator's live table shape.
  - **Same-company-twice-in-one-run now fails the build** (the builder raises) rather than silently
    dropping the second consideration. In run 49326791847 the 20 companies had distinct names, so this does
    not fire; if two articles about one company both pass triage in a future run, that run fails loud and
    needs a run-level dedup (a separate decision). `inferred` from the current data, not yet `observed` at
    scale.
  - A blocked (non-200) receipt re-fetch is **unverified**, not **verified**: the verifier trusts the
    write-time gate for those. `documented` trade-off; the write-time gate (ADR-0005) is the primary
    receipt check, the re-fetch is secondary.

## Verification

- `tests/test_identity.py` (offline): US-alias canonicalization, non-US stays non-US, legal-suffix
  stripping folds variants, meaningful tokens are kept, placeholders resolve to no identity, and
  `company_key` folds one name's spellings but never two names. Discriminating — dropping any rule fails a
  named test.
- `tests/test_verifier.py` (offline, stubbed fetch): a US alias is not a scope violation; an Accepted lead
  with no resolvable identity is caught while a reviewed-out unnamed one is not; the receipt sentence is
  matched on a reachable page; a **non-200** and a **refused** re-fetch are **not** violations; a missing
  quote on a 200 page, and an Accepted round with no quote, **are**.
- `tests/test_builder.py` / `test_builder_bdd.py`: name variants resolve to one node (aliases accrue),
  two considerations for one company in a run are refused, two unnamed companies get distinct keys and
  neither merge nor crash.
- `tests/test_model.py`: scope/threshold/receipt gates still fire with a resolvable name present; a page
  with no company domain stores `domain = null`, never the publisher host.
- Full suite: `python -m pytest -q` → **124 passed** (`observed`, 2026-12-14). `ruff check .` clean.
- `not-assessed` until the re-triggered live run: that run 49326791847's successors reach **verify =
  success** and **build = success** with leads upserted to Baserow. The re-triggered weekly run is the
  measurement that upgrades this.
